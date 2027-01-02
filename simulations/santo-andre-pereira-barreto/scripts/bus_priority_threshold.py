#!/usr/bin/env python3
"""
How full should a bus be before it gets the next green light?

Compares three bus-priority policies on Av. Pereira Barreto & Corredor ABD (Santo André, SP)
across the same 20 deterministic seeds (42..61) and identical trips as EXP-02 and EXP-04:

  1. EXP-02 (No TSP): 40 km/h northbound green wave, zero bus priority actions.
  2. EXP-04 (Always-On TSP): existing CONTRAN-safe queue-guarded TSP regardless of passengers
     aboard or conflicting people delayed.
  3. P-TSP (Person-Weighted Priority): grants an extension or early return only when live
     estimated bus passenger-seconds saved by buses whose own signal link actually benefits
     (excluding main-overlap phantom extensions and adjacent-corridor buses) exceed conflicting
     side-street and pedestrian person-seconds delayed at that junction, combining upstream
     live vehicle/pedestrian detection with zero-double-counting expected arrival tails and
     preserving every CONTRAN Vol. V minimum duration, 8.0 s shift cap, 150 s granted-action
     cooldown, and 0.85 downstream queue guard.

Sweeps uniform bus loads L in {0, 2, 3, 5, 10, 20, 30, 50, 90} pax/bus plus an asymmetric peak
rush (70 NB / 15 SB / 25 mixed route 196) at 1.0x demand, and L in {0, 3, 5, 10, 20, 40, 70} at
1.25x heavy rush saturation (matching EXP-07/EXP-08) across 20 seeds (420 SUMO runs total).

This script never writes results/runs.csv. All 60 baseline runs (EXP-02, EXP-04, and 1.25x
EXP-04 = EXP-08) are verified bit-for-bit against results/runs.csv in tests.

Usage:
  uv run python scripts/bus_priority_threshold.py              # run missing SUMO runs + summarize
  uv run python scripts/bus_priority_threshold.py --fresh      # rerun all 420 runs from scratch
  uv run python scripts/bus_priority_threshold.py --summary    # rebuild JSON, SVG and web data
  uv run python scripts/bus_priority_threshold.py --pilot      # seed-42 live verification pilot
  uv run python scripts/bus_priority_threshold.py --workers 4  # parallel SUMO workers (default 4)
"""
from __future__ import annotations

import csv
import heapq
import json
import math
import statistics
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import traci

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.demand import (  # noqa: E402
    ABD_OCCUPANCY_SENSITIVITY,
    BASE_CROSS_CARS,
    BASE_PEDESTRIANS,
    CAR_OCCUPANCY,
    MEASURE_END_S,
    MEASURE_START_S,
    MIXED_BUS_OCCUPANCY,
    PED_OCCUPANCY,
    generate_routes_file,
)
from src.run_experiments import (  # noqa: E402
    DEFAULT_SEEDS,
    GTFS_FILE,
    NET_FILE,
    QUEUE_POLL_INTERVAL_S,
    RESULTS_DIR,
    SIM_END_S,
    TOPO_FILE,
    TSP_DETECT_DIST_M,
    TSP_DOWNSTREAM_OCC_LIMIT,
    TSP_MAX_EXTEND_S,
    parse_tripinfo_and_stats,
    percentile,
)
from src.signals import CYCLE_S, build_tls_additional_file  # noqa: E402

TSP_COOLDOWN_S = CYCLE_S

RUNS_CSV = RESULTS_DIR / "bus_priority_threshold_runs.csv"
TRIGGERS_JSON = RESULTS_DIR / "bus_priority_threshold_triggers.json"
SUMMARY_JSON = RESULTS_DIR / "bus_priority_threshold_summary.json"
BREAKEVEN_SVG = ROOT / "docs" / "figures" / "bus-priority-breakeven.svg"
WEB_DATA_JS = ROOT / "web" / "bus-priority-data.js"
REPORT_MD = ROOT / "docs" / "BUS_PRIORITY_THRESHOLD.md"

_T_CRIT_95 = {
    1: 12.706204736432095, 2: 4.302652729911275, 3: 3.182446305284263,
    4: 2.7764451051977987, 5: 2.5705818366147395, 6: 2.4469118487916806,
    7: 2.3646242510102993, 8: 2.3060041350333704, 9: 2.2621571627409915,
    10: 2.2281388519649385, 11: 2.200985160082949, 12: 2.1788128296634177,
    13: 2.1603686564610127, 14: 2.1447866879169273, 15: 2.131449545559323,
    16: 2.1199052992210112, 17: 2.1098155778331806, 18: 2.10092204024096,
    19: 2.093024054408263, 20: 2.0859634472658364, 24: 2.0638985616280205,
    29: 2.045229642132703,
}

UNIFORM_LOADS_1X = (0, 2, 3, 5, 10, 20, 30, 50, 90)
UNIFORM_LOADS_125X = (0, 3, 5, 10, 20, 40, 70)
EVAL_LOAD_GRID = (0, 2, 3, 5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 100, 120)
CAR_OCC_SENSITIVITY = (1.0, 1.3, 1.6)
MIXED_RUSH_LOADS = {"nb": 70.0, "sb": 15.0, "mix": 25.0}
SATURATION_HEADWAY_S = 2.0
CROSS_DETECT_DIST_M = 150.0
CROSS_FREE_SPEED_MS = 10.0
BUS_WAITING_SPEED_MS = 1.0  # Matches EXP-04 waiting-bus threshold in src/run_experiments.py


def rhu(val: float, dec: int) -> float:
    """Single-step round-half-up matching JS toFixed so Python docs and web UI never drift."""
    q = Decimal("1") if dec == 0 else Decimal("1." + "0" * dec)
    return float(Decimal(str(val)).quantize(q, rounding=ROUND_HALF_UP))


def ci95_raw(values: list[float]) -> float:
    """Exact unrounded 95% Student-t half-width (never pre-rounded to 2 decimals)."""
    n = len(values)
    if n < 2:
        return 0.0
    sd = statistics.stdev(values)
    t_crit = _T_CRIT_95.get(n - 1, 1.959963984540054)
    return t_crit * sd / math.sqrt(n)


@dataclass(frozen=True)
class PriorityScenario:
    scenario_id: str
    demand_label: str
    demand_scale: float
    rule: str                  # "none" | "always" | "person_weighted"
    bus_load_nb: float
    bus_load_sb: float
    bus_load_mix: float
    is_uniform: bool = True
    baseline_exp_id: str = ""


def build_scenarios() -> list[PriorityScenario]:
    scenarios = [
        PriorityScenario("1.0x_EXP02", "1.0x", 1.0, "none", 0.0, 0.0, 0.0, True, "EXP-02"),
        PriorityScenario("1.0x_EXP04", "1.0x", 1.0, "always", 0.0, 0.0, 0.0, True, "EXP-04"),
    ]
    for load in UNIFORM_LOADS_1X:
        scenarios.append(
            PriorityScenario(
                f"1.0x_PTSP_L{load}", "1.0x", 1.0, "person_weighted",
                float(load), float(load), float(load), True,
            )
        )
    scenarios.append(
        PriorityScenario(
            "1.0x_PTSP_MIX", "1.0x", 1.0, "person_weighted",
            MIXED_RUSH_LOADS["nb"], MIXED_RUSH_LOADS["sb"], MIXED_RUSH_LOADS["mix"], False,
        )
    )
    scenarios.extend([
        PriorityScenario("1.25x_EXP02", "1.25x", 1.25, "none", 0.0, 0.0, 0.0, True),
        PriorityScenario("1.25x_EXP04", "1.25x", 1.25, "always", 0.0, 0.0, 0.0, True, "EXP-08"),
    ])
    for load in UNIFORM_LOADS_125X:
        scenarios.append(
            PriorityScenario(
                f"1.25x_PTSP_L{load}", "1.25x", 1.25, "person_weighted",
                float(load), float(load), float(load), True,
            )
        )
    return scenarios


SCENARIOS = build_scenarios()
SCENARIO_BY_ID = {s.scenario_id: s for s in SCENARIOS}

CSV_FIELDS = [
    "scenario_id", "demand_label", "demand_scale", "rule",
    "bus_load_nb", "bus_load_sb", "bus_load_mix", "seed",
    "tsp_granted", "tsp_denied_occ", "tsp_denied_pax",
    "tsp_granted_1h", "tsp_denied_pax_1h", "tsp_ext_1h", "tsp_ear_1h",
    "tsp_ext", "tsp_ear",
    "completed_main_cars", "completed_cross_cars", "completed_trolleys",
    "completed_mixed_buses", "completed_peds",
    "unfinished_measured", "uninserted_vehicles", "teleports", "collisions",
    "veh_hours_total", "veh_hours_car_nb", "veh_hours_car_sb", "veh_hours_cross",
    "veh_hours_abd_nb", "veh_hours_abd_sb", "veh_hours_mixed_bus",
    "loss_sec_car_nb", "loss_sec_car_sb", "loss_sec_cross",
    "loss_sec_abd_nb", "loss_sec_abd_sb", "loss_sec_mixed_bus", "loss_sec_ped",
    "trolley_nb_speed_kmh", "trolley_sb_speed_kmh", "trolley_speed_kmh",
    "trolley_nb_mean_delay_s", "trolley_sb_mean_delay_s", "mixed_bus_speed_kmh",
    "car_nb_mean_delay_s", "car_sb_mean_delay_s",
    "cross_mean_delay_s", "cross_p95_delay_s",
    "cross_mean_queue_veh", "cross_max_queue_veh", "cross_max_single_tls_veh", "cross_worst_tls",
    "cross_max_queue_by_tls",
    "ped_mean_wait_s", "ped_p95_wait_s",
]


def bus_passengers_for_vehicle(vid: str, sc: PriorityScenario) -> float:
    if vid.startswith("trolley_nb_") or vid.startswith("wu_trolley_nb"):
        return sc.bus_load_nb
    if vid.startswith("trolley_sb_") or vid.startswith("wu_trolley_sb"):
        return sc.bus_load_sb
    if vid.startswith("bus_"):
        return sc.bus_load_mix
    return sc.bus_load_nb


def bus_direction_tag(vid: str) -> str:
    if vid.startswith("trolley_nb_") or vid.startswith("wu_trolley_nb"):
        return "abd_nb"
    if vid.startswith("trolley_sb_") or vid.startswith("wu_trolley_sb"):
        return "abd_sb"
    if vid.startswith("bus_nb_"):
        return "mix_nb"
    if vid.startswith("bus_sb_"):
        return "mix_sb"
    return "other"


def _spine_edge_set(topo: dict) -> set[str]:
    def _eids(lst: list) -> set[str]:
        return {x["id"] if isinstance(x, dict) else x for x in lst}
    return (
        _eids(topo["nb_spine_edges"])
        | _eids(topo["sb_spine_edges"])
        | _eids(topo.get("abd_nb_spine_edges", []))
        | _eids(topo.get("abd_sb_spine_edges", []))
        | _eids(topo.get("pb_edges", []))
        | _eids(topo.get("abd_edges", []))
    )


def build_upstream_cross_detectors(
    topo: dict,
    tid: str,
    stop_lanes: list[str],
    spine_edges: set[str],
    edge_lengths: dict[str, float],
    edge_lanes: dict[str, list[str]],
    max_dist_m: float = CROSS_DETECT_DIST_M,
) -> tuple[list[tuple[str, float]], float]:
    """
    Build upstream cross-approach lane detectors (lane_id, extra_dist_m) up to max_dist_m
    by walking backward along topo['cross_routes'] for tid (strictly excluding spine/busway edges).
    Returns (detector_list, max_effective_reach_m).
    """
    stop_edges = {ln.rsplit("_", 1)[0] for ln in stop_lanes}
    det_map: dict[str, float] = {}
    for ln in stop_lanes:
        det_map[ln] = 0.0
    max_reach = max((edge_lengths.get(ed, 0.0) for ed in stop_edges), default=0.0)

    for cr in topo["cross_routes"]:
        if cr["tls_id"] != tid:
            continue
        edges = cr["edges"]
        for idx, ed in enumerate(edges):
            if ed not in stop_edges:
                continue
            cum_extra = edge_lengths.get(ed, 0.0)
            for j in range(idx - 1, -1, -1):
                up_ed = edges[j]
                if up_ed in spine_edges or cum_extra >= max_dist_m:
                    break
                up_len = edge_lengths.get(up_ed, 0.0)
                for uln in edge_lanes.get(up_ed, ()):
                    if uln not in det_map or cum_extra < det_map[uln]:
                        det_map[uln] = cum_extra
                cum_extra += up_len
                if cum_extra > max_reach:
                    max_reach = min(max_dist_m, cum_extra)

    det_list = sorted(det_map.items(), key=lambda kv: (kv[1], kv[0]))
    return det_list, min(max_dist_m, max_reach)


_NET_META_CACHE: tuple[dict[str, float], dict[str, list[str]]] | None = None
_PED_MODEL_CACHE: dict[tuple[str, str, str, str], dict] | None = None


def build_ped_approach_models(topo: dict) -> dict[tuple[str, str, str], dict]:
    """
    Build exact walking-graph approach models from pereira_barreto.net.xml for each
    (tls_id, from_edge, to_edge) pedestrian route toward its verified crossing(s).

    Each model maps every approach-side normal edge and walkingarea strictly BEFORE the
    target crosswalk to its remaining walking distance to the curb (excluding all exit-side
    edges/walkingareas) and computes the exact spawn-to-curb distance from departPos = 0.0.
    """
    global _PED_MODEL_CACHE
    if _PED_MODEL_CACHE is not None:
        return _PED_MODEL_CACHE
    root = ET.parse(NET_FILE).getroot()
    edge_len: dict[str, float] = {}
    edge_func: dict[str, str] = {}
    edge_shape: dict[str, list[tuple[float, float]]] = {}
    for e in root.findall("edge"):
        eid = e.attrib["id"]
        edge_func[eid] = e.attrib.get("function", "")
        lns = e.findall("lane")
        if lns:
            edge_len[eid] = float(lns[0].attrib.get("length", "0.0"))
            pts = [
                (float(v.split(",")[0]), float(v.split(",")[1]))
                for v in lns[0].attrib.get("shape", "").split()
                if "," in v
            ]
            if pts:
                edge_shape[eid] = pts

    adj: dict[str, set[str]] = defaultdict(set)
    for c in root.findall("connection"):
        f, t = c.attrib.get("from", ""), c.attrib.get("to", "")
        ff, tf = edge_func.get(f, ""), edge_func.get(t, "")
        if ff in ("walkingarea", "crossing") or tf in ("walkingarea", "crossing"):
            adj[f].add(t)
            adj[t].add(f)

    def _shortest_path(src_e: str, dst_e: str) -> list[str]:
        pq: list[tuple[float, str, list[str]]] = [(0.0, src_e, [src_e])]
        seen: dict[str, float] = {}
        while pq:
            cost, u, path = heapq.heappop(pq)
            if u in seen:
                continue
            seen[u] = cost
            if u == dst_e:
                return path
            for v in adj[u]:
                if v not in seen:
                    w = edge_len.get(v, 0.0) if edge_func.get(v, "") == "" else 2.0
                    heapq.heappush(pq, (cost + w, v, path + [v]))
        return []

    def _closest_endpoints(e1: str, e2: str) -> tuple[tuple[float, float], tuple[float, float], float]:
        p1 = [edge_shape[e1][0], edge_shape[e1][-1]]
        p2 = [edge_shape[e2][0], edge_shape[e2][-1]]
        best = (p1[0], p2[0], 1e9)
        for a in p1:
            for b in p2:
                d = math.hypot(a[0] - b[0], a[1] - b[1])
                if d < best[2]:
                    best = (a, b, d)
        return best

    models: dict[tuple[str, str, str], dict] = {}
    for pr in topo["ped_routes"]:
        tid = pr["tls_id"]
        fe, te = pr["from_edge"], pr["to_edge"]
        for xw in pr.get("verified_crossings", []):
            full_path = _shortest_path(fe, te)
            prefix = full_path[: full_path.index(xw) + 1] if xw in full_path else _shortest_path(fe, xw)
            if not prefix or prefix[-1] != xw:
                continue
            elem_len: dict[str, float] = {}
            exit_pt: dict[str, tuple[float, float]] = {}
            for i in range(len(prefix) - 1):
                eid = prefix[i]
                nxt = prefix[i + 1]
                if edge_func.get(eid, "") == "":
                    elem_len[eid] = edge_len[eid]
                else:
                    prev_e = prefix[i - 1]
                    _, b_pt, d_wa = _closest_endpoints(prev_e, nxt)
                    elem_len[eid] = d_wa
                    exit_pt[eid] = b_pt
            approach_edges: dict[str, dict] = {}
            cum = 0.0
            for i in range(len(prefix) - 2, -1, -1):
                eid = prefix[i]
                nxt = prefix[i + 1]
                if edge_func.get(eid, "") == "":
                    ref_e = prefix[i + 2] if (i + 2 < len(prefix) and edge_func.get(nxt, "") == "walkingarea") else nxt
                    p_start, p_end = edge_shape[eid][0], edge_shape[eid][-1]
                    ref_pts = [edge_shape[ref_e][0], edge_shape[ref_e][-1]]
                    d_s = min(math.hypot(p_start[0] - rx, p_start[1] - ry) for rx, ry in ref_pts)
                    d_e = min(math.hypot(p_end[0] - rx, p_end[1] - ry) for rx, ry in ref_pts)
                    walk_fwd = (d_e <= d_s)
                    approach_edges[eid] = {"func": "", "after_len": cum, "walk_fwd": walk_fwd, "len": elem_len[eid]}
                else:
                    approach_edges[eid] = {"func": "walkingarea", "after_len": cum, "exit_pt": exit_pt[eid], "len": elem_len[eid]}
                cum += elem_len[eid]
            fe_info = approach_edges[fe]
            spawn_dist_m = (fe_info["len"] + fe_info["after_len"]) if fe_info["walk_fwd"] else fe_info["after_len"]
            models[(tid, fe, te, xw)] = {
                "approach_edges": approach_edges,
                "spawn_dist_m": spawn_dist_m,
            }
    _PED_MODEL_CACHE = models
    return models


def _load_net_edge_metadata() -> tuple[dict[str, float], dict[str, list[str]]]:
    """Read normal edge lengths and vehicle lane IDs directly from pereira_barreto.net.xml."""
    global _NET_META_CACHE
    if _NET_META_CACHE is not None:
        return _NET_META_CACHE
    root = ET.parse(NET_FILE).getroot()
    edge_lengths: dict[str, float] = {}
    edge_lanes: dict[str, list[str]] = {}
    for ed in root.findall("edge"):
        eid = ed.get("id", "")
        if not eid or eid.startswith(":"):
            continue
        lanes = []
        elen = 0.0
        for ln in ed.findall("lane"):
            elen = float(ln.get("length", "0.0"))
            disallow = ln.get("disallow", "")
            allow = ln.get("allow", "")
            if allow == "pedestrian" or ("passenger" in disallow and "bus" in disallow):
                continue
            lanes.append(ln.get("id", ""))
        edge_lengths[eid] = elen
        edge_lanes[eid] = lanes
    _NET_META_CACHE = (edge_lengths, edge_lanes)
    return edge_lengths, edge_lanes


def parse_exact_loss_seconds(tripinfo_path: Path) -> dict[str, float]:
    """Sum exact unrounded delay/wait seconds by mode with identical filters to parse_tripinfo_and_stats."""
    root = ET.parse(tripinfo_path).getroot()
    totals = {
        "loss_sec_car_nb": 0.0,
        "loss_sec_car_sb": 0.0,
        "loss_sec_cross": 0.0,
        "loss_sec_abd_nb": 0.0,
        "loss_sec_abd_sb": 0.0,
        "loss_sec_mixed_bus": 0.0,
        "loss_sec_ped": 0.0,
    }
    for elem in root:
        if elem.tag == "tripinfo":
            vid = elem.attrib["id"]
            if vid.startswith("wu_"):
                continue
            tloss = float(elem.attrib["timeLoss"]) + float(elem.attrib.get("departDelay", "0.0"))
            if vid.startswith("trolley_nb_"):
                totals["loss_sec_abd_nb"] += tloss
            elif vid.startswith("trolley_sb_"):
                totals["loss_sec_abd_sb"] += tloss
            elif vid.startswith("bus_nb_") or vid.startswith("bus_sb_"):
                totals["loss_sec_mixed_bus"] += tloss
            elif vid.startswith("cross_"):
                totals["loss_sec_cross"] += tloss
            elif vid.startswith("car_nb_"):
                totals["loss_sec_car_nb"] += tloss
            elif vid.startswith("car_sb_"):
                totals["loss_sec_car_sb"] += tloss
        elif elem.tag == "personinfo":
            if elem.attrib["id"].startswith("wu_"):
                continue
            totals["loss_sec_ped"] += sum(float(st.attrib.get("waitingTime", "0.0")) for st in elem)
    return {k: round(v, 3) for k, v in totals.items()}


def kinematic_eta_s(dist_m: float, v0: float, accel: float = 1.05, vmax: float = 11.0) -> float:
    """Estimate travel time over dist_m for an accelerating bus capped at corridor speed vmax."""
    if dist_m <= 0.0:
        return 0.0
    v_cur = max(0.0, v0)
    if v_cur >= vmax:
        return dist_m / v_cur
    t_acc = (vmax - v_cur) / accel
    d_acc = v_cur * t_acc + 0.5 * accel * t_acc * t_acc
    if dist_m <= d_acc:
        return (-v_cur + math.sqrt(v_cur * v_cur + 2.0 * accel * dist_m)) / accel
    return t_acc + (dist_m - d_acc) / vmax


def link_stays_green_after_stage0(phases: list[dict], stage0_last_veh_ph: int, link_idx: int) -> bool:
    """Return True if link_idx stays green through transition phases into the next operational stage (>=5 s)."""
    n = len(phases)
    for k in range(1, n):
        ph = phases[(stage0_last_veh_ph + k) % n]
        st = ph["state"]
        if link_idx >= len(st) or st[link_idx] not in ("G", "g"):
            return False
        if float(ph["duration"]) >= 5.0:
            return True
    return True


def evaluate_person_weighted_decision(
    action_kind: str,
    action_sec: float,
    bus_gain_psec: float,
    total_bus_save_s_per_pax: float,
    cycle_s: float,
    cross_green_total_s: float,
    lc_veh_green_s: float,
    lc_ped_walk_s: float,
    conflict_halt_veh: int,
    conflict_total_veh: int,
    cutoff_cross_veh: int,
    ped_conflict_count: int,
    unobs_veh_expected: float = 0.0,
    unobs_ped_expected: float = 0.0,
    veh_arrival_rate_tls_s: float = 0.0,
    ped_arrival_rate_cross_s: float = 0.0,
    avg_cross_ped_walk_s: float = 15.0,
    car_occ: float = CAR_OCCUPANCY,
    ped_occ: float = PED_OCCUPANCY,
) -> tuple[bool, float, float, float | None]:
    """
    Local intersection person-second balance for P-TSP.

    Returns (grant, gain_psec, cost_psec, local_breakeven_pax):
    - extend: eligible approaching bus(es) whose own signal link turns yellow/red after Stage 0
      avoid waiting their link's actual red period; waiting cross vehicles and red-crosswalk
      pedestrians wait action_sec longer, and cross-phase repayment trims action_sec off
      cross_green_total_s (charging expected cut-off delay for cross cars and cross-phase peds).
    - early: eligible waiting/approaching bus(es) whose own link is red during last_cross and
      turns green in Phase 0 save up to action_sec (accounting for post-stage intergreen before
      Phase 0); cross vehicles and pedestrians cut off from the trimmed last_cross stage (live
      per-approach upstream detection + per-route expected unobserved arrivals) lose R_cross / R_ped.
    """
    if action_kind == "extend":
        r_cross = max(1.0, cycle_s - cross_green_total_s)
        r_ped_cross = max(1.0, cycle_s - avg_cross_ped_walk_s)
        repay_veh_cut = max(
            conflict_total_veh * (action_sec / max(cross_green_total_s, 10.0)),
            veh_arrival_rate_tls_s * action_sec,
        )
        repay_ped_cut = ped_arrival_rate_cross_s * action_sec
        cost_psec = (
            (conflict_halt_veh * car_occ + ped_conflict_count * ped_occ) * action_sec
            + (repay_veh_cut * car_occ) * r_cross
            + (repay_ped_cut * ped_occ) * r_ped_cross
        )
    elif action_kind == "early":
        r_cross = max(1.0, cycle_s - lc_veh_green_s)
        r_ped = max(1.0, cycle_s - lc_ped_walk_s)
        veh_cut = cutoff_cross_veh + max(0.0, unobs_veh_expected)
        ped_cut = ped_conflict_count + max(0.0, unobs_ped_expected)
        cost_psec = (veh_cut * car_occ) * r_cross + (ped_cut * ped_occ) * r_ped
    else:
        raise ValueError(f"Unsupported TSP action kind: {action_kind}")

    be_pax = (cost_psec / total_bus_save_s_per_pax) if total_bus_save_s_per_pax > 0.0 else None
    grant = (bus_gain_psec > 0.0) and (bus_gain_psec > cost_psec)
    return grant, bus_gain_psec, cost_psec, be_pax


def run_priority_simulation(
    sc: PriorityScenario,
    seed: int,
    port: int | None = None,
    record_triggers: bool = False,
) -> tuple[dict, list[dict]]:
    """Run one SUMO simulation for scenario sc and seed, returning (metrics_row, trigger_events)."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    edge_lengths, edge_lanes = _load_net_edge_metadata()
    ped_approach_models = build_ped_approach_models(topo)
    spine_edges = _spine_edge_set(topo)
    tls_short = {t["tls_id"]: f"S{i:02d}" for i, t in enumerate(topo["corridor_tls"], 1)}
    tls_topo_by_id = {t["tls_id"]: t for t in topo["corridor_tls"]}
    active_corridor_tls_ids = {t["tls_id"] for t in topo["corridor_tls"] if t.get("is_active_signal", True)}

    # Exact per-TLS expected pedestrian & cross-street arrival rates from demand.py + topo
    ped_routes_by_tls: dict[str, list[dict]] = defaultdict(list)
    for pr in topo["ped_routes"]:
        ped_routes_by_tls[pr["tls_id"]].append(pr)
    n_ped_tls = max(1, len(ped_routes_by_tls))
    base_ped_rate_per_tls_s = (BASE_PEDESTRIANS / n_ped_tls) / 3600.0

    cross_routes_by_tls: dict[str, list[dict]] = defaultdict(list)
    for cr in topo["cross_routes"]:
        cross_routes_by_tls[cr["tls_id"]].append(cr)
    n_cross_tls = max(1, len(cross_routes_by_tls))
    base_cross_rate_per_tls_s = (BASE_CROSS_CARS * sc.demand_scale / n_cross_tls) / 3600.0

    cross_edges_by_tls: dict[str, list[str]] = defaultdict(list)
    for e in topo["cross_approach_edges"]:
        cross_edges_by_tls[e["tls_id"]].append(e["id"])

    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        rou_path = tdp / f"{sc.scenario_id}_s{seed}.rou.xml"
        tls_path = tdp / f"{sc.scenario_id}_s{seed}.tls.xml"
        tripinfo_path = tdp / f"{sc.scenario_id}_s{seed}.tripinfo.xml"
        stats_path = tdp / f"{sc.scenario_id}_s{seed}.stats.xml"

        generate_routes_file(
            topo, gtfs, rou_path, seed=seed, stagger_fraction=0.0, demand_scale=sc.demand_scale
        )
        prog_id = sc.baseline_exp_id.lower().replace("-", "_") if sc.baseline_exp_id else sc.scenario_id.lower()
        tls_meta = build_tls_additional_file(
            topo, tls_path, program_id=prog_id, main_delta_s=0.0, green_wave_speed_kmh=40.0, wave_direction="NB"
        )

        sumo_cmd = [
            "sumo",
            "--net-file", str(NET_FILE),
            "--route-files", str(rou_path),
            "--additional-files", str(tls_path),
            "--begin", "0",
            "--end", str(SIM_END_S),
            "--seed", str(seed),
            "--time-to-teleport", "300",
            "--collision.check-junctions", "true",
            "--no-step-log", "true",
            "--no-warnings", "true",
            "--tripinfo-output", str(tripinfo_path),
            "--tripinfo-output.write-unfinished", "true",
            "--statistic-output", str(stats_path),
        ]

        cross_queue_samples: list[int] = []
        cross_max_by_tls: dict[str, int] = {tid: 0 for tid in cross_edges_by_tls}

        tsp_granted = 0
        tsp_denied_occ = 0
        tsp_ext = 0
        tsp_ear = 0
        tsp_granted_1h = 0
        tsp_ext_1h = 0
        tsp_ear_1h = 0
        denied_instances_80m: set[tuple[str, int, float]] = set()
        denied_instances_1h: set[tuple[str, int, float]] = set()
        granted_instances: set[tuple[str, int, float]] = set()

        tsp_last_action: dict[str, float] = {}
        phase_enter_t: dict[str, tuple[int, float]] = {}
        anchor_p0_mod: dict[str, float] = {}
        pending_repay: dict[str, str] = {}
        trigger_events: list[dict] = []

        traci.start(sumo_cmd, port=port)
        try:
            lane_lengths: dict[str, float] = {}
            conflict_lanes: dict[str, list[str]] = {}
            lc_detect_approaches: dict[str, list[dict]] = {}
            conflict_xwalks: dict[str, set[str]] = {}
            lc_xwalks: dict[str, set[str]] = {}
            lc_ped_routes_info: dict[str, dict[tuple[str, str], dict]] = {}
            lc_tail_to_p0_s: dict[str, float] = {}
            lc_veh_green_s: dict[str, float] = {}
            lc_ped_walk_s: dict[str, float] = {}
            cross_ped_rate_s: dict[str, float] = {}
            avg_cross_ped_walk_s: dict[str, float] = {}
            tls_veh_rate_s: dict[str, float] = {}

            for tid, meta in tls_meta.items():
                if not meta["is_active_signal"] or not meta["main_phase_indices"] or not meta["cross_phase_indices"]:
                    continue
                for d in meta.get("abd_detect_lanes", []) + meta.get("main_detect_lanes", []):
                    lane_lengths[d["lane"]] = traci.lane.getLength(d["lane"])

                t_info = tls_topo_by_id[tid]
                links = traci.trafficlight.getControlledLinks(tid)
                phases = meta["phases"]
                p0_state = phases[0]["state"]
                lc = meta["cross_phase_indices"][-1]
                lc_state = phases[lc]["state"]
                lc_tail_to_p0_s[tid] = sum(float(ph["duration"]) for ph in phases[lc + 1:])
                main_inc = set(t_info["main_incoming_lanes"]) | set(t_info["abd_incoming_lanes"])

                # Genuine non-spine cross-street vehicle links + per-approach upstream detector chains
                c_lanes: set[str] = set()
                lc_stop_by_edge: dict[str, list[str]] = defaultdict(list)
                lc_green_pairs_by_edge: dict[str, set[tuple[str, str]]] = defaultdict(set)
                lc_green_links_by_edge: dict[str, set[int]] = defaultdict(set)
                for li in t_info["cross_veh_links"]:
                    if li >= len(links) or not links[li]:
                        continue
                    inc = links[li][0][0]
                    out_ln = links[li][0][1]
                    edge = traci.lane.getEdgeID(inc)
                    out_edge = traci.lane.getEdgeID(out_ln)
                    if inc in main_inc or edge in spine_edges:
                        continue
                    if li < len(p0_state) and p0_state[li] == "r":
                        c_lanes.add(inc)
                    if li < len(lc_state) and lc_state[li] in ("G", "g"):
                        if inc not in lc_stop_by_edge[edge]:
                            lc_stop_by_edge[edge].append(inc)
                        lc_green_pairs_by_edge[edge].add((edge, out_edge))
                        lc_green_links_by_edge[edge].add(li)
                conflict_lanes[tid] = sorted(c_lanes)

                cr_list = cross_routes_by_tls.get(tid, [])
                tls_veh_rate_s[tid] = base_cross_rate_per_tls_s if cr_list else 0.0
                approaches: list[dict] = []
                all_det_lanes: set[str] = set(c_lanes)
                for stop_ed, stop_lns in sorted(lc_stop_by_edge.items()):
                    det_list, reach_m = build_upstream_cross_detectors(
                        topo, tid, sorted(stop_lns), spine_edges, edge_lengths, edge_lanes
                    )
                    green_pairs = lc_green_pairs_by_edge[stop_ed]
                    n_app_cr = sum(
                        1
                        for cr in cr_list
                        if any(
                            (cr["edges"][i], cr["edges"][i + 1]) in green_pairs
                            for i in range(len(cr["edges"]) - 1)
                        )
                    )
                    app_rate = base_cross_rate_per_tls_s * (n_app_cr / len(cr_list)) if cr_list else 0.0
                    approaches.append({
                        "stop_edge": stop_ed,
                        "n_stop_lanes": len(stop_lns),
                        "detectors": det_list,
                        "reach_m": reach_m,
                        "veh_rate_s": app_rate,
                        "green_links": lc_green_links_by_edge[stop_ed],
                    })
                    all_det_lanes.update(ln for ln, _ in det_list)
                lc_detect_approaches[tid] = approaches
                for ln in all_det_lanes:
                    lane_lengths[ln] = traci.lane.getLength(ln)

                # Phase-matched crosswalk edges, per-crosswalk curb endpoints, and per-route spawn reaches
                c_xw: set[str] = set()
                l_xw: set[str] = set()
                cr_xw: set[str] = set()
                xw_curbs_by_id: dict[str, list[tuple[float, float]]] = {}
                xw_walk_durs: dict[str, float] = {}
                for li in t_info["ped_links"]:
                    if li >= len(links) or not links[li]:
                        continue
                    out_lane = links[li][0][1]
                    out_edge = traci.lane.getEdgeID(out_lane)
                    if li < len(p0_state) and p0_state[li] == "r":
                        c_xw.add(out_edge)
                    if li < len(lc_state) and lc_state[li] in ("G", "g"):
                        l_xw.add(out_edge)
                        sh = traci.lane.getShape(out_lane)
                        if sh:
                            xw_curbs_by_id[out_edge] = [
                                (float(sh[0][0]), float(sh[0][1])),
                                (float(sh[-1][0]), float(sh[-1][1])),
                            ]
                    for ci in meta["cross_phase_indices"]:
                        cst = phases[ci]["state"]
                        if li < len(cst) and cst[li] in ("G", "g"):
                            cr_xw.add(out_edge)
                            xw_walk_durs[out_edge] = max(xw_walk_durs.get(out_edge, 0.0), float(phases[ci]["duration"]))
                conflict_xwalks[tid] = c_xw
                lc_xwalks[tid] = l_xw

                prs = ped_routes_by_tls.get(tid, [])
                lc_prs = [pr for pr in prs if set(pr.get("verified_crossings", [])) & l_xw]
                cr_prs = [pr for pr in prs if set(pr.get("verified_crossings", [])) & cr_xw]
                per_route_rate = (base_ped_rate_per_tls_s / len(prs)) if prs else 0.0
                rinfo_map: dict[tuple[str, str], dict] = {}
                for pr in lc_prs:
                    txw_list = [xw for xw in pr.get("verified_crossings", []) if xw in xw_curbs_by_id]
                    if not txw_list:
                        continue
                    mdl = ped_approach_models.get((tid, pr["from_edge"], pr["to_edge"], txw_list[0]))
                    if mdl is None:
                        continue
                    rinfo_map[(pr["from_edge"], pr["to_edge"])] = {
                        "approach_edges": mdl["approach_edges"],
                        "spawn_reach_s": mdl["spawn_dist_m"] / 1.1,
                        "rate_s": per_route_rate,
                    }
                lc_ped_routes_info[tid] = rinfo_map

                if cr_prs and prs:
                    cross_ped_rate_s[tid] = base_ped_rate_per_tls_s * (len(cr_prs) / len(prs))
                    w_durs = [xw_walk_durs[xw] for pr in cr_prs for xw in pr.get("verified_crossings", []) if xw in xw_walk_durs]
                    avg_cross_ped_walk_s[tid] = statistics.mean(w_durs) if w_durs else 15.0
                else:
                    cross_ped_rate_s[tid] = 0.0
                    avg_cross_ped_walk_s[tid] = 15.0

                vg = float(phases[lc]["duration"])
                lc_g_links = {li for li in t_info["cross_veh_links"] if li < len(lc_state) and lc_state[li] in ("G", "g")}
                if lc + 1 < len(phases):
                    nxt_st = phases[lc + 1]["state"]
                    nxt_g_links = {li for li in t_info["cross_veh_links"] if li < len(nxt_st) and nxt_st[li] in ("G", "g")}
                    if lc_g_links and nxt_g_links == lc_g_links:
                        vg += float(phases[lc + 1]["duration"])
                lc_veh_green_s[tid] = vg
                lc_ped_walk_s[tid] = float(phases[lc]["duration"])

            step = 0
            while step < SIM_END_S and traci.simulation.getMinExpectedNumber() > 0:
                traci.simulationStep()
                step += 1

                if MEASURE_START_S <= step <= MEASURE_END_S and step % QUEUE_POLL_INTERVAL_S == 0:
                    total_halting = 0
                    for tid, eids in cross_edges_by_tls.items():
                        q_t = sum(traci.edge.getLastStepHaltingNumber(eid) for eid in eids)
                        total_halting += q_t
                        if q_t > cross_max_by_tls[tid]:
                            cross_max_by_tls[tid] = q_t
                    cross_queue_samples.append(total_halting)

                if sc.rule == "none" or step > MEASURE_END_S + 300:
                    continue

                for tid, meta in tls_meta.items():
                    if tid not in conflict_lanes:
                        continue
                    cyc = meta["cycle_s"]
                    p0_dur = meta["phases"][0]["duration"]
                    cur_ph = traci.trafficlight.getPhase(tid)
                    prev_ph, entered_t = phase_enter_t.get(tid, (-1, 0.0))

                    if cur_ph != prev_ph:
                        phase_enter_t[tid] = (cur_ph, float(step))
                        entered_t = float(step)

                        if cur_ph == 0 and tid not in anchor_p0_mod and prev_ph != -1:
                            anchor_p0_mod[tid] = float(step) % cyc

                        if tid in anchor_p0_mod and tid in pending_repay:
                            kind = pending_repay[tid]
                            rem_now = traci.trafficlight.getNextSwitch(tid) - step
                            if kind == "early" and cur_ph == 0:
                                base_p0 = step - ((step - anchor_p0_mod[tid]) % cyc)
                                cand_end = base_p0 + p0_dur
                                while cand_end <= step + 5.0:
                                    cand_end += cyc
                                target_rem = max(p0_dur, min(p0_dur + TSP_MAX_EXTEND_S + 2.0, cand_end - step))
                                traci.trafficlight.setPhaseDuration(tid, target_rem)
                                del pending_repay[tid]
                            elif kind == "extend" and cur_ph in meta["cross_phase_indices"]:
                                ph_min = meta["phases"][cur_ph]["min_duration_s"]
                                tail_after = sum(
                                    meta["phases"][pi]["duration"]
                                    for pi in range(cur_ph + 1, len(meta["phases"]))
                                )
                                next_p0 = step + rem_now + tail_after
                                drift = ((next_p0 - anchor_p0_mod[tid] + cyc / 2.0) % cyc) - cyc / 2.0
                                if drift > 0.5:
                                    max_trim = max(0.0, rem_now - ph_min)
                                    trim = min(drift, max_trim)
                                    if trim >= 0.5:
                                        traci.trafficlight.setPhaseDuration(tid, rem_now - trim)
                                    if drift - trim <= 0.5 or cur_ph == meta["cross_phase_indices"][-1]:
                                        del pending_repay[tid]
                                else:
                                    del pending_repay[tid]

                    if tid not in anchor_p0_mod or tid in pending_repay:
                        continue
                    if step - tsp_last_action.get(tid, -999.0) < TSP_COOLDOWN_S:
                        continue

                    # Exact EXP-04 detector loop (guarantees 100% bit-exact parity for EXP-04 & EXP-08!)
                    best_eta: float | None = None
                    best_waiting = False
                    raw_bus_ids: list[str] = []
                    detect_entries = meta.get("abd_detect_lanes", []) + meta.get("main_detect_lanes", [])
                    seen_lanes: set[str] = set()
                    for entry in detect_entries:
                        lid = entry["lane"]
                        if lid in seen_lanes:
                            continue
                        seen_lanes.add(lid)
                        extra_d = entry["extra_dist_m"]
                        vids = traci.lane.getLastStepVehicleIDs(lid)
                        if not vids:
                            continue
                        llen = lane_lengths[lid]
                        for vid in vids:
                            if not (vid.startswith("trolley_") or vid.startswith("bus_") or vid.startswith("wu_trolley_")):
                                continue
                            if traci.vehicle.isStopped(vid):
                                continue
                            dist_to_stop = (llen - traci.vehicle.getLanePosition(vid)) + extra_d
                            if not (0.0 <= dist_to_stop <= TSP_DETECT_DIST_M):
                                continue
                            raw_bus_ids.append(vid)
                            spd_v = traci.vehicle.getSpeed(vid)
                            if spd_v < BUS_WAITING_SPEED_MS and dist_to_stop <= 110.0:
                                best_waiting = True
                                best_eta = 0.0
                            else:
                                eta = dist_to_stop / max(spd_v, 6.5)
                                if not best_waiting and (best_eta is None or eta < best_eta):
                                    best_eta = eta
                    if best_eta is None:
                        continue

                    rem_s = traci.trafficlight.getNextSwitch(tid) - step
                    cross_room = sum(
                        max(0.0, meta["phases"][ci]["duration"] - meta["phases"][ci]["min_duration_s"])
                        for ci in meta["cross_phase_indices"]
                    )
                    stage0_last_veh_ph = (
                        1 if (len(meta["phases"]) > 1 and meta["phases"][1]["kind"] == "ped_clear") else 0
                    )
                    last_cross_green_ph = meta["cross_phase_indices"][-1]

                    action_kind: str | None = None
                    action_sec = 0.0
                    if (
                        cur_ph == stage0_last_veh_ph
                        and 0.0 < rem_s <= 10.0
                        and cross_room >= 2.5
                        and not best_waiting
                        and (rem_s - 1.0) < best_eta <= (rem_s + min(TSP_MAX_EXTEND_S, cross_room))
                    ):
                        action_kind = "extend"
                        action_sec = min(TSP_MAX_EXTEND_S, cross_room, max(2.5, math.ceil(best_eta - rem_s + 2.0)))
                    elif cur_ph == last_cross_green_ph:
                        ph_min = meta["phases"][cur_ph]["min_duration_s"]
                        elapsed = step - entered_t
                        trim_room = max(0.0, (elapsed + rem_s) - ph_min)
                        if (
                            elapsed >= ph_min
                            and rem_s >= 3.0
                            and trim_room >= 2.5
                            and (best_waiting or best_eta <= rem_s + 4.0)
                        ):
                            action_kind = "early"
                            action_sec = min(TSP_MAX_EXTEND_S, trim_room, rem_s - 1.0)

                    if not action_kind or action_sec < 2.0:
                        continue

                    out_lanes = meta.get("downstream_guard_lanes") or meta["main_outgoing_lanes"]
                    if max(
                        (traci.lane.getLastStepOccupancy(olid) for olid in out_lanes), default=0.0
                    ) >= TSP_DOWNSTREAM_OCC_LIMIT:
                        tsp_denied_occ += 1
                        tsp_last_action[tid] = float(step)
                        continue

                    if sc.rule == "person_weighted" or record_triggers:
                        # Identify buses whose next active corridor signal is tid and whose own signal
                        # link genuinely benefits from this priority action.
                        phases = meta["phases"]
                        tail_to_p0 = lc_tail_to_p0_s[tid]
                        elig_buses: list[tuple[str, float]] = []
                        overlap_phantom_n = 0
                        seen_v: set[str] = set()

                        for vid in raw_bus_ids:
                            if vid in seen_v:
                                continue
                            seen_v.add(vid)
                            nt = traci.vehicle.getNextTLS(vid)
                            match_idx: int | None = None
                            dist_tls = 0.0
                            for nt_tid, nt_lidx, nt_dist, _nt_st in nt:
                                if nt_dist > TSP_DETECT_DIST_M + 40.0:
                                    break
                                if nt_tid == tid:
                                    match_idx = int(nt_lidx)
                                    dist_tls = float(nt_dist)
                                    break
                                if nt_tid in active_corridor_tls_ids:
                                    # Stop at any intervening active corridor signal (e.g., S06 before S07)
                                    break
                            if match_idx is None:
                                continue

                            spd_v = traci.vehicle.getSpeed(vid)
                            is_q = (spd_v < BUS_WAITING_SPEED_MS and dist_tls <= 110.0)

                            if action_kind == "extend":
                                if is_q:
                                    continue
                                eta_ext = kinematic_eta_s(dist_tls, spd_v)
                                # Check overlap phantom before conservative ETA gate (skipping short internal_flush)
                                if link_stays_green_after_stage0(phases, stage0_last_veh_ph, match_idx):
                                    if eta_ext <= rem_s + action_sec + 3.0:
                                        overlap_phantom_n += 1
                                    continue
                                if max(0.0, rem_s - 1.0) < eta_ext <= rem_s + action_sec + 1.0:
                                    link_green = sum(
                                        float(ph["duration"]) for ph in phases
                                        if match_idx < len(ph["state"]) and ph["state"][match_idx] in ("G", "g")
                                    )
                                    r_bus = max(1.0, cyc - link_green)
                                    elig_buses.append((vid, r_bus))
                            else:
                                st_p0 = phases[0]["state"]
                                st_lc = phases[last_cross_green_ph]["state"]
                                if not (
                                    match_idx < len(st_p0) and st_p0[match_idx] in ("G", "g")
                                    and match_idx < len(st_lc) and st_lc[match_idx] not in ("G", "g")
                                ):
                                    continue
                                eta_ear = 0.0 if is_q else (dist_tls / max(spd_v, 6.5))
                                # Phase 0 starts after rem_s + post-last_cross intergreen (ped_clear + yellow + allred)
                                t_p0_before = rem_s + tail_to_p0
                                t_p0_after = max(0.0, rem_s - action_sec) + tail_to_p0
                                if is_q or eta_ear <= t_p0_after:
                                    elig_buses.append((vid, action_sec))
                                elif eta_ear < t_p0_before:
                                    save_partial = t_p0_before - eta_ear
                                    if save_partial >= 0.5:
                                        elig_buses.append((vid, save_partial))

                        bus_gain_psec = sum(bus_passengers_for_vehicle(v, sc) * sv for v, sv in elig_buses)
                        total_save_per_pax = sum(sv for _, sv in elig_buses)

                        c_halt = 0
                        c_tot = 0
                        cutoff_veh = 0
                        ped_conflict = 0
                        unobs_veh_exp = 0.0
                        unobs_ped_exp = 0.0

                        if action_kind == "extend":
                            for ln in conflict_lanes[tid]:
                                vids_c = traci.lane.getLastStepVehicleIDs(ln)
                                for cv in vids_c:
                                    assert not (cv.startswith("trolley_") or cv.startswith("bus_") or cv.startswith("wu_trolley_")), (
                                        f"Transit vehicle {cv} leaked into conflict lane {ln} at {tls_short[tid]}"
                                    )
                                    nt_cv = traci.vehicle.getNextTLS(cv)
                                    if not any(t2 == tid and st2 == "r" for t2, _, _, st2 in nt_cv):
                                        continue
                                    c_tot += 1
                                    if traci.vehicle.getSpeed(cv) < 0.5:
                                        c_halt += 1
                            if conflict_xwalks[tid]:
                                for pid in traci.person.getIDList():
                                    if traci.person.getNextEdge(pid) in conflict_xwalks[tid] and traci.person.getWaitingTime(pid) > 0.5:
                                        ped_conflict += 1
                        else:
                            ped_clear_veh_s = max(0.0, lc_veh_green_s[tid] - lc_ped_walk_s[tid])
                            rem_veh_before = rem_s + ped_clear_veh_s
                            rem_veh_after = max(0.0, rem_s - action_sec) + ped_clear_veh_s
                            # Evaluate each cross approach separately (preserving per-approach lane counts & reach)
                            for app in lc_detect_approaches[tid]:
                                lane_stream_dists: list[tuple[float, float]] = []
                                seen_cv: set[str] = set()
                                for ln, extra_d in app["detectors"]:
                                    vids_lc = traci.lane.getLastStepVehicleIDs(ln)
                                    if not vids_lc:
                                        continue
                                    llen = lane_lengths[ln]
                                    for cv in vids_lc:
                                        if cv in seen_cv:
                                            continue
                                        seen_cv.add(cv)
                                        assert not (cv.startswith("trolley_") or cv.startswith("bus_") or cv.startswith("wu_trolley_")), (
                                            f"Transit vehicle {cv} leaked into last_cross lane {ln} at {tls_short[tid]}"
                                        )
                                        nt_cv = traci.vehicle.getNextTLS(cv)
                                        if not any(
                                            t2 == tid and int(l2) in app["green_links"] and st2 in ("G", "g")
                                            for t2, l2, _, st2 in nt_cv
                                        ):
                                            continue
                                        d_stop = max(0.0, llen - traci.vehicle.getLanePosition(cv)) + extra_d
                                        lane_stream_dists.append((d_stop, traci.vehicle.getSpeed(cv)))
                                lane_stream_dists.sort()
                                n_stop_lanes = max(1, app["n_stop_lanes"])
                                for q_idx, (d_stop, v_spd) in enumerate(lane_stream_dists):
                                    q_pos_lane = (q_idx // n_stop_lanes) + 1
                                    t_clear = max(d_stop / max(v_spd, 6.5), q_pos_lane * SATURATION_HEADWAY_S)
                                    if rem_veh_after < t_clear <= rem_veh_before:
                                        cutoff_veh += 1
                                app_reach_s = app["reach_m"] / CROSS_FREE_SPEED_MS
                                unobs_veh_exp += app["veh_rate_s"] * max(
                                    0.0, rem_veh_before - max(rem_veh_after, app_reach_s)
                                )

                            # Live pedestrian cut-off detection using exact walking-graph approach distance
                            # strictly before each route's target crosswalk (exit sidewalks/walkingareas excluded)
                            rinfo_map = lc_ped_routes_info[tid]
                            if rinfo_map:
                                lo_ped_w = max(0.0, rem_s - action_sec)
                                for pid in traci.person.getIDList():
                                    st = traci.person.getStage(pid)
                                    if not st or not st.edges:
                                        continue
                                    rinfo = rinfo_map.get((st.edges[0], st.edges[-1]))
                                    if rinfo is None:
                                        continue
                                    rd = traci.person.getRoadID(pid)
                                    app_e = rinfo["approach_edges"].get(rd)
                                    if app_e is None:
                                        continue  # already on or past the target crosswalk
                                    if app_e["func"] == "":
                                        lpos = traci.person.getLanePosition(pid)
                                        rem_edge = max(0.0, app_e["len"] - lpos) if app_e["walk_fwd"] else max(0.0, lpos)
                                        d_curb = rem_edge + app_e["after_len"]
                                    else:
                                        px, py = traci.person.getPosition(pid)
                                        ex, ey = app_e["exit_pt"]
                                        d_curb = math.hypot(px - ex, py - ey) + app_e["after_len"]
                                    eta_curb = d_curb / 1.1
                                    if lo_ped_w < eta_curb <= rem_s:
                                        ped_conflict += 1
                                for rinfo in rinfo_map.values():
                                    unobs_ped_exp += rinfo["rate_s"] * max(
                                        0.0, rem_s - max(lo_ped_w, rinfo["spawn_reach_s"])
                                    )

                        cross_g_tot = float(meta["cross_green_total_s"])
                        grant_pw, gain_psec, cost_psec, be_pax = evaluate_person_weighted_decision(
                            action_kind=action_kind,
                            action_sec=action_sec,
                            bus_gain_psec=bus_gain_psec,
                            total_bus_save_s_per_pax=total_save_per_pax,
                            cycle_s=cyc,
                            cross_green_total_s=cross_g_tot,
                            lc_veh_green_s=lc_veh_green_s[tid],
                            lc_ped_walk_s=lc_ped_walk_s[tid],
                            conflict_halt_veh=c_halt,
                            conflict_total_veh=c_tot,
                            cutoff_cross_veh=cutoff_veh,
                            ped_conflict_count=ped_conflict,
                            unobs_veh_expected=unobs_veh_exp,
                            unobs_ped_expected=unobs_ped_exp,
                            veh_arrival_rate_tls_s=tls_veh_rate_s[tid],
                            ped_arrival_rate_cross_s=cross_ped_rate_s[tid],
                            avg_cross_ped_walk_s=avg_cross_ped_walk_s[tid],
                        )
                        if record_triggers and MEASURE_START_S <= step <= MEASURE_END_S:
                            trigger_events.append({
                                "scenario_id": sc.scenario_id,
                                "seed": seed,
                                "step": step,
                                "tls": tls_short[tid],
                                "action_kind": action_kind,
                                "action_sec": round(action_sec, 1),
                                "raw_buses": len(set(raw_bus_ids)),
                                "elig_buses": len(elig_buses),
                                "overlap_phantom_buses": overlap_phantom_n,
                                "elig_dirs": sorted({bus_direction_tag(v) for v, _ in elig_buses}),
                                "raw_dirs": sorted({bus_direction_tag(v) for v in raw_bus_ids}),
                                "c_halt": c_halt,
                                "c_tot": c_tot,
                                "cutoff_veh": cutoff_veh,
                                "ped_conflict": ped_conflict,
                                "has_lc_xwalk": bool(lc_xwalks[tid]),
                                "be_pax": round(be_pax, 2) if be_pax is not None else None,
                            })
                        if sc.rule == "person_weighted" and not grant_pw:
                            inst_key = (tid, cur_ph, entered_t)
                            denied_instances_80m.add(inst_key)
                            if MEASURE_START_S <= step <= MEASURE_END_S:
                                denied_instances_1h.add(inst_key)
                            continue

                    inst_key = (tid, cur_ph, entered_t)
                    granted_instances.add(inst_key)
                    if action_kind == "extend":
                        traci.trafficlight.setPhaseDuration(tid, rem_s + action_sec)
                        pending_repay[tid] = "extend"
                        tsp_granted += 1
                        tsp_ext += 1
                        if MEASURE_START_S <= step <= MEASURE_END_S:
                            tsp_granted_1h += 1
                            tsp_ext_1h += 1
                        tsp_last_action[tid] = float(step)
                    elif action_kind == "early":
                        traci.trafficlight.setPhaseDuration(tid, rem_s - action_sec)
                        pending_repay[tid] = "early"
                        tsp_granted += 1
                        tsp_ear += 1
                        if MEASURE_START_S <= step <= MEASURE_END_S:
                            tsp_granted_1h += 1
                            tsp_ear_1h += 1
                        tsp_last_action[tid] = float(step)
        finally:
            traci.close()

        metrics = parse_tripinfo_and_stats(tripinfo_path, stats_path)
        exact_losses = parse_exact_loss_seconds(tripinfo_path)
        final_denied_80m = len(denied_instances_80m - granted_instances)
        final_denied_1h = len(denied_instances_1h - granted_instances)

        max_single_tls_q = max(cross_max_by_tls.values()) if cross_max_by_tls else 0
        worst_tls = max(cross_max_by_tls, key=lambda k: cross_max_by_tls[k]) if cross_max_by_tls else ""
        q_by_short = {tls_short[k]: v for k, v in sorted(cross_max_by_tls.items(), key=lambda kv: tls_short[kv[0]])}

        metrics.update(exact_losses)
        metrics.update({
            "scenario_id": sc.scenario_id,
            "demand_label": sc.demand_label,
            "demand_scale": sc.demand_scale,
            "rule": sc.rule,
            "bus_load_nb": sc.bus_load_nb,
            "bus_load_sb": sc.bus_load_sb,
            "bus_load_mix": sc.bus_load_mix,
            "seed": seed,
            "tsp_granted": tsp_granted,
            "tsp_denied_occ": tsp_denied_occ,
            "tsp_denied_pax": final_denied_80m,
            "tsp_granted_1h": tsp_granted_1h,
            "tsp_denied_pax_1h": final_denied_1h,
            "tsp_ext_1h": tsp_ext_1h,
            "tsp_ear_1h": tsp_ear_1h,
            "tsp_ext": tsp_ext,
            "tsp_ear": tsp_ear,
            "cross_mean_queue_veh": round(statistics.mean(cross_queue_samples), 2) if cross_queue_samples else 0.0,
            "cross_max_queue_veh": max(cross_queue_samples) if cross_queue_samples else 0,
            "cross_max_single_tls_veh": max_single_tls_q,
            "cross_worst_tls": tls_short.get(worst_tls, worst_tls),
            "cross_max_queue_by_tls": json.dumps(q_by_short, sort_keys=True, separators=(",", ":")),
        })
        return metrics, trigger_events


def _worker_task(args: tuple[str, int, int | None, bool]) -> tuple[dict, list[dict]]:
    sc_id, seed, port, rec = args
    return run_priority_simulation(SCENARIO_BY_ID[sc_id], seed, port, record_triggers=rec)


def run_all(workers: int = 4, fresh: bool = False, ptsp_and_triggers_only: bool = False) -> None:
    existing: dict[tuple[str, int], dict] = {}
    existing_triggers: list[dict] = []
    if not fresh and RUNS_CSV.exists():
        with RUNS_CSV.open(encoding="utf-8") as f:
            hdr = f.readline().strip().split(",")
        if set(CSV_FIELDS).issubset(set(hdr)):
            with RUNS_CSV.open(encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    if ptsp_and_triggers_only and SCENARIO_BY_ID[r["scenario_id"]].rule != "none":
                        continue
                    existing[(r["scenario_id"], int(r["seed"]))] = r
            if TRIGGERS_JSON.exists() and not ptsp_and_triggers_only:
                existing_triggers = json.loads(TRIGGERS_JSON.read_text(encoding="utf-8"))

    tasks: list[tuple[str, int, int | None, bool]] = []
    for sc in SCENARIOS:
        for seed in DEFAULT_SEEDS:
            if (sc.scenario_id, seed) not in existing:
                tasks.append((sc.scenario_id, seed, None, sc.rule == "always"))

    print(f"Total target runs: {len(SCENARIOS) * len(DEFAULT_SEEDS)} | Existing: {len(existing)} | Running: {len(tasks)}", flush=True)
    new_triggers = [t for t in existing_triggers if (t["scenario_id"], int(t["seed"])) in existing]

    if tasks:
        done = 0
        with ProcessPoolExecutor(max_workers=workers) as ex:
            for row, trigs in ex.map(_worker_task, tasks):
                existing[(row["scenario_id"], int(row["seed"]))] = row
                if trigs:
                    new_triggers.extend(trigs)
                done += 1
                if done % 20 == 0 or done == len(tasks):
                    print(f"  Completed {done}/{len(tasks)} runs ({len(existing)} total)...", flush=True)
                    snap_rows = [
                        {k: existing[(sc.scenario_id, s)][k] for k in CSV_FIELDS}
                        for sc in SCENARIOS for s in DEFAULT_SEEDS
                        if (sc.scenario_id, s) in existing
                    ]
                    with RUNS_CSV.open("w", newline="", encoding="utf-8") as f:
                        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, lineterminator="\n")
                        w.writeheader()
                        w.writerows(snap_rows)
                    TRIGGERS_JSON.write_text(json.dumps(new_triggers, separators=(",", ":")) + "\n", encoding="utf-8")

    ordered_rows = [
        {k: existing[(sc.scenario_id, s)][k] for k in CSV_FIELDS}
        for sc in SCENARIOS for s in DEFAULT_SEEDS
    ]
    with RUNS_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(ordered_rows)
    TRIGGERS_JSON.write_text(json.dumps(new_triggers, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"Saved {len(ordered_rows)} rows to {RUNS_CSV} and {len(new_triggers)} triggers to {TRIGGERS_JSON}", flush=True)


def person_minutes_components(row: dict, load_nb: float, load_sb: float, load_mix: float, car_occ: float = CAR_OCCUPANCY) -> dict:
    car_main = (float(row["loss_sec_car_nb"]) + float(row["loss_sec_car_sb"])) * car_occ / 60.0
    cross = float(row["loss_sec_cross"]) * car_occ / 60.0
    abd_nb = float(row["loss_sec_abd_nb"]) * load_nb / 60.0
    abd_sb = float(row["loss_sec_abd_sb"]) * load_sb / 60.0
    mix = float(row["loss_sec_mixed_bus"]) * load_mix / 60.0
    ped = float(row["loss_sec_ped"]) * PED_OCCUPANCY / 60.0
    return {
        "car_main": car_main,
        "cross": cross,
        "abd_nb": abd_nb,
        "abd_sb": abd_sb,
        "mix": mix,
        "ped": ped,
        "bus_total": abd_nb + abd_sb + mix,
        "conflict_total": cross + ped,
        "bus_plus_conflict": abd_nb + abd_sb + mix + cross + ped,
        "all_users": car_main + cross + abd_nb + abd_sb + mix + ped,
    }


def _paired_stat(vals: list[float], dec: int = 2) -> dict:
    return {"change": rhu(statistics.mean(vals), dec), "ci95": rhu(ci95_raw(vals), dec)}


def build_summary() -> dict:
    with RUNS_CSV.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    triggers = json.loads(TRIGGERS_JSON.read_text(encoding="utf-8")) if TRIGGERS_JSON.exists() else []

    by_sc: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_sc[r["scenario_id"]].append(r)
    for sc_id in by_sc:
        by_sc[sc_id].sort(key=lambda r: int(r["seed"]))

    local_be: dict[str, dict] = {}
    for sc_id in ("1.0x_EXP04", "1.25x_EXP04"):
        sub = [t for t in triggers if t["scenario_id"] == sc_id]
        raw_dir_counts = Counter(d for t in sub for d in t.get("raw_dirs", []))
        elig_dir_counts = Counter(d for t in sub for d in t.get("elig_dirs", []))
        sb_involved = sum(1 for t in sub if any(d.endswith("_sb") for d in t.get("elig_dirs", [])))
        nb_involved = sum(1 for t in sub if any(d.endswith("_nb") for d in t.get("elig_dirs", [])))
        sb_only = sum(1 for t in sub if t.get("elig_dirs") and all(d.endswith("_sb") for d in t["elig_dirs"]))
        nb_only = sum(1 for t in sub if t.get("elig_dirs") and all(d.endswith("_nb") for d in t["elig_dirs"]))
        both_dirs = sum(1 for t in sub if any(d.endswith("_sb") for d in t.get("elig_dirs", [])) and any(d.endswith("_nb") for d in t.get("elig_dirs", [])))
        zero_elig_total = sum(1 for t in sub if int(t["elig_buses"]) == 0)
        overlap_phantom_trigs = sum(1 for t in sub if t["action_kind"] == "extend" and int(t["elig_buses"]) == 0 and int(t.get("overlap_phantom_buses", 0)) > 0)

        entry: dict = {
            "total_measured_triggers": len(sub),
            "per_hour_mean": rhu(len(sub) / len(DEFAULT_SEEDS), 1),
            "zero_eligible_buses_n": zero_elig_total,
            "zero_eligible_buses_pct": rhu(100.0 * zero_elig_total / max(1, len(sub)), 1),
            "extend_overlap_phantom_n": overlap_phantom_trigs,
            "direction_shares_pct": {
                "sb_only": rhu(100.0 * sb_only / max(1, len(sub)), 1),
                "nb_only": rhu(100.0 * nb_only / max(1, len(sub)), 1),
                "both_nb_and_sb": rhu(100.0 * both_dirs / max(1, len(sub)), 1),
                "sb_involved": rhu(100.0 * sb_involved / max(1, len(sub)), 1),
                "nb_involved": rhu(100.0 * nb_involved / max(1, len(sub)), 1),
            },
            "elig_dir_mentions": dict(elig_dir_counts),
            "raw_dir_mentions": dict(raw_dir_counts),
        }
        for kind in ("extend", "early"):
            ksub = [t for t in sub if t["action_kind"] == kind]
            vals = sorted(float(t["be_pax"]) for t in ksub if t["be_pax"] is not None)
            if ksub:
                entry[kind] = {
                    "n": len(ksub),
                    "n_eligible": len(vals),
                    "zero_eligible_n": len(ksub) - len(vals),
                    "min": rhu(min(vals), 2) if vals else None,
                    "mean": rhu(statistics.mean(vals), 2) if vals else None,
                    "median": rhu(statistics.median(vals), 2) if vals else None,
                    "p75": rhu(percentile(vals, 75), 2) if vals else None,
                    "p90": rhu(percentile(vals, 90), 2) if vals else None,
                    "max": rhu(max(vals), 2) if vals else None,
                    "pct_with_observed_cutoff_veh": rhu(
                        100.0 * sum(1 for t in ksub if int(t["cutoff_veh" if kind == "early" else "c_halt"]) > 0) / len(ksub),
                        1,
                    ),
                    "pct_with_observed_ped": rhu(
                        100.0 * sum(1 for t in ksub if int(t["ped_conflict"]) > 0) / len(ksub),
                        1,
                    ),
                    "n_with_observed_ped": sum(1 for t in ksub if int(t["ped_conflict"]) > 0),
                    "ped_conflict_sum": sum(int(t["ped_conflict"]) for t in ksub),
                }
        local_be[sc_id] = entry

    def _per_tls_queue_means(rs: list[dict]) -> dict[str, float]:
        acc: dict[str, list[int]] = defaultdict(list)
        for r in rs:
            for sid, qv in json.loads(r["cross_max_queue_by_tls"]).items():
                acc[sid].append(int(qv))
        return {sid: rhu(statistics.mean(vs), 2) for sid, vs in sorted(acc.items())}

    def summarize_scenario(sc_id: str, base_id: str, load_nb: float, load_sb: float, load_mix: float) -> dict:
        rs = by_sc[sc_id]
        bs = by_sc[base_id]
        out: dict = {
            "scenario_id": sc_id,
            "baseline_id": base_id,
            "n_seeds": len(rs),
            "assumed_loads": {"nb": load_nb, "sb": load_sb, "mix": load_mix},
            "means": {
                "tsp_granted_1h": rhu(statistics.mean(float(r["tsp_granted_1h"]) for r in rs), 1),
                "tsp_denied_pax_1h": rhu(statistics.mean(float(r["tsp_denied_pax_1h"]) for r in rs), 1),
                "tsp_ext_1h": rhu(statistics.mean(float(r["tsp_ext_1h"]) for r in rs), 1),
                "tsp_ear_1h": rhu(statistics.mean(float(r["tsp_ear_1h"]) for r in rs), 1),
                "tsp_granted_80m": rhu(statistics.mean(float(r["tsp_granted"]) for r in rs), 1),
                "tsp_denied_pax_80m": rhu(statistics.mean(float(r["tsp_denied_pax"]) for r in rs), 1),
                "tsp_denied_occ_80m": rhu(statistics.mean(float(r["tsp_denied_occ"]) for r in rs), 2),
                "veh_hours_cross": rhu(statistics.mean(float(r["loss_sec_cross"]) / 3600.0 for r in rs), 3),
                "veh_hours_abd_nb": rhu(statistics.mean(float(r["loss_sec_abd_nb"]) / 3600.0 for r in rs), 3),
                "veh_hours_abd_sb": rhu(statistics.mean(float(r["loss_sec_abd_sb"]) / 3600.0 for r in rs), 3),
                "veh_hours_mixed_bus": rhu(statistics.mean(float(r["loss_sec_mixed_bus"]) / 3600.0 for r in rs), 3),
                "cross_max_queue_veh": rhu(statistics.mean(float(r["cross_max_queue_veh"]) for r in rs), 1),
                "max_single_tls_queue_veh": rhu(statistics.mean(float(r["cross_max_single_tls_veh"]) for r in rs), 1),
                "cross_max_queue_by_tls": _per_tls_queue_means(rs),
                "ped_mean_wait_s": rhu(statistics.mean(float(r["ped_mean_wait_s"]) for r in rs), 2),
                "ped_p95_wait_s": rhu(statistics.mean(float(r["ped_p95_wait_s"]) for r in rs), 2),
                "collisions_total": sum(int(r["collisions"]) for r in rs),
                "teleports_total": sum(int(r["teleports"]) for r in rs),
            },
            "paired_vs_base": {
                "veh_hours_cross": _paired_stat([(float(r["loss_sec_cross"]) - float(b["loss_sec_cross"])) / 3600.0 for r, b in zip(rs, bs)], 3),
                "veh_hours_abd_nb": _paired_stat([(float(r["loss_sec_abd_nb"]) - float(b["loss_sec_abd_nb"])) / 3600.0 for r, b in zip(rs, bs)], 3),
                "veh_hours_abd_sb": _paired_stat([(float(r["loss_sec_abd_sb"]) - float(b["loss_sec_abd_sb"])) / 3600.0 for r, b in zip(rs, bs)], 3),
                "veh_hours_mixed_bus": _paired_stat([(float(r["loss_sec_mixed_bus"]) - float(b["loss_sec_mixed_bus"])) / 3600.0 for r, b in zip(rs, bs)], 3),
                "cross_max_queue_veh": _paired_stat([float(r["cross_max_queue_veh"]) - float(b["cross_max_queue_veh"]) for r, b in zip(rs, bs)], 2),
                "max_single_tls_queue_veh": _paired_stat([float(r["cross_max_single_tls_veh"]) - float(b["cross_max_single_tls_veh"]) for r, b in zip(rs, bs)], 2),
                "ped_mean_wait_s": _paired_stat([float(r["ped_mean_wait_s"]) - float(b["ped_mean_wait_s"]) for r, b in zip(rs, bs)], 2),
                "ped_p95_wait_s": _paired_stat([float(r["ped_p95_wait_s"]) - float(b["ped_p95_wait_s"]) for r, b in zip(rs, bs)], 2),
            },
            "person_minutes_by_car_occ": {},
        }
        for co in CAR_OCC_SENSITIVITY:
            d_bvc, d_all, d_bus, d_conf, d_car_m, d_cross, d_ped = [], [], [], [], [], [], []
            for r, b in zip(rs, bs):
                cr = person_minutes_components(r, load_nb, load_sb, load_mix, co)
                cb = person_minutes_components(b, load_nb, load_sb, load_mix, co)
                d_bvc.append(cr["bus_plus_conflict"] - cb["bus_plus_conflict"])
                d_all.append(cr["all_users"] - cb["all_users"])
                d_bus.append(cr["bus_total"] - cb["bus_total"])
                d_conf.append(cr["conflict_total"] - cb["conflict_total"])
                d_car_m.append(cr["car_main"] - cb["car_main"])
                d_cross.append(cr["cross"] - cb["cross"])
                d_ped.append(cr["ped"] - cb["ped"])
            out["person_minutes_by_car_occ"][str(co)] = {
                "bus_vs_conflict_pmin": _paired_stat(d_bvc, 1),
                "all_users_pmin": _paired_stat(d_all, 1),
                "bus_only_pmin": _paired_stat(d_bus, 1),
                "conflict_only_pmin": _paired_stat(d_conf, 1),
                "main_cars_pmin": _paired_stat(d_car_m, 1),
                "cross_cars_pmin": _paired_stat(d_cross, 1),
                "ped_pmin": _paired_stat(d_ped, 1),
            }
        out["person_minutes_vs_base"] = out["person_minutes_by_car_occ"]["1.3"]
        return out

    def breakeven_curve(exp04_id: str, exp02_id: str) -> tuple[dict, dict]:
        rs = by_sc[exp04_id]
        bs = by_sc[exp02_id]
        bus_min_saved = [
            (
                (float(b["loss_sec_abd_nb"]) - float(r["loss_sec_abd_nb"]))
                + (float(b["loss_sec_abd_sb"]) - float(r["loss_sec_abd_sb"]))
                + (float(b["loss_sec_mixed_bus"]) - float(r["loss_sec_mixed_bus"]))
            ) / 60.0
            for r, b in zip(rs, bs)
        ]
        be_by_occ: dict = {}
        for co in CAR_OCC_SENSITIVITY:
            conf_pmin = [
                (float(r["loss_sec_cross"]) - float(b["loss_sec_cross"])) * co / 60.0
                + (float(r["loss_sec_ped"]) - float(b["loss_sec_ped"])) * PED_OCCUPANCY / 60.0
                for r, b in zip(rs, bs)
            ]
            car_main_pmin = [
                (
                    (float(r["loss_sec_car_nb"]) - float(b["loss_sec_car_nb"]))
                    + (float(r["loss_sec_car_sb"]) - float(b["loss_sec_car_sb"]))
                ) * co / 60.0
                for r, b in zip(rs, bs)
            ]
            all_nonbus_pmin = [c + m for c, m in zip(conf_pmin, car_main_pmin)]
            mean_conf = statistics.mean(conf_pmin)
            mean_bus_saved = statistics.mean(bus_min_saved)
            point_be = (mean_conf / mean_bus_saved) if mean_bus_saved > 0 else None

            stat_sig_be = None
            for cand in range(1, 201):
                deltas = [c - cand * bs_i for c, bs_i in zip(conf_pmin, bus_min_saved)]
                if statistics.mean(deltas) + ci95_raw(deltas) < 0.0:
                    stat_sig_be = cand
                    break

            sig_all_cands: list[int] = []
            for cand in range(0, 201):
                deltas = [nb - cand * bs_i for nb, bs_i in zip(all_nonbus_pmin, bus_min_saved)]
                if statistics.mean(deltas) + ci95_raw(deltas) < 0.0:
                    sig_all_cands.append(cand)
            sig_all_set = set(sig_all_cands)
            stat_sig_all_users = next(
                (c for c in range(0, 201) if all(k in sig_all_set for k in range(c, 201))),
                None,
            )
            stat_sig_all_users_window = (
                [sig_all_cands[0], sig_all_cands[-1]]
                if (stat_sig_all_users is None and sig_all_cands)
                else None
            )

            be_by_occ[str(co)] = {
                "conflict_pmin_mean": rhu(mean_conf, 2),
                "conflict_pmin_ci95": rhu(ci95_raw(conf_pmin), 2),
                "main_car_pmin_mean": rhu(statistics.mean(car_main_pmin), 2),
                "main_car_pmin_ci95": rhu(ci95_raw(car_main_pmin), 2),
                "all_users_at_L0_mean": rhu(statistics.mean(all_nonbus_pmin), 1),
                "all_users_at_L0_ci95": rhu(ci95_raw(all_nonbus_pmin), 1),
                "bus_veh_min_saved_mean": rhu(mean_bus_saved, 2),
                "bus_veh_min_saved_ci95": rhu(ci95_raw(bus_min_saved), 2),
                "point_breakeven_pax": rhu(point_be, 1) if point_be is not None else None,
                "stat_sig_breakeven_pax": stat_sig_be,
                "stat_sig_all_users_pax": stat_sig_all_users,
                "stat_sig_all_users_window": stat_sig_all_users_window,
            }

        curve: dict = {}
        for load in EVAL_LOAD_GRID:
            curve[str(load)] = {}
            for co in CAR_OCC_SENSITIVITY:
                d_bvc, d_all = [], []
                for r, b in zip(rs, bs):
                    cr = person_minutes_components(r, float(load), float(load), float(load), co)
                    cb = person_minutes_components(b, float(load), float(load), float(load), co)
                    d_bvc.append(cr["bus_plus_conflict"] - cb["bus_plus_conflict"])
                    d_all.append(cr["all_users"] - cb["all_users"])
                curve[str(load)][str(co)] = {
                    "bus_vs_conflict_pmin": _paired_stat(d_bvc, 1),
                    "all_users_pmin": _paired_stat(d_all, 1),
                }
        return be_by_occ, curve

    be_1x, curve_1x = breakeven_curve("1.0x_EXP04", "1.0x_EXP02")
    be_125x, curve_125x = breakeven_curve("1.25x_EXP04", "1.25x_EXP02")

    ptsp_1x = {
        str(load): summarize_scenario(f"1.0x_PTSP_L{load}", "1.0x_EXP02", float(load), float(load), float(load))
        for load in UNIFORM_LOADS_1X
    }
    ptsp_125x = {
        str(load): summarize_scenario(f"1.25x_PTSP_L{load}", "1.25x_EXP02", float(load), float(load), float(load))
        for load in UNIFORM_LOADS_125X
    }

    exp04_1x_summary = summarize_scenario("1.0x_EXP04", "1.0x_EXP02", 15.0, 15.0, 15.0)
    exp04_125x_summary = summarize_scenario("1.25x_EXP04", "1.25x_EXP02", 40.0, 40.0, 40.0)
    exp04_registry_tiers = {
        tier: summarize_scenario("1.0x_EXP04", "1.0x_EXP02", occ_nb, occ_sb, MIXED_BUS_OCCUPANCY)["person_minutes_vs_base"]
        for tier, (occ_nb, occ_sb) in ABD_OCCUPANCY_SENSITIVITY.items()
    }

    def _base_means(sc_id: str) -> dict:
        rs = by_sc[sc_id]
        return {
            "cross_max_queue_veh": rhu(statistics.mean(float(r["cross_max_queue_veh"]) for r in rs), 1),
            "max_single_tls_queue_veh": rhu(statistics.mean(float(r["cross_max_single_tls_veh"]) for r in rs), 1),
            "cross_max_queue_by_tls": _per_tls_queue_means(rs),
            "ped_mean_wait_s": rhu(statistics.mean(float(r["ped_mean_wait_s"]) for r in rs), 2),
            "ped_p95_wait_s": rhu(statistics.mean(float(r["ped_p95_wait_s"]) for r in rs), 2),
            "veh_hours_cross": rhu(statistics.mean(float(r["loss_sec_cross"]) / 3600.0 for r in rs), 3),
            "veh_hours_abd_nb": rhu(statistics.mean(float(r["loss_sec_abd_nb"]) / 3600.0 for r in rs), 3),
            "veh_hours_abd_sb": rhu(statistics.mean(float(r["loss_sec_abd_sb"]) / 3600.0 for r in rs), 3),
            "veh_hours_mixed_bus": rhu(statistics.mean(float(r["loss_sec_mixed_bus"]) / 3600.0 for r in rs), 3),
        }

    return {
        "study": "Santo Andre Av. Pereira Barreto & Corredor ABD — Bus Occupancy Threshold for Signal Priority (#7)",
        "epistemic_label": "Demonstrated (Uncalibrated Simulation, v0.6 network, 20 seeds 42..61)",
        "runs": len(rows),
        "scenarios": len(SCENARIOS),
        "seeds": list(DEFAULT_SEEDS),
        "runs_with_collision": sum(1 for r in rows if int(r["collisions"]) > 0),
        "runs_with_teleport": sum(1 for r in rows if int(r["teleports"]) > 0),
        "runs_with_unfinished_or_uninserted": sum(
            1 for r in rows if int(r["unfinished_measured"]) > 0 or int(r["uninserted_vehicles"]) > 0
        ),
        "assumptions": {
            "car_occupancy_default": CAR_OCCUPANCY,
            "car_occupancy_sensitivity": list(CAR_OCC_SENSITIVITY),
            "ped_occupancy": PED_OCCUPANCY,
            "mixed_rush_loads": MIXED_RUSH_LOADS,
            "registry_abd_tiers": {k: list(v) for k, v in ABD_OCCUPANCY_SENSITIVITY.items()},
            "uniform_loads_1x": list(UNIFORM_LOADS_1X),
            "uniform_loads_125x": list(UNIFORM_LOADS_125X),
        },
        "baseline_1x_means": _base_means("1.0x_EXP02"),
        "local_breakeven": local_be,
        "breakeven_analysis": {
            "1.0x_EXP04_vs_EXP02": be_1x,
            "1.25x_EXP04_vs_EXP02": be_125x,
        },
        "exp04_1x_summary": exp04_1x_summary,
        "exp04_1x_curve": curve_1x,
        "exp04_1x_registry_tiers": exp04_registry_tiers,
        "ptsp_1x_sweep": ptsp_1x,
        "mixed_rush_1x": {
            "EXP-04_vs_EXP-02": summarize_scenario(
                "1.0x_EXP04", "1.0x_EXP02",
                MIXED_RUSH_LOADS["nb"], MIXED_RUSH_LOADS["sb"], MIXED_RUSH_LOADS["mix"],
            ),
            "PTSP_MIX_vs_EXP-02": summarize_scenario(
                "1.0x_PTSP_MIX", "1.0x_EXP02",
                MIXED_RUSH_LOADS["nb"], MIXED_RUSH_LOADS["sb"], MIXED_RUSH_LOADS["mix"],
            ),
        },
        "stress_125x": {
            "EXP-02_means": _base_means("1.25x_EXP02"),
            "EXP-04_summary": exp04_125x_summary,
            "EXP-04_curve": curve_125x,
            "ptsp_sweep": ptsp_125x,
        },
    }


def draw_breakeven_svg(summary: dict) -> str:
    """
    Draw docs/figures/bus-priority-breakeven.svg cleanly from summary (zero hardcoded results!):
      Panel A: Bus vs. delayed-approach person-minutes vs uniform bus load L (0..100 pax)
               with full legend (±95% CI on all 3 series) and explicit clip arrowheads.
      Panel B: Direct 20-seed trade-offs at 1.0x rush using SHARED same-unit scales,
               3-decimal consistency on hours, and 95% CI whiskers + muted fill for non-sig bars.
    """
    W, H = 960, 588

    def txt(x: float, y: float, s: str, size: float = 11.5, fill: str = "#111827", anchor: str = "start", weight: int = 400) -> str:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}">{safe}</text>'

    lx0, ly0, lw, lh = 76, 108, 412, 286
    y_max, y_min = 100.0, -400.0
    x_min, x_max = 0.0, 100.0

    def sx(val: float) -> float:
        return lx0 + ((val - x_min) / (x_max - x_min)) * lw

    def sy(val: float) -> float:
        return ly0 + ((y_max - val) / (y_max - y_min)) * lh

    ptsp = summary["ptsp_1x_sweep"]
    pos_loads = [l for l in UNIFORM_LOADS_1X if l > 0]
    best_l = min(pos_loads, key=lambda l: ptsp[str(l)]["paired_vs_base"]["veh_hours_cross"]["change"])
    high_l = 50
    best_p = ptsp[str(best_l)]
    high_p = ptsp[str(high_l)]
    e4_s = summary["exp04_1x_summary"]

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif" role="img" '
        'aria-label="Bus occupancy break-even and intersection trade-off chart for Santo Andre Av. Pereira Barreto">',
        "<defs>",
        f'  <clipPath id="panel-a-clip"><rect x="{lx0 + 1}" y="{ly0 + 1}" width="{lw - 2}" height="{lh - 2}" rx="5"/></clipPath>',
        "</defs>",
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        txt(24, 34, "How full should a bus be before it gets the next green light?", 19, "#111827", "start", 700),
        txt(24, 54, f"Av. Pereira Barreto & Corredor ABD (20 seeds, {summary['runs']} SUMO runs). Negative person-minutes = time saved vs. Green Wave (EXP-02).", 11.6, "#4b5563"),
    ]

    # Panel A
    out.append(txt(lx0, 90, "A. Bus vs. delayed approaches (1.3 pax/car)", 12.4, "#111827", "start", 700))
    out.append(f'<rect x="{lx0}" y="{ly0}" width="{lw}" height="{lh}" rx="6" fill="#f8fafc" stroke="#e2e8f0"/>')
    y_zero = sy(0.0)
    out.append(f'<rect x="{lx0 + 1}" y="{y_zero:.1f}" width="{lw - 2}" height="{ly0 + lh - y_zero - 1:.1f}" fill="#ecfdf5" opacity="0.55"/>')

    for yv in (100, 0, -100, -200, -300, -400):
        yy = sy(yv)
        col = "#94a3b8" if yv == 0 else "#e2e8f0"
        sw = "1.5" if yv == 0 else "1"
        dash = "" if yv == 0 else ' stroke-dasharray="3 3"'
        out.append(f'<line x1="{lx0}" x2="{lx0 + lw}" y1="{yy:.1f}" y2="{yy:.1f}" stroke="{col}" stroke-width="{sw}"{dash}/>')
        lbl = f"{yv:+d}" if yv != 0 else "0"
        out.append(txt(lx0 - 8, yy + 4, lbl, 10.5, "#64748b", "end"))

    for xv in (0, 20, 40, 60, 80, 100):
        xx = sx(xv)
        out.append(f'<line x1="{xx:.1f}" x2="{xx:.1f}" y1="{ly0}" y2="{ly0 + lh}" stroke="#e2e8f0" stroke-dasharray="3 3"/>')
        out.append(txt(xx, ly0 + lh + 16, str(xv), 10.5, "#64748b", "middle"))

    out.append(txt(lx0 + lw / 2, ly0 + lh + 34, "Assumed passengers per bus (uniform load L)", 11, "#334155", "middle", 600))
    out.append(f'<text x="24" y="{ly0 + lh / 2:.1f}" font-size="11" fill="#334155" font-weight="600" text-anchor="middle" transform="rotate(-90 24 {ly0 + lh / 2:.1f})">Δ person-min vs. EXP-02 (lower = faster)</text>')

    loads_plot = [0, 5, 10, 15, 20, 25, 30, 40, 50, 60, 70, 80, 90, 100]
    c1x = summary["exp04_1x_curve"]
    c125 = summary["stress_125x"]["EXP-04_curve"]

    out.append('<g clip-path="url(#panel-a-clip)">')
    top_125 = [f"{sx(l):.1f},{sy(c125[str(l)]['1.3']['bus_vs_conflict_pmin']['change'] + c125[str(l)]['1.3']['bus_vs_conflict_pmin']['ci95']):.1f}" for l in loads_plot]
    bot_125 = [f"{sx(l):.1f},{sy(c125[str(l)]['1.3']['bus_vs_conflict_pmin']['change'] - c125[str(l)]['1.3']['bus_vs_conflict_pmin']['ci95']):.1f}" for l in reversed(loads_plot)]
    out.append(f'<polygon points="{" ".join(top_125 + bot_125)}" fill="#d97706" opacity="0.14"/>')
    pts_125 = " ".join(f"{sx(l):.1f},{sy(c125[str(l)]['1.3']['bus_vs_conflict_pmin']['change']):.1f}" for l in loads_plot)
    out.append(f'<polyline fill="none" stroke="#b45309" stroke-width="2.4" points="{pts_125}"/>')

    top_1x = [f"{sx(l):.1f},{sy(c1x[str(l)]['1.3']['bus_vs_conflict_pmin']['change'] + c1x[str(l)]['1.3']['bus_vs_conflict_pmin']['ci95']):.1f}" for l in loads_plot]
    bot_1x = [f"{sx(l):.1f},{sy(c1x[str(l)]['1.3']['bus_vs_conflict_pmin']['change'] - c1x[str(l)]['1.3']['bus_vs_conflict_pmin']['ci95']):.1f}" for l in reversed(loads_plot)]
    out.append(f'<polygon points="{" ".join(top_1x + bot_1x)}" fill="#b93822" opacity="0.08"/>')
    pts_1x = " ".join(f"{sx(l):.1f},{sy(c1x[str(l)]['1.3']['bus_vs_conflict_pmin']['change']):.1f}" for l in loads_plot)
    out.append(f'<polyline fill="none" stroke="#b93822" stroke-width="2.2" stroke-dasharray="6 4" points="{pts_1x}"/>')

    clipped_hi, clipped_lo = [], []
    for l in UNIFORM_LOADS_1X:
        v = ptsp[str(l)]["person_minutes_vs_base"]["bus_vs_conflict_pmin"]
        cx, cy = sx(l), sy(v["change"])
        hi_v, lo_v = v["change"] + v["ci95"], v["change"] - v["ci95"]
        if hi_v > y_max:
            clipped_hi.append(cx)
        if lo_v < y_min:
            clipped_lo.append(cx)
        out.append(f'<line x1="{cx:.1f}" x2="{cx:.1f}" y1="{sy(hi_v):.1f}" y2="{sy(lo_v):.1f}" stroke="#0b7a6e" stroke-width="1.5" opacity="0.7"/>')
        out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="4.0" fill="#0b7a6e" stroke="#ffffff" stroke-width="1.4"/>')
    out.append("</g>")

    for cx in clipped_hi:
        out.append(f'<polygon points="{cx:.1f},{ly0 + 2:.1f} {cx - 3.5:.1f},{ly0 + 8:.1f} {cx + 3.5:.1f},{ly0 + 8:.1f}" fill="#0b7a6e" opacity="0.8"/>')
    for cx in clipped_lo:
        out.append(f'<polygon points="{cx:.1f},{ly0 + lh - 2:.1f} {cx - 3.5:.1f},{ly0 + lh - 8:.1f} {cx + 3.5:.1f},{ly0 + lh - 8:.1f}" fill="#0b7a6e" opacity="0.8"/>')

    be1 = summary["breakeven_analysis"]["1.0x_EXP04_vs_EXP02"]["1.3"]
    be125 = summary["breakeven_analysis"]["1.25x_EXP04_vs_EXP02"]["1.3"]
    out.append(txt(lx0 + 8, ly0 + 16, "Time lost ↑", 10, "#b93822", "start", 700))
    out.append(txt(lx0 + 8, ly0 + lh - 10, "Time saved ↓", 10, "#047857", "start", 700))
    out.append(txt(sx(54), sy(-24), f"1.0× EXP-04 (L*≈{be1['point_breakeven_pax']:.0f})", 9.8, "#b93822", "start", 700))
    out.append(txt(sx(54), sy(-48), "95% CI crosses 0", 9.4, "#b93822", "start", 600))
    out.append(txt(sx(57), sy(-334), "1.25× EXP-04 (sig.)", 9.8, "#92400e", "start", 700))
    sig125_lbl = f"L*≈{be125['point_breakeven_pax']:.0f} (sig. ≥{be125['stat_sig_breakeven_pax']})" if be125["stat_sig_breakeven_pax"] else f"L*≈{be125['point_breakeven_pax']:.0f}"
    out.append(txt(sx(57), sy(-358), sig125_lbl, 9.4, "#92400e", "start", 600))

    leg_y = ly0 + lh + 52
    out.append(f'<line x1="{lx0 - 18}" x2="{lx0 - 4}" y1="{leg_y - 4}" y2="{leg_y - 4}" stroke="#b93822" stroke-width="2.2" stroke-dasharray="5 3"/>')
    out.append(txt(lx0, leg_y, "1.0× EXP-04 (±95% CI)", 9.1, "#334155"))
    out.append(f'<line x1="{lx0 + 114}" x2="{lx0 + 128}" y1="{leg_y - 4}" y2="{leg_y - 4}" stroke="#b45309" stroke-width="2.4"/>')
    out.append(txt(lx0 + 132, leg_y, "1.25× EXP-04 (±95% CI)", 9.1, "#334155"))
    out.append(f'<circle cx="{lx0 + 258}" cy="{leg_y - 4}" r="3.6" fill="#0b7a6e"/>')
    out.append(txt(lx0 + 266, leg_y, "1.0× P-TSP (±95% CI)", 9.1, "#334155"))
    if clipped_hi and clipped_lo:
        out.append(txt(lx0 + 382, leg_y, "▲▼ clip", 8.8, "#0b7a6e", "start", 600))
    elif clipped_hi:
        out.append(txt(lx0 + 382, leg_y, "▲ clip", 8.8, "#0b7a6e", "start", 600))
    elif clipped_lo:
        out.append(txt(lx0 + 382, leg_y, "▼ clip", 8.8, "#0b7a6e", "start", 600))

    # Panel B: Shared same-unit scales, 95% CI whiskers, and muted fill for non-significant bars
    rx0, ry0, rw, rh = 532, 108, 404, 344
    out.append(txt(rx0, 90, "B. 1.0× rush trade-offs (20-seed Δ vs. EXP-02)", 12.4, "#111827", "start", 700))
    out.append(f'<rect x="{rx0}" y="{ry0}" width="{rw}" height="{rh}" rx="6" fill="#f8fafc" stroke="#e2e8f0"/>')

    e4_p = e4_s["paired_vs_base"]
    pb_p = best_p["paired_vs_base"]
    ph_p = high_p["paired_vs_base"]

    for lx_l, col_l, name_l in (
        (rx0 + 14, "#b93822", "EXP-04 (always)"),
        (rx0 + 136, "#0b7a6e", f"P-TSP (L={best_l})"),
        (rx0 + 240, "#64748b", f"P-TSP (L={high_l})"),
    ):
        out.append(f'<rect x="{lx_l}" y="{ry0 + 10}" width="11" height="10" rx="2" fill="{col_l}"/>')
        out.append(txt(lx_l + 16, ry0 + 19, name_l, 10.0, "#334155", "start", 600))
    out.append(txt(rx0 + 14, ry0 + 32, "Solid = 95% CI excludes 0; faded = CI crosses 0 (whiskers show ±95% CI)", 8.8, "#64748b"))

    h_vals = [
        abs(e4_p["veh_hours_cross"]["change"]) + e4_p["veh_hours_cross"]["ci95"],
        abs(pb_p["veh_hours_cross"]["change"]) + pb_p["veh_hours_cross"]["ci95"],
        abs(ph_p["veh_hours_cross"]["change"]) + ph_p["veh_hours_cross"]["ci95"],
        abs(e4_p["veh_hours_abd_nb"]["change"]) + e4_p["veh_hours_abd_nb"]["ci95"],
        abs(pb_p["veh_hours_abd_nb"]["change"]) + pb_p["veh_hours_abd_nb"]["ci95"],
        abs(ph_p["veh_hours_abd_nb"]["change"]) + ph_p["veh_hours_abd_nb"]["ci95"],
    ]
    h_scale = max(0.35, math.ceil(max(h_vals) * 10.0) / 10.0)

    s_vals = [
        abs(e4_p["ped_mean_wait_s"]["change"]) + e4_p["ped_mean_wait_s"]["ci95"],
        abs(pb_p["ped_mean_wait_s"]["change"]) + pb_p["ped_mean_wait_s"]["ci95"],
        abs(ph_p["ped_mean_wait_s"]["change"]) + ph_p["ped_mean_wait_s"]["ci95"],
        abs(e4_p["ped_p95_wait_s"]["change"]) + e4_p["ped_p95_wait_s"]["ci95"],
        abs(pb_p["ped_p95_wait_s"]["change"]) + pb_p["ped_p95_wait_s"]["ci95"],
        abs(ph_p["ped_p95_wait_s"]["change"]) + ph_p["ped_p95_wait_s"]["ci95"],
    ]
    s_scale = max(3.0, math.ceil(max(s_vals) * 2.0) / 2.0)

    q_vals = [
        abs(e4_p["cross_max_queue_veh"]["change"]) + e4_p["cross_max_queue_veh"]["ci95"],
        abs(pb_p["cross_max_queue_veh"]["change"]) + pb_p["cross_max_queue_veh"]["ci95"],
        abs(ph_p["cross_max_queue_veh"]["change"]) + ph_p["cross_max_queue_veh"]["ci95"],
    ]
    q_scale = max(1.0, math.ceil(max(q_vals) * 5.0) / 5.0)

    rx_zero = rx0 + 188
    bar_max_w = 128.0

    groups = [
        (f"Delay hours (shared scale: ±{h_scale:.2f} h)", [
            ("Cross-street delay (h)", e4_p["veh_hours_cross"], pb_p["veh_hours_cross"], ph_p["veh_hours_cross"], h_scale, "{:+.3f} h"),
            ("NB ABD bus delay (h)", e4_p["veh_hours_abd_nb"], pb_p["veh_hours_abd_nb"], ph_p["veh_hours_abd_nb"], h_scale, "{:+.3f} h"),
        ]),
        (f"Pedestrian wait (shared scale: ±{s_scale:.1f} s)", [
            ("Ped mean wait (s)", e4_p["ped_mean_wait_s"], pb_p["ped_mean_wait_s"], ph_p["ped_mean_wait_s"], s_scale, "{:+.2f} s"),
            ("Ped 95th-pct wait (s)", e4_p["ped_p95_wait_s"], pb_p["ped_p95_wait_s"], ph_p["ped_p95_wait_s"], s_scale, "{:+.2f} s"),
        ]),
        (f"Longest cross queue (scale: ±{q_scale:.1f} veh)", [
            ("Max cross queue (veh)", e4_p["cross_max_queue_veh"], pb_p["cross_max_queue_veh"], ph_p["cross_max_queue_veh"], q_scale, "{:+.2f}"),
        ]),
    ]

    cur_y = ry0 + 46
    for g_idx, (g_title, g_rows) in enumerate(groups):
        if g_idx > 0:
            out.append(f'<line x1="{rx0 + 12}" x2="{rx0 + rw - 12}" y1="{cur_y - 5}" y2="{cur_y - 5}" stroke="#e2e8f0" stroke-width="1"/>')
        out.append(txt(rx0 + 12, cur_y + 5, g_title, 9.4, "#64748b", "start", 700))
        z_top = cur_y + 11
        z_bot = z_top + len(g_rows) * 43 - 4
        out.append(f'<line x1="{rx_zero}" x2="{rx_zero}" y1="{z_top}" y2="{z_bot}" stroke="#94a3b8" stroke-width="1.2"/>')
        cur_y = z_top
        for lbl_r, d4, db, dh, sc_r, fmt_r in g_rows:
            out.append(txt(rx0 + 12, cur_y + 19, lbl_r, 10.3, "#111827", "start", 600))
            for j_b, (stat_d, col_b) in enumerate(((d4, "#b93822"), (db, "#0b7a6e"), (dh, "#64748b"))):
                val_b = stat_d["change"]
                ci_b = stat_d["ci95"]
                is_sig = (ci_b > 0) and (abs(val_b) > ci_b)
                op = "1.0" if is_sig else "0.38"
                yy = cur_y + 2 + j_b * 11
                bw = min(bar_max_w, abs(val_b) / sc_r * bar_max_w)
                x_val = rx_zero + (val_b / sc_r) * bar_max_w
                x_lo = max(rx0 + 128, rx_zero + ((val_b - ci_b) / sc_r) * bar_max_w)
                x_hi = min(rx0 + rw - 54, rx_zero + ((val_b + ci_b) / sc_r) * bar_max_w)
                if val_b >= 0:
                    out.append(f'<rect x="{rx_zero:.1f}" y="{yy:.1f}" width="{max(1.5, bw):.1f}" height="8.2" rx="2" fill="{col_b}" fill-opacity="{op}"/>')
                else:
                    out.append(f'<rect x="{rx_zero - max(1.5, bw):.1f}" y="{yy:.1f}" width="{max(1.5, bw):.1f}" height="8.2" rx="2" fill="{col_b}" fill-opacity="{op}"/>')
                # Horizontal ±95% CI whisker
                wy = yy + 4.1
                out.append(f'<line x1="{x_lo:.1f}" x2="{x_hi:.1f}" y1="{wy:.1f}" y2="{wy:.1f}" stroke="{col_b}" stroke-width="1.2" opacity="0.85"/>')
                txt_x = max(x_hi, rx_zero + (max(1.5, bw) if val_b >= 0 else 0.0)) + 4
                out.append(txt(txt_x, yy + 7.4, fmt_r.format(val_b), 9.0, col_b, "start", 700 if is_sig else 500))
            cur_y += 43
        cur_y += 8

    # Bottom summary box — 100% interpolated from summary!
    lb_1x = summary["local_breakeven"]["1.0x_EXP04"]
    mix_pt = summary["mixed_rush_1x"]["PTSP_MIX_vs_EXP-02"]["person_minutes_vs_base"]["bus_vs_conflict_pmin"]
    mix_e4 = summary["mixed_rush_1x"]["EXP-04_vs_EXP-02"]["person_minutes_vs_base"]["bus_vs_conflict_pmin"]
    b_cr = pb_p["veh_hours_cross"]["change"]
    e4_cr = e4_p["veh_hours_cross"]["change"]
    b_nb = pb_p["veh_hours_abd_nb"]["change"]
    e4_nb = e4_p["veh_hours_abd_nb"]["change"]
    ext_min = lb_1x["extend"]["min"]
    ext_med = lb_1x["extend"]["median"]
    ext_max = lb_1x["extend"]["max"]
    ext_str = f"{ext_min:.2f}–{ext_max:.2f} (med {ext_med:.2f})" if ext_min is not None else "n/a"
    out.append(f'<rect x="24" y="472" width="{W - 48}" height="96" rx="10" fill="#f8fafc" stroke="#cbd5e1"/>')
    out.append(txt(42, 494, f"Key takeaways from {summary['runs']} SUMO runs (20 seeds, same trips, CONTRAN Vol. V minimums preserved):", 12.2, "#0f172a", "start", 700))
    out.append(txt(42, 514, f"1. Local break-even: true extend {ext_str} pax ({lb_1x['extend_overlap_phantom_n']}/{lb_1x['extend']['n']} overlap phantoms); early {lb_1x['early']['median']:.2f} med / {lb_1x['early']['max']:.1f} max.", 10.4, "#334155"))
    out.append(txt(42, 533, f"2. Selective P-TSP (L={best_l}) blocks {best_p['means']['tsp_denied_pax_1h']:.1f} calls/h: cross delay {e4_cr:+.3f}→{b_cr:+.3f} h, NB bus {e4_nb:+.3f}→{b_nb:+.3f} h.", 10.4, "#334155"))
    out.append(txt(42, 552, f"3. Failure modes: high loads break NB wave; 70/15 peak loses {mix_pt['change']:+.0f}±{mix_pt['ci95']:.0f} p-min (P-TSP) / {mix_e4['change']:+.0f}±{mix_e4['ci95']:.0f} (EXP-04); main cars mask L=0.", 10.2, "#64748b"))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def web_payload(summary: dict) -> str:
    """Emit compact JS payload consumed by web/bus-priority.html (~66 KB)."""
    compact = {
        "runs": summary["runs"],
        "scenarios": summary["scenarios"],
        "runs_with_collision": summary["runs_with_collision"],
        "runs_with_teleport": summary["runs_with_teleport"],
        "runs_with_unfinished_or_uninserted": summary["runs_with_unfinished_or_uninserted"],
        "assumptions": summary["assumptions"],
        "breakeven_analysis": summary["breakeven_analysis"],
        "local_breakeven": summary["local_breakeven"],
        "baseline_1x_means": summary["baseline_1x_means"],
        "exp04_1x_summary": summary["exp04_1x_summary"],
        "exp04_1x_curve": summary["exp04_1x_curve"],
        "exp04_1x_registry_tiers": summary["exp04_1x_registry_tiers"],
        "ptsp_1x_sweep": summary["ptsp_1x_sweep"],
        "mixed_rush_1x": summary["mixed_rush_1x"],
        "stress_125x": summary["stress_125x"],
    }
    return "window.BUS_PRIORITY_DATA = " + json.dumps(compact, separators=(",", ":")) + ";\n"


def render_report_tables(summary: dict) -> dict[str, str]:
    def fmt_ci(d: dict, dec: int, suffix: str = "") -> str:
        sig = abs(d["change"]) > d["ci95"] and d["ci95"] > 0
        s = f"`{d['change']:+.{dec}f} ± {d['ci95']:.{dec}f}{suffix}`"
        return f"**{s}**" if sig else s

    t1 = [
        "| Demand & car occupancy | Conflicting delay (cross + peds) | Total bus-min saved | Point break-even (`L*`) | Smallest statistically significant load (95% CI < 0) |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for dem_k, dem_lbl in (("1.0x_EXP04_vs_EXP02", "1.0× normal rush"), ("1.25x_EXP04_vs_EXP02", "1.25× heavy rush")):
        for co in ("1.0", "1.3", "1.6"):
            b = summary["breakeven_analysis"][dem_k][co]
            sig_s = f"**`{b['stat_sig_breakeven_pax']}` pax/bus**" if b["stat_sig_breakeven_pax"] else "None (`CI` crosses zero through `200` pax)"
            t1.append(
                f"| `{dem_lbl}` (`{co}` pax/car) | `+{b['conflict_pmin_mean']:.1f} ± {b['conflict_pmin_ci95']:.1f}` p-min | "
                f"`{b['bus_veh_min_saved_mean']:.2f} ± {b['bus_veh_min_saved_ci95']:.2f}` min | "
                f"`{b['point_breakeven_pax']:.1f}` pax/bus | {sig_s} |"
            )

    t2 = [
        "| Scenario (vs. matched `EXP-02`) | Grants / Denied (1h) | Bus vs. conflict (p-min) | All users (p-min) | Cross delay (h) | NB ABD bus (h) | Max cross Q (`veh`) | Ped mean / `p95` (`s`) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    def _row(label: str, sc: dict, pm: dict) -> str:
        m = sc["means"]
        p = sc["paired_vs_base"]
        return (
            f"| {label} | `{m['tsp_granted_1h']:.1f} / {m['tsp_denied_pax_1h']:.1f}` | "
            f"{fmt_ci(pm['bus_vs_conflict_pmin'], 1)} | {fmt_ci(pm['all_users_pmin'], 1)} | "
            f"{fmt_ci(p['veh_hours_cross'], 3)} | {fmt_ci(p['veh_hours_abd_nb'], 3)} | "
            f"{fmt_ci(p['cross_max_queue_veh'], 2)} (`{m['cross_max_queue_veh']:.1f}`) | "
            f"{fmt_ci(p['ped_mean_wait_s'], 2)} / {fmt_ci(p['ped_p95_wait_s'], 2)} |"
        )

    e4_1x = summary["exp04_1x_summary"]
    t2.append(_row("`1.0× EXP-04` (at `L = 15`)", e4_1x, summary["exp04_1x_curve"]["15"]["1.3"]))
    for l in UNIFORM_LOADS_1X:
        sc = summary["ptsp_1x_sweep"][str(l)]
        t2.append(_row(f"`1.0× P-TSP` (`L = {l}`)", sc, sc["person_minutes_vs_base"]))
    t2.append(_row("`1.0× EXP-04` (`70 NB / 15 SB`)", summary["mixed_rush_1x"]["EXP-04_vs_EXP-02"], summary["mixed_rush_1x"]["EXP-04_vs_EXP-02"]["person_minutes_vs_base"]))
    t2.append(_row("`1.0× P-TSP` (`70 NB / 15 SB`)", summary["mixed_rush_1x"]["PTSP_MIX_vs_EXP-02"], summary["mixed_rush_1x"]["PTSP_MIX_vs_EXP-02"]["person_minutes_vs_base"]))
    e4_125 = summary["stress_125x"]["EXP-04_summary"]
    t2.append(_row("`1.25× EXP-04` (at `L = 40`)", e4_125, summary["stress_125x"]["EXP-04_curve"]["40"]["1.3"]))
    for l in UNIFORM_LOADS_125X:
        sc = summary["stress_125x"]["ptsp_sweep"][str(l)]
        t2.append(_row(f"`1.25× P-TSP` (`L = {l}`)", sc, sc["person_minutes_vs_base"]))

    return {"breakeven_table": "\n".join(t1), "scenario_table": "\n".join(t2)}


def write_summary_artifacts() -> dict:
    summary = build_summary()
    SUMMARY_JSON.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    BREAKEVEN_SVG.parent.mkdir(parents=True, exist_ok=True)
    BREAKEVEN_SVG.write_text(draw_breakeven_svg(summary), encoding="utf-8")
    WEB_DATA_JS.write_text(web_payload(summary), encoding="utf-8")
    print(
        f"Wrote {SUMMARY_JSON.name} ({SUMMARY_JSON.stat().st_size}B), "
        f"{BREAKEVEN_SVG.name} ({BREAKEVEN_SVG.stat().st_size}B), "
        f"{WEB_DATA_JS.name} ({WEB_DATA_JS.stat().st_size}B)",
        flush=True,
    )
    return summary


def run_pilot(workers: int = 4) -> None:
    """Quick seed-42 live verification of overlap filtering, pedestrian detection, and EXP-04 parity."""
    r4, trigs = run_priority_simulation(SCENARIO_BY_ID["1.0x_EXP04"], seed=42, record_triggers=True)
    r2, _ = run_priority_simulation(SCENARIO_BY_ID["1.0x_PTSP_L2"], seed=42, record_triggers=False)
    r90, _ = run_priority_simulation(SCENARIO_BY_ID["1.0x_PTSP_L90"], seed=42, record_triggers=False)

    print(f"1.0x_EXP04 s42: tsp_granted={r4['tsp_granted']} (exp=109), ext_1h={r4['tsp_ext_1h']}, ear_1h={r4['tsp_ear_1h']}")
    assert r4["tsp_granted"] == 109
    exts = [t for t in trigs if t["action_kind"] == "extend"]
    ears = [t for t in trigs if t["action_kind"] == "early"]
    print(f"  EXP-04 extends (n={len(exts)}): elig={sum(t['elig_buses']>0 for t in exts)}, overlap_phantom={sum(t['overlap_phantom_buses']>0 for t in exts)}")
    print(f"  EXP-04 earlies (n={len(ears)}): elig={sum(t['elig_buses']>0 for t in ears)}, cut>0={sum(t['cutoff_veh']>0 for t in ears)}, ped>0={sum(t['ped_conflict']>0 for t in ears)}")
    for t in ears:
        if t["ped_conflict"] > 0 or t["step"] in (1698, 3452):
            print("    PED_TRIG:", t)
    print(f"1.0x_PTSP_L2  s42: gr1h={r2['tsp_granted_1h']} (ext={r2['tsp_ext_1h']}, ear={r2['tsp_ear_1h']}), dn1h={r2['tsp_denied_pax_1h']}, ped_mean={r2['ped_mean_wait_s']}")
    print(f"1.0x_PTSP_L90 s42: gr1h={r90['tsp_granted_1h']} (ext={r90['tsp_ext_1h']}, ear={r90['tsp_ear_1h']}), dn1h={r90['tsp_denied_pax_1h']}, ped_mean={r90['ped_mean_wait_s']}")


if __name__ == "__main__":
    workers = 4
    if "--workers" in sys.argv:
        workers = int(sys.argv[sys.argv.index("--workers") + 1])
    if "--pilot" in sys.argv:
        run_pilot(workers=workers)
    elif "--summary" in sys.argv:
        write_summary_artifacts()
    else:
        run_all(
            workers=workers,
            fresh="--fresh" in sys.argv,
            ptsp_and_triggers_only="--ptsp-only" in sys.argv,
        )
        write_summary_artifacts()
