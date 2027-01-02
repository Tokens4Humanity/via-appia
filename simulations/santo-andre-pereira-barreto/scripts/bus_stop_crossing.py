#!/usr/bin/env python3
"""
Could a shorter walk to the bus stop make more people miss the bus?

Evaluates legal pedestrian access to Parada Metropolitana Paraíso on the Corredor ABD busway
(Av. Pereira Barreto × Rua Airó / Parque Central / Hospital Estadual Mário Covas, Santo André)
using the published v0.6 SUMO road network and observed ARTESP weekday 07:00-08:00 departures.

Compares current simulated signal timings (EXP-00 all-start-together and EXP-02 northbound green
wave) with shifting the East-side mid-block pedestrian signal S04 earlier by 30 s, 45 s, and 75 s,
preserving S04's exact 46.6 s walk, 6.0 s flashing-red clearance, 3.0 s yellow, and 3.0 s all-red.

This script never writes results/runs.csv. Baseline (shift=0 s) runs are checked against it in tests.

Usage:
  uv run python scripts/bus_stop_crossing.py              # simulate (160 runs), then summarize
  uv run python scripts/bus_stop_crossing.py --summary    # recompute JSON, SVG and web data
  uv run python scripts/bus_stop_crossing.py --workers 4  # parallel SUMO workers (default 4)
"""
from __future__ import annotations

import bisect
import csv
import json
import math
import os
import statistics
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import traci

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.build_network import OSM_FILE, haversine_m  # noqa: E402
from src.demand import (  # noqa: E402
    ABD_OCCUPANCY_SENSITIVITY,
    ABD_TRUNK_ROUTES,
    MEASURE_END_S,
    MEASURE_START_S,
    MIXED_BUS_OCCUPANCY,
    generate_routes_file,
)
from src.run_experiments import (  # noqa: E402
    DEFAULT_SEEDS,
    GTFS_FILE,
    NET_FILE,
    QUEUE_POLL_INTERVAL_S,
    RAW_RUNS_DIR,
    RESULTS_DIR,
    SIM_END_S,
    TOPO_FILE,
    _ci95,
    parse_tripinfo_and_stats,
    percentile,
)
from src.signals import CYCLE_S, build_clean_cycle_phases, build_tls_additional_file  # noqa: E402

EXP_IDS = ("EXP-00", "EXP-02")
SHIFTS_S = (0, -30, -45, -75)
WALK_SPEEDS_MS = (0.75, 0.90, 1.10, 1.20)
# 15 curb-arrival lead times before scheduled departure spanning one exact 150 s cycle (60..200 s).
# Every walker down to 0.75 m/s can complete the 41.3 m East route (55.1 s) when the signal is green.
LEAD_TIMES_S = tuple(range(60, 201, 10))
LATENESS_VALUES_S = (-30, 0, 30, 60, 120)

# Stop & crossing identifiers in data/raw/pereira_barreto.osm and net/pereira_barreto.net.xml
PARAISO_NB_LANE = "722001118#3_1"
PARAISO_SB_LANE = "-722001118#3_0"
PARAISO_NB_GTFS_STOP_ID = "336"
PARAISO_SB_GTFS_STOP_ID = "139"
S03_TLS_ID = "cluster_1306212499_1668154939_6848371884"
S04_TLS_ID = "5949223561"
BUSWAY_EXTRA_TLS_ID = "6848385285"
BUSWAY_OFFSET_SWEEP_S = tuple(range(0, 90, 10))

RUNS_CSV = RESULTS_DIR / "bus_stop_crossing_runs.csv"
STOPS_CSV = RESULTS_DIR / "bus_stop_crossing_stops.csv"
SUMMARY_JSON = RESULTS_DIR / "bus_stop_crossing_summary.json"
TIMING_SVG = ROOT / "docs" / "figures" / "paraiso-timing.svg"
WEB_DATA_JS = ROOT / "web" / "bus-stop-data.js"

ROAD_METRICS = (
    "total_trips", "completed_main_cars", "completed_cross_cars", "completed_trolleys",
    "completed_mixed_buses", "completed_peds", "veh_hours_total", "veh_hours_car_nb",
    "veh_hours_car_sb", "veh_hours_cross", "veh_hours_abd_nb", "veh_hours_abd_sb",
    "veh_hours_mixed_bus", "person_hours_lost", "person_hours_low_occ", "person_hours_high_occ",
    "car_nb_mean_delay_s", "car_sb_mean_delay_s", "cross_max_queue_veh",
    "ped_mean_wait_s", "ped_p95_wait_s",
)
SAFETY = ("unfinished_measured", "uninserted_vehicles", "teleports", "collisions")


def base_offsets(topo: dict, exp_id: str) -> dict[str, float]:
    """Exact active-signal offset map for EXP-00 (all 0 s) or EXP-02 (40 km/h NB green wave)."""
    active = [t for t in topo["corridor_tls"] if t.get("is_active_signal", True)]
    if exp_id == "EXP-00":
        return {t["tls_id"]: 0.0 for t in active}
    if exp_id == "EXP-02":
        max_d = max(t["cum_dist_m"] for t in active)
        v_ms = 40.0 / 3.6
        return {t["tls_id"]: round(((max_d - t["cum_dist_m"]) / v_ms) % CYCLE_S, 1) for t in active}
    raise ValueError(f"Unsupported base plan: {exp_id}")


def _find_tls(topo: dict, tls_id: str) -> dict:
    for t in topo["corridor_tls"]:
        if t["tls_id"] == tls_id:
            return t
    raise ValueError(f"Expected signal {tls_id} missing from corridor_topology.json")


def shifted_offsets(topo: dict, exp_id: str, s04_shift_s: int) -> dict[str, float]:
    """Shift only S04 (mid-block pedestrian signal at Parada Paraíso) earlier by s04_shift_s (<= 0)."""
    offs = base_offsets(topo, exp_id)
    s04_id = _find_tls(topo, S04_TLS_ID)["tls_id"]
    offs[s04_id] = round((offs[s04_id] + float(s04_shift_s)) % CYCLE_S, 1)
    return offs


def signal_walk_window(tls: dict, ped_link: int) -> dict:
    """Return walk start, walk duration, flashing-red clearance and cycle length for one crossing link."""
    phases = build_clean_cycle_phases(tls, target_cycle_s=CYCLE_S)
    cur = 0.0
    walk_start = None
    walk_s = 0.0
    clearance_s = 0.0
    for i, p in enumerate(phases):
        if p["state"][ped_link] in ("G", "g"):
            if walk_start is None:
                walk_start = cur
            walk_s += p["duration"]
            if i + 1 < len(phases) and phases[i + 1]["kind"] == "ped_clear":
                clearance_s = phases[i + 1]["duration"]
        cur += p["duration"]
    if walk_start is None:
        raise ValueError(f"Pedestrian link {ped_link} never receives green at {tls['tls_id']}")
    return {
        "cycle_s": round(cur, 1),
        "walk_start_s": round(walk_start, 1),
        "walk_s": round(walk_s, 1),
        "clearance_s": round(clearance_s, 1),
        "crossing_len_m": float(tls["crossing_lengths_m"][str(ped_link)]),
    }


def busway_extra_signal_window() -> dict:
    """Read the untouched SUMO default signal 6848385285 on the Corredor ABD crossing at Paraíso."""
    net = ET.parse(NET_FILE).getroot()
    tl = net.find(f"tlLogic[@id='{BUSWAY_EXTRA_TLS_ID}']")
    if tl is None:
        raise ValueError(f"Missing tlLogic {BUSWAY_EXTRA_TLS_ID} in {NET_FILE}")
    ped_link = 4
    phases = tl.findall("phase")
    cur = 0.0
    walk_start = None
    walk_s = 0.0
    clearance_s = 0.0
    for i, ph in enumerate(phases):
        dur = float(ph.attrib["duration"])
        if ph.attrib["state"][ped_link] in ("G", "g"):
            if walk_start is None:
                walk_start = cur
            walk_s += dur
            nxt = phases[(i + 1) % len(phases)]
            if set(nxt.attrib["state"]) == {"r"}:
                clearance_s = float(nxt.attrib["duration"])
        cur += dur
    cross_edge = net.find("edge[@id=':6848385285_c0']")
    clen = float(cross_edge.find("lane").attrib["length"]) if cross_edge is not None else 6.4
    return {
        "tls_id": BUSWAY_EXTRA_TLS_ID,
        "cycle_s": round(cur, 1),
        "offset_s": float(tl.attrib.get("offset", "0")),
        "walk_start_s": round(walk_start or 0.0, 1),
        "walk_s": round(walk_s, 1),
        "clearance_s": round(clearance_s, 1),
        "clearance_kind": "all_red",
        "crossing_len_m": round(clen, 1),
    }


def measure_paraiso_geometry(topo: dict, gtfs: dict) -> dict:
    """
    Compute non-overlapping legal curb-to-platform segment distances at Parada Metropolitana Paraíso
    directly from data/raw/pereira_barreto.osm, net/pereira_barreto.net.xml and ARTESP GTFS stops.
    """
    osm = ET.parse(OSM_FILE).getroot()
    nodes = {n.get("id"): (float(n.get("lon")), float(n.get("lat"))) for n in osm.iter("node")}

    def dist(a: tuple[float, float], b: tuple[float, float]) -> float:
        return haversine_m(a[0], a[1], b[0], b[1])

    gtfs_nb = next((s["lon"], s["lat"]) for s in gtfs["stops"] if s["stop_id"] == PARAISO_NB_GTFS_STOP_ID)
    gtfs_sb = next((s["lon"], s["lat"]) for s in gtfs["stops"] if s["stop_id"] == PARAISO_SB_GTFS_STOP_ID)

    s03_win = signal_walk_window(_find_tls(topo, S03_TLS_ID), 9)
    s04_win = signal_walk_window(_find_tls(topo, S04_TLS_ID), 2)
    abd_win = busway_extra_signal_window()

    half_s03 = s03_win["crossing_len_m"] / 2.0
    half_s04 = s04_win["crossing_len_m"] / 2.0
    half_abd = abd_win["crossing_len_m"] / 2.0

    # OSM Way 730894565 connects West curb (S03 node 6848371884) -> West refuge (6917265616, 6917265615)
    # -> Corredor ABD crossing (6848385285) -> East refuge (6917265614, 6917265613) -> East curb (S04 5949223561)
    e_to_nb_med = (
        max(0.0, dist(nodes["5949223561"], nodes["6917265613"]) - half_s04)
        + dist(nodes["6917265613"], nodes["6917265614"])
        + dist(nodes["6917265614"], gtfs_nb)
    )
    w_island = (
        max(0.0, dist(nodes["6848371884"], nodes["6917265616"]) - half_s03)
        + dist(nodes["6917265616"], nodes["6917265615"])
        + max(0.0, dist(nodes["6917265615"], nodes["6848385285"]) - half_abd)
    )
    w_to_nb_after_abd = max(0.0, dist(nodes["6848385285"], nodes["6917265614"]) - half_abd) + dist(
        nodes["6917265614"], gtfs_nb
    )
    # Southbound West-curb rider turns directly south from West refuge 6917265616 toward GTFS 139
    w_to_sb_med = (
        max(0.0, dist(nodes["6848371884"], nodes["6917265616"]) - half_s03)
        + dist(nodes["6917265616"], gtfs_sb)
    )
    e_island = (
        max(0.0, dist(nodes["5949223561"], nodes["6917265613"]) - half_s04)
        + dist(nodes["6917265613"], nodes["6917265614"])
        + max(0.0, dist(nodes["6917265614"], nodes["6848385285"]) - half_abd)
    )
    e_to_sb_after_abd = max(0.0, dist(nodes["6848385285"], nodes["6917265615"]) - half_abd) + dist(
        nodes["6917265615"], gtfs_sb
    )
    # East sidewalk directly opposite NB platform (OSM node 12854976024 on Way 1186153918)
    east_opp_crow = dist(nodes["12854976024"], gtfs_nb)
    # Include the 3.6 m sidewalk approach along OSM Way 1388721241 from node 2918272400 to S04 curb
    east_opp_sidewalk = (
        dist(nodes["12854976024"], nodes["2918272400"])
        + max(0.0, dist(nodes["2918272400"], nodes["5949223561"]) - half_s04)
    )

    return {
        "stop_name": "Parada Metropolitana Paraíso",
        "landmark": "Parque Central / Hospital Estadual Mário Covas & Rua Airó",
        "signals": {"S03": s03_win, "S04": s04_win, "ABD_6848385285": abd_win},
        "routes": {
            "nb_east_curb": {
                "direction": "NB", "side": "East (Parque Central / S04 curb)",
                "total_m": round(s04_win["crossing_len_m"] + e_to_nb_med, 1),
                "segments": [
                    {"kind": "cross", "signal": "S04", "length_m": round(s04_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(e_to_nb_med, 1)},
                ],
            },
            "nb_east_opposite": {
                "direction": "NB", "side": "East sidewalk opposite NB stop (via S04)",
                "crow_flies_m": round(east_opp_crow, 1),
                "total_m": round(east_opp_sidewalk + s04_win["crossing_len_m"] + e_to_nb_med, 1),
                "segments": [
                    {"kind": "walk", "length_m": round(east_opp_sidewalk, 1)},
                    {"kind": "cross", "signal": "S04", "length_m": round(s04_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(e_to_nb_med, 1)},
                ],
            },
            "nb_west_curb": {
                "direction": "NB", "side": "West (Rua Airó / S03 curb + ABD light)",
                "total_m": round(s03_win["crossing_len_m"] + w_island + abd_win["crossing_len_m"] + w_to_nb_after_abd, 1),
                "segments": [
                    {"kind": "cross", "signal": "S03", "length_m": round(s03_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(w_island, 1)},
                    {"kind": "cross", "signal": "ABD_6848385285", "length_m": round(abd_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(w_to_nb_after_abd, 1)},
                ],
            },
            "nb_west_curb_s03_only": {
                "direction": "NB", "side": "West (Rua Airó / S03 only, busway synced/yield)",
                "total_m": round(s03_win["crossing_len_m"] + w_island + abd_win["crossing_len_m"] + w_to_nb_after_abd, 1),
                "segments": [
                    {"kind": "cross", "signal": "S03", "length_m": round(s03_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(w_island + abd_win["crossing_len_m"] + w_to_nb_after_abd, 1)},
                ],
            },
            "sb_west_curb": {
                "direction": "SB", "side": "West (Rua Airó / S03 curb)",
                "total_m": round(s03_win["crossing_len_m"] + w_to_sb_med, 1),
                "segments": [
                    {"kind": "cross", "signal": "S03", "length_m": round(s03_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(w_to_sb_med, 1)},
                ],
            },
            "sb_east_curb": {
                "direction": "SB", "side": "East (Parque Central / S04 curb + ABD light)",
                "total_m": round(s04_win["crossing_len_m"] + e_island + abd_win["crossing_len_m"] + e_to_sb_after_abd, 1),
                "segments": [
                    {"kind": "cross", "signal": "S04", "length_m": round(s04_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(e_island, 1)},
                    {"kind": "cross", "signal": "ABD_6848385285", "length_m": round(abd_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(e_to_sb_after_abd, 1)},
                ],
            },
            "sb_east_curb_s04_only": {
                "direction": "SB", "side": "East (Parque Central / S04 only, busway synced/yield)",
                "total_m": round(s04_win["crossing_len_m"] + e_island + abd_win["crossing_len_m"] + e_to_sb_after_abd, 1),
                "segments": [
                    {"kind": "cross", "signal": "S04", "length_m": round(s04_win["crossing_len_m"], 1)},
                    {"kind": "walk", "length_m": round(e_island + abd_win["crossing_len_m"] + e_to_sb_after_abd, 1)},
                ],
            },
        },
    }


def signal_wait_s(arrival_t: float, cycle_s: float, offset_s: float, walk_start_s: float, walk_s: float) -> float:
    """
    Seconds a pedestrian waits at a crossing before the steady green Walk signal allows stepping off.
    CONTRAN Vol. V forbids starting a crossing during flashing red (ped_clear) or steady red.
    """
    rel = (arrival_t - offset_s) % cycle_s
    if walk_start_s <= rel < walk_start_s + walk_s:
        return 0.0
    if rel < walk_start_s:
        return walk_start_s - rel
    return (cycle_s - rel) + walk_start_s


def platform_arrival_time(
    start_t: float,
    walk_speed_ms: float,
    segments: list[dict],
    signal_specs: dict[str, dict],
) -> tuple[float, float]:
    """Return (platform_arrival_t, total_signal_wait_s) along a legal walking route."""
    t = start_t
    total_wait = 0.0
    for seg in segments:
        if seg["kind"] == "walk":
            t += seg["length_m"] / walk_speed_ms
        elif seg["kind"] == "cross":
            sp = signal_specs[seg["signal"]]
            w = signal_wait_s(t, sp["cycle_s"], sp["offset_s"], sp["walk_start_s"], sp["walk_s"])
            total_wait += w
            t += w + seg["length_m"] / walk_speed_ms
        else:
            raise ValueError(f"Unknown segment kind: {seg['kind']}")
    return t, total_wait


def _earliest_board_time(
    t_plat: float,
    deps: list[float],
    arrs: list[float],
    shift_all: float,
    skip_idx: int = -1,
    target_cand: float | None = None,
) -> float:
    """
    Return earliest boarding timestamp (>= t_plat) among buses with shifted departure >= t_plat.
    Buses are sorted by dep_s; scans a narrow dwell lookahead window (45 s) so a bus that arrived
    earlier with a slightly longer dwell is never missed. Returns -1.0 if none is catchable.
    """
    best = target_cand if target_cand is not None else float("inf")
    n = len(deps)
    j = bisect.bisect_left(deps, t_plat - shift_all)
    while j < n:
        if j != skip_idx:
            dep_j = deps[j] + shift_all
            if dep_j - 45.0 > best:
                break
            arr_j = arrs[j] + shift_all
            cand = t_plat if t_plat >= arr_j else arr_j
            if cand < best:
                best = cand
            if cand == t_plat:
                break
        j += 1
    return best if best < float("inf") else -1.0


def evaluate_boarding_for_seed(
    base_buses: list[dict],
    eval_buses: list[dict],
    segments: list[dict],
    signal_specs: dict[str, dict],
    speeds_ms: tuple[float, ...] = WALK_SPEEDS_MS,
    lead_times_s: tuple[int, ...] = LEAD_TIMES_S,
    lateness_values_s: tuple[int, ...] = LATENESS_VALUES_S,
    lateness_mode: str = "corridor",
    anchor_mode: str = "self",
) -> dict:
    """
    Match each simulated trunk bus departure against a legal curb-to-platform walking route.

    Anchor modes:
    - "self" (default): curb departure t_start is anchored symmetrically to each run's own
      simulated bus departure b["dep_s"], using base_buses only to filter to the exact shared
      vehicle_id set. This prevents SUMO's single global RNG stream from injecting spurious
      cross-cycle jitter into unchanged routes (such as West curb) when S04 shifts.
    - "base": t_start is anchored to shift=0 baseline departure base_by_vid[vid]["dep_s"] for
      sensitivity auditing.

    Boarding definitions:
    - missed: platform arrival t_plat > shifted departure of the targeted scheduled bus.
    - mean_min_same / mean_min_any: minutes from curb start t_start until boarding the earliest
      catchable bus of the same route or any ABD trunk route whose departure >= t_plat (whether
      earlier than, equal to, or later than the targeted bus).
    """
    base_by_vid = {b["vehicle_id"]: b for b in base_buses}
    eval_sorted = sorted(eval_buses, key=lambda b: b["dep_s"])
    all_deps = [b["dep_s"] for b in eval_sorted]
    all_arrs = [b["arr_s"] for b in eval_sorted]

    by_route_indices: dict[str, list[int]] = {}
    for i, b in enumerate(eval_sorted):
        by_route_indices.setdefault(b["route"], []).append(i)
    by_route_deps = {rt: [all_deps[i] for i in idxs] for rt, idxs in by_route_indices.items()}
    by_route_arrs = {rt: [all_arrs[i] for i in idxs] for rt, idxs in by_route_indices.items()}

    compiled_legs = []
    for seg in segments:
        if seg["kind"] == "walk":
            compiled_legs.append((False, seg["length_m"], 0.0, 0.0, 0.0, 0.0))
        else:
            sp = signal_specs[seg["signal"]]
            compiled_legs.append((True, seg["length_m"], sp["cycle_s"], sp["offset_s"], sp["walk_start_s"], sp["walk_s"]))

    targets = []
    for i, b in enumerate(eval_sorted):
        vid = b["vehicle_id"]
        if vid not in base_by_vid:
            continue
        r_idxs = by_route_indices[b["route"]]
        r_pos_next = bisect.bisect_right(r_idxs, i)
        if r_pos_next < len(r_idxs):
            r_self = r_pos_next - 1
            sched_dep = b["dep_s"] if anchor_mode == "self" else base_by_vid[vid]["dep_s"]
            targets.append((i, r_self, b["route"], b["arr_s"], b["dep_s"], sched_dep))

    def new_acc(keep_same_list: bool = False) -> dict:
        return {
            "n": 0, "missed": 0, "sum_any": 0.0, "cnt_any": 0,
            "sum_same": 0.0, "cnt_same": 0, "sum_sw": 0.0, "uncaught": 0,
            "same_vals": [] if keep_same_list else None,
        }

    overall = new_acc(keep_same_list=True)
    by_speed = {v: new_acc(keep_same_list=True) for v in speeds_ms}
    by_lateness = {lt: new_acc(keep_same_list=True) for lt in lateness_values_s}
    by_lead = {ld: new_acc(keep_same_list=False) for ld in lead_times_s}
    by_sl = {(v, lt): new_acc(keep_same_list=False) for v in speeds_ms for lt in lateness_values_s}

    is_corridor = lateness_mode == "corridor"

    for idx, r_self, route, b_arr, b_dep, sched_dep in targets:
        r_deps = by_route_deps[route]
        r_arrs = by_route_arrs[route]

        for v in speeds_ms:
            inv_v = 1.0 / v
            acc_v = by_speed[v]
            for lead in lead_times_s:
                t_start = sched_dep - float(lead)
                t = t_start
                sw = 0.0
                for is_cross, dlen, cyc, off, ws, wd in compiled_legs:
                    if is_cross:
                        rel = (t - off) % cyc
                        if ws <= rel < ws + wd:
                            w = 0.0
                        elif rel < ws:
                            w = ws - rel
                        else:
                            w = (cyc - rel) + ws
                        sw += w
                        t += w + dlen * inv_v
                    else:
                        t += dlen * inv_v
                t_plat = t
                acc_ld = by_lead[lead]

                for late in lateness_values_s:
                    fl = float(late)
                    t_arr_t = b_arr + fl
                    t_dep_t = b_dep + fl
                    missed = t_plat > t_dep_t

                    if is_corridor:
                        bt_any = _earliest_board_time(t_plat, all_deps, all_arrs, fl)
                        bt_same = _earliest_board_time(t_plat, r_deps, r_arrs, fl)
                    else:
                        t_cand = (t_plat if t_plat >= t_arr_t else t_arr_t) if not missed else None
                        bt_any = _earliest_board_time(t_plat, all_deps, all_arrs, 0.0, skip_idx=idx, target_cand=t_cand)
                        bt_same = _earliest_board_time(t_plat, r_deps, r_arrs, 0.0, skip_idx=r_self, target_cand=t_cand)

                    w_any = (bt_any - t_start) / 60.0 if bt_any >= 0.0 else -1.0
                    w_same = (bt_same - t_start) / 60.0 if bt_same >= 0.0 else -1.0

                    acc_lt = by_lateness[late]
                    acc_sl = by_sl[(v, late)]
                    for acc in (overall, acc_v, acc_lt, acc_ld, acc_sl):
                        acc["n"] += 1
                        if missed:
                            acc["missed"] += 1
                        acc["sum_sw"] += sw
                        if w_any >= 0.0:
                            acc["sum_any"] += w_any
                            acc["cnt_any"] += 1
                        if w_same >= 0.0:
                            acc["sum_same"] += w_same
                            acc["cnt_same"] += 1
                            if acc["same_vals"] is not None:
                                acc["same_vals"].append(w_same)
                        else:
                            acc["uncaught"] += 1

    def finish(acc: dict) -> dict:
        n = acc["n"]
        out = {
            "trials": n,
            "missed_pct": round(100.0 * acc["missed"] / n, 2) if n else 0.0,
            "mean_min_same": round(acc["sum_same"] / acc["cnt_same"], 3) if acc["cnt_same"] else 0.0,
            "mean_min_any": round(acc["sum_any"] / acc["cnt_any"], 3) if acc["cnt_any"] else 0.0,
            "mean_sig_wait_s": round(acc["sum_sw"] / n, 2) if n else 0.0,
            "uncaught_same": acc["uncaught"],
        }
        if acc["same_vals"] is not None:
            out["p95_min_same"] = round(percentile(acc["same_vals"], 95), 3) if acc["same_vals"] else 0.0
        return out

    return {
        "target_buses": len(targets),
        "overall": finish(overall),
        "by_speed": {f"{v:.2f}": finish(by_speed[v]) for v in speeds_ms},
        "by_lateness": {str(lt): finish(by_lateness[lt]) for lt in lateness_values_s},
        "by_lead": {str(ld): finish(by_lead[ld]) for ld in lead_times_s},
        "by_speed_lateness": {
            f"{v:.2f}": {str(lt): finish(by_sl[(v, lt)]) for lt in lateness_values_s}
            for v in speeds_ms
        },
    }

def run_sumo_with_stop_log(exp_id: str, s04_shift_s: int, seed: int, port: int | None = None) -> tuple[dict, list[dict]]:
    """
    Run one full SUMO simulation (identical settings to src/run_experiments.py) with S04 shifted by
    `s04_shift_s`, returning (road_metrics_row, stop_events_rows).
    """
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    offs = shifted_offsets(topo, exp_id, s04_shift_s)
    run_tag = f"issue9_{exp_id}_s04_{s04_shift_s}_seed{seed}"
    run_dir = RAW_RUNS_DIR / run_tag
    run_dir.mkdir(parents=True, exist_ok=True)

    rou_path = run_dir / "demand.rou.xml"
    tls_path = run_dir / "tls.add.xml"
    tripinfo_path = run_dir / "tripinfo.xml"
    stats_path = run_dir / "stats.xml"

    demand_meta = generate_routes_file(topo=topo, gtfs=gtfs, out_rou=rou_path, seed=seed)
    build_tls_additional_file(
        topo=topo,
        out_path=tls_path,
        program_id=f"{exp_id.lower().replace('-', '_')}_s04_{abs(s04_shift_s)}",
        offsets_s=offs,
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

    cross_edges_by_tls: dict[str, list[str]] = {}
    for e in topo["cross_approach_edges"]:
        cross_edges_by_tls.setdefault(e["tls_id"], []).append(e["id"])

    cross_queue_samples: list[int] = []
    stop_span: dict[tuple[str, str], list[int]] = {}

    traci.start(sumo_cmd, port=port)
    try:
        step = 0
        while step < SIM_END_S and traci.simulation.getMinExpectedNumber() > 0:
            traci.simulationStep()
            step += 1

            if MEASURE_START_S <= step <= MEASURE_END_S and step % QUEUE_POLL_INTERVAL_S == 0:
                total_halting = sum(
                    traci.edge.getLastStepHaltingNumber(eid)
                    for eids in cross_edges_by_tls.values()
                    for eid in eids
                )
                cross_queue_samples.append(total_halting)

            if step >= MEASURE_START_S:
                for lane_id, direction in ((PARAISO_NB_LANE, "NB"), (PARAISO_SB_LANE, "SB")):
                    for vid in traci.lane.getLastStepVehicleIDs(lane_id):
                        if not vid.startswith("trolley_"):
                            continue
                        if traci.vehicle.isStopped(vid):
                            k = (direction, vid)
                            if k not in stop_span:
                                stop_span[k] = [step, step]
                            else:
                                stop_span[k][1] = step
    finally:
        traci.close()

    metrics = parse_tripinfo_and_stats(tripinfo_path, stats_path)
    metrics["total_trips"] = demand_meta["total_trips"]
    metrics["cross_max_queue_veh"] = max(cross_queue_samples) if cross_queue_samples else 0

    s04_id = topo["corridor_tls"][3]["tls_id"]
    run_row = {
        "exp_id": exp_id,
        "s04_shift_s": s04_shift_s,
        "s04_offset_s": offs[s04_id],
        "seed": seed,
        **{k: metrics[k] for k in ROAD_METRICS + SAFETY},
    }
    stop_rows = []
    for (direction, vid), (t0, t1) in sorted(stop_span.items(), key=lambda item: (item[0][0], item[1][0], item[0][1])):
        stop_rows.append({
            "exp_id": exp_id,
            "s04_shift_s": s04_shift_s,
            "seed": seed,
            "direction": direction,
            "vehicle_id": vid,
            "route": vid.split("_")[2],
            "arr_s": t0,
            "dep_s": t1 + 1,
        })
    return run_row, stop_rows


def _job(args: tuple[str, int, int, int | None]) -> tuple[dict, list[dict]]:
    return run_sumo_with_stop_log(*args)


def simulate(workers: int) -> None:
    jobs = [(e, sh, s) for e in EXP_IDS for sh in SHIFTS_S for s in DEFAULT_SEEDS]
    jobs = [(*j, None) for j in jobs]
    run_rows: list[dict] = []
    stop_rows: list[dict] = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for rrow, srows in pool.map(_job, jobs):
            run_rows.append(rrow)
            stop_rows.extend(srows)
            print(
                f"{len(run_rows)}/{len(jobs)} {rrow['exp_id']} shift={rrow['s04_shift_s']:+3d}s "
                f"seed={rrow['seed']} veh_h={rrow['veh_hours_total']} "
                f"tele={rrow['teleports']} coll={rrow['collisions']} stops={len(srows)}",
                flush=True,
            )
    run_rows.sort(key=lambda r: (r["exp_id"], int(r["s04_shift_s"]), int(r["seed"])))
    stop_rows.sort(key=lambda r: (r["exp_id"], int(r["s04_shift_s"]), int(r["seed"]), r["direction"], int(r["arr_s"]), r["vehicle_id"]))

    with RUNS_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(run_rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(run_rows)
    with STOPS_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(stop_rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(stop_rows)


def paired_road_cost(base_rows: list[dict], shifted_rows: list[dict], buses: dict[str, int]) -> dict:
    """Seed-paired road-user cost of shifting S04 earlier (with 95% Student-t CIs)."""
    def car_all(r: dict) -> float:
        hours = sum(float(r[f"veh_hours_{k}"]) for k in ("car_nb", "car_sb", "cross"))
        return hours * 3600.0 / (int(r["completed_main_cars"]) + int(r["completed_cross_cars"]))

    def bus_pax(occ: tuple[float, float]):
        weight = {"abd_nb": occ[0], "abd_sb": occ[1], "mixed": MIXED_BUS_OCCUPANCY}
        pax = sum(weight[k] * buses[k] for k in weight)
        field = {"abd_nb": "veh_hours_abd_nb", "abd_sb": "veh_hours_abd_sb", "mixed": "veh_hours_mixed_bus"}
        return lambda r: sum(float(r[field[k]]) * weight[k] for k in weight) * 3600.0 / pax

    measures = {
        "veh_hours_total": lambda r: float(r["veh_hours_total"]),
        "person_hours_mid": lambda r: float(r["person_hours_lost"]),
        "person_hours_low": lambda r: float(r["person_hours_low_occ"]),
        "person_hours_high": lambda r: float(r["person_hours_high_occ"]),
        "car_nb_delay_s": lambda r: float(r["car_nb_mean_delay_s"]),
        "car_all_delay_s": car_all,
        "bus_passenger_delay_s": bus_pax(ABD_OCCUPANCY_SENSITIVITY["mid"]),
        "ped_mean_wait_s": lambda r: float(r["ped_mean_wait_s"]),
        "ped_p95_wait_s": lambda r: float(r["ped_p95_wait_s"]),
        "cross_max_queue_veh": lambda r: float(r["cross_max_queue_veh"]),
    }
    b_map = {int(r["seed"]): r for r in base_rows}
    s_map = {int(r["seed"]): r for r in shifted_rows}
    seeds = sorted(b_map)
    if seeds != sorted(s_map):
        raise ValueError("Paired road cost requires identical seeds")

    out = {}
    for name, fn in measures.items():
        bv = [fn(b_map[s]) for s in seeds]
        dv = [fn(s_map[s]) - fn(b_map[s]) for s in seeds]
        b_mean = statistics.mean(bv)
        d_mean = statistics.mean(dv)
        out[name] = {
            "base": round(b_mean, 2),
            "shifted": round(b_mean + d_mean, 2),
            "change": round(d_mean, 2),
            "ci95": _ci95(dv),
            "change_pct": round(100.0 * d_mean / b_mean, 1) if b_mean > 0 else 0.0,
        }
    return out


def _agg_seed_dicts(seed_items: list[dict], fields: tuple[str, ...]) -> dict:
    out = {}
    for f in fields:
        vals = [float(x[f]) for x in seed_items]
        out[f] = round(statistics.mean(vals), 2)
        out[f"{f}_ci95"] = _ci95(vals)
    return out


def _paired_route_diff(list_a: list[dict], list_b: list[dict]) -> dict:
    """Seed-paired difference (route A minus route B) on overall missed %, same-line & any-bus wait."""
    dm = [a["overall"]["missed_pct"] - b["overall"]["missed_pct"] for a, b in zip(list_a, list_b)]
    ds_min = [a["overall"]["mean_min_same"] - b["overall"]["mean_min_same"] for a, b in zip(list_a, list_b)]
    da_min = [a["overall"]["mean_min_any"] - b["overall"]["mean_min_any"] for a, b in zip(list_a, list_b)]
    ds_s = [x * 60.0 for x in ds_min]
    da_s = [x * 60.0 for x in da_min]
    return {
        "delta_missed_pp": round(statistics.mean(dm), 2),
        "delta_missed_pp_ci95": _ci95(dm),
        "delta_min_same": round(statistics.mean(ds_min), 3),
        "delta_min_same_ci95": round(_ci95(ds_s) / 60.0, 3),
        "delta_s_same": round(statistics.mean(ds_s), 1),
        "delta_s_same_ci95": _ci95(ds_s),
        "delta_min_any": round(statistics.mean(da_min), 3),
        "delta_min_any_ci95": round(_ci95(da_s) / 60.0, 3),
        "delta_s_any": round(statistics.mean(da_s), 1),
        "delta_s_any_ci95": _ci95(da_s),
    }


def _circular_bus_profile(stops: list[dict], s04_offset_s: float, s04_walk_start_s: float) -> dict:
    """
    Compute wrap-safe circular arrival/stopped-bus distributions over one 150 s cycle relative to
    S04's unshifted cycle start (t = 0). Avoids linear median wrap-around artifacts.
    """
    arr_rels = [(b["arr_s"] - s04_offset_s) % CYCLE_S for b in stops]
    dep_rels = [(b["dep_s"] - s04_offset_s) % CYCLE_S for b in stops]
    dwells = [b["dep_s"] - b["arr_s"] for b in stops]
    n = len(stops)

    bins_10s = [0] * 15
    for a in arr_rels:
        bins_10s[min(14, int(a // 10))] += 1

    # Exact per-second stopped-bus occupancy averaged into 30 five-second bins across [0, 150)
    sec_counts = [0] * int(CYCLE_S)
    for a, d in zip(arr_rels, dwells):
        s_lo = int(math.floor(a))
        s_hi = int(math.ceil(a + d))
        for sec in range(s_lo, s_hi):
            sec_counts[sec % int(CYCLE_S)] += 1
    stopped_pct_5s = [
        round(100.0 * sum(sec_counts[i * 5 : (i + 1) * 5]) / (5.0 * n), 1) if n else 0.0
        for i in range(30)
    ]

    # Primary arrival wave center via circular 20 s sliding window, paired with true median dwell
    def circ_dist(a: float, b: float) -> float:
        d = abs(a - b) % CYCLE_S
        return min(d, CYCLE_S - d)

    best_c = max(range(int(CYCLE_S)), key=lambda c: sum(1 for a in arr_rels if circ_dist(a, c) <= 10.0))
    wave_pts = [a for a in arr_rels if circ_dist(a, best_c) <= 15.0]
    two_pi = 2.0 * math.pi
    sx = sum(math.cos(two_pi * a / CYCLE_S) for a in wave_pts)
    sy = sum(math.sin(two_pi * a / CYCLE_S) for a in wave_pts)
    peak_arr = ((math.atan2(sy, sx) / two_pi) * CYCLE_S) % CYCLE_S
    med_dwell = statistics.median(dwells)
    peak_dep = (peak_arr + med_dwell) % CYCLE_S

    # Wave shares useful for bimodal EXP-02 and shifted cycle diagnostics
    pct_dep_after_walk = round(100.0 * sum(1 for d in dep_rels if d >= s04_walk_start_s) / n, 1) if n else 0.0
    pct_arr_40_60 = round(100.0 * sum(1 for a in arr_rels if 40.0 <= a < 60.0) / n, 1) if n else 0.0
    pct_arr_70_100 = round(100.0 * sum(1 for a in arr_rels if 70.0 <= a < 100.0) / n, 1) if n else 0.0
    peak_stopped_s = max(range(int(CYCLE_S)), key=lambda s: sec_counts[s])

    return {
        "n_bus_stops": n,
        "peak_arr_rel_s04": round(peak_arr, 1),
        "peak_dep_rel_s04": round(peak_dep, 1),
        "median_dwell_s": round(med_dwell, 1),
        "mean_dwell_s": round(statistics.mean(dwells), 1),
        "min_dwell_s": round(min(dwells), 1),
        "max_dwell_s": round(max(dwells), 1),
        "pct_dep_after_s04_open": pct_dep_after_walk,
        "pct_arr_40_60": pct_arr_40_60,
        "pct_arr_70_100": pct_arr_70_100,
        "peak_stopped_s": peak_stopped_s,
        "peak_stopped_pct": round(100.0 * sec_counts[peak_stopped_s] / n, 1) if n else 0.0,
        "arr_bins_10s": bins_10s,
        "stopped_pct_5s": stopped_pct_5s,
    }


def build_summary() -> dict:
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    geom = measure_paraiso_geometry(topo, gtfs)

    with RUNS_CSV.open(encoding="utf-8") as f:
        run_rows = list(csv.DictReader(f))
    with STOPS_CSV.open(encoding="utf-8") as f:
        stop_rows_raw = list(csv.DictReader(f))

    stops_idx: dict[tuple[str, int, int, str], list[dict]] = {}
    for r in stop_rows_raw:
        k = (r["exp_id"], int(r["s04_shift_s"]), int(r["seed"]), r["direction"])
        stops_idx.setdefault(k, []).append({
            "vehicle_id": r["vehicle_id"],
            "route": r["route"],
            "arr_s": float(r["arr_s"]),
            "dep_s": float(r["dep_s"]),
        })

    hour = [b for b in gtfs["weekday_peak_departures"] if 0 <= b["dep_offset_sec_from_0700"] < 3600]
    trunk = [b["direction"] for b in hour if b["route_short_name"] in ABD_TRUNK_ROUTES]
    buses_count = {"abd_nb": trunk.count("NB"), "abd_sb": trunk.count("SB"), "mixed": len(hour) - len(trunk)}

    s03_id = _find_tls(topo, S03_TLS_ID)["tls_id"]
    s04_id = _find_tls(topo, S04_TLS_ID)["tls_id"]
    s04_walk_start = geom["signals"]["S04"]["walk_start_s"]

    plans_out: dict[str, dict] = {}
    for exp_id in EXP_IDS:
        base_offs = base_offsets(topo, exp_id)
        base_run_rows = [r for r in run_rows if r["exp_id"] == exp_id and int(r["s04_shift_s"]) == 0]
        plan_entry: dict = {
            "s03_offset_s": base_offs[s03_id],
            "s04_base_offset_s": base_offs[s04_id],
            "shifts": {},
            "bus_phase_profile": {},
            "busway_offset_sweep_nb_west": {},
        }

        for direction in ("NB", "SB"):
            all_dir_stops = [b for seed in DEFAULT_SEEDS for b in stops_idx[(exp_id, 0, seed, direction)]]
            plan_entry["bus_phase_profile"][direction] = _circular_bus_profile(
                all_dir_stops, base_offs[s04_id], s04_walk_start
            )

        # C5 sensitivity: sweep 6848385285's arbitrary 90 s offset across 0..80 s (gcd(150, 90) = 30 s)
        sweep_pts = []
        w_segs = geom["routes"]["nb_west_curb"]["segments"]
        for bw_off in BUSWAY_OFFSET_SWEEP_S:
            bw_specs = {
                "S03": {**geom["signals"]["S03"], "offset_s": base_offs[s03_id]},
                "S04": {**geom["signals"]["S04"], "offset_s": base_offs[s04_id]},
                "ABD_6848385285": {**geom["signals"]["ABD_6848385285"], "offset_s": float(bw_off)},
            }
            per_s = [
                evaluate_boarding_for_seed(
                    stops_idx[(exp_id, 0, seed, "NB")],
                    stops_idx[(exp_id, 0, seed, "NB")],
                    w_segs,
                    bw_specs,
                    lateness_mode="corridor",
                )["overall"]
                for seed in DEFAULT_SEEDS
            ]
            sweep_pts.append({
                "offset_s": bw_off,
                "missed_pct": round(statistics.mean(x["missed_pct"] for x in per_s), 2),
                "mean_min_same": round(statistics.mean(x["mean_min_same"] for x in per_s), 2),
                "mean_min_any": round(statistics.mean(x["mean_min_any"] for x in per_s), 2),
                "mean_sig_wait_s": round(statistics.mean(x["mean_sig_wait_s"] for x in per_s), 1),
            })
        plan_entry["busway_offset_sweep_nb_west"] = {
            "min_missed_pct": min(x["missed_pct"] for x in sweep_pts),
            "max_missed_pct": max(x["missed_pct"] for x in sweep_pts),
            "min_mean_min_same": min(x["mean_min_same"] for x in sweep_pts),
            "max_mean_min_same": max(x["mean_min_same"] for x in sweep_pts),
            "min_sig_wait_s": min(x["mean_sig_wait_s"] for x in sweep_pts),
            "max_sig_wait_s": max(x["mean_sig_wait_s"] for x in sweep_pts),
            "by_offset": sweep_pts,
        }

        seed_boarding_by_shift: dict[int, dict[str, list[dict]]] = {}
        for sh in SHIFTS_S:
            offs = shifted_offsets(topo, exp_id, sh)
            sig_specs = {
                "S03": {**geom["signals"]["S03"], "offset_s": offs[s03_id]},
                "S04": {**geom["signals"]["S04"], "offset_s": offs[s04_id]},
                "ABD_6848385285": geom["signals"]["ABD_6848385285"],
            }
            sh_run_rows = [r for r in run_rows if r["exp_id"] == exp_id and int(r["s04_shift_s"]) == sh]

            route_results = {}
            seed_boarding_by_shift[sh] = {}
            for rkey, rmeta in geom["routes"].items():
                direction = rmeta["direction"]
                per_seed = []
                per_seed_single = []
                per_seed_base_anchor = []
                for seed in DEFAULT_SEEDS:
                    b_base = stops_idx[(exp_id, 0, seed, direction)]
                    b_eval = stops_idx[(exp_id, sh, seed, direction)]
                    per_seed.append(
                        evaluate_boarding_for_seed(b_base, b_eval, rmeta["segments"], sig_specs, lateness_mode="corridor")
                    )
                    if rkey in ("nb_east_curb", "nb_west_curb") and sh in (0, -45, -75):
                        per_seed_single.append(
                            evaluate_boarding_for_seed(b_base, b_eval, rmeta["segments"], sig_specs, lateness_mode="single_bus")
                        )
                    if rkey == "nb_east_curb" and sh != 0:
                        per_seed_base_anchor.append(
                            evaluate_boarding_for_seed(
                                b_base, b_eval, rmeta["segments"], sig_specs, lateness_mode="corridor", anchor_mode="base"
                            )
                        )
                seed_boarding_by_shift[sh][rkey] = per_seed

                metric_fields = ("missed_pct", "mean_min_same", "mean_min_any", "p95_min_same", "mean_sig_wait_s")
                cell_fields = ("missed_pct", "mean_min_same", "mean_min_any", "mean_sig_wait_s")
                entry = {
                    "target_buses_per_seed": per_seed[0]["target_buses"],
                    "trials_per_seed": per_seed[0]["overall"]["trials"],
                    "uncaught_same_total": sum(x["overall"]["uncaught_same"] for x in per_seed),
                    "overall": _agg_seed_dicts([x["overall"] for x in per_seed], metric_fields),
                    "by_speed": {
                        f"{v:.2f}": _agg_seed_dicts([x["by_speed"][f"{v:.2f}"] for x in per_seed], metric_fields)
                        for v in WALK_SPEEDS_MS
                    },
                    "by_lateness": {
                        str(lt): _agg_seed_dicts([x["by_lateness"][str(lt)] for x in per_seed], metric_fields)
                        for lt in LATENESS_VALUES_S
                    },
                    "by_lead": {
                        str(ld): _agg_seed_dicts([x["by_lead"][str(ld)] for x in per_seed], ("missed_pct", "mean_min_same", "mean_min_any"))
                        for ld in LEAD_TIMES_S
                    },
                    "by_speed_lateness": {
                        f"{v:.2f}": {
                            str(lt): {
                                f: round(statistics.mean(float(x["by_speed_lateness"][f"{v:.2f}"][str(lt)][f]) for x in per_seed), 2)
                                for f in cell_fields
                            }
                            for lt in LATENESS_VALUES_S
                        }
                        for v in WALK_SPEEDS_MS
                    },
                }
                if per_seed_single:
                    entry["single_bus_lateness_overall"] = _agg_seed_dicts(
                        [x["overall"] for x in per_seed_single], ("missed_pct", "mean_min_same", "mean_min_any")
                    )
                if per_seed_base_anchor:
                    entry["base_anchor_sensitivity_overall"] = _agg_seed_dicts(
                        [x["overall"] for x in per_seed_base_anchor], ("missed_pct", "mean_min_same", "mean_min_any")
                    )
                route_results[rkey] = entry

            shift_entry = {
                "s04_offset_s": offs[s04_id],
                "s04_walk_rel_base_start_s": round((geom["signals"]["S04"]["walk_start_s"] + sh) % CYCLE_S, 1),
                "s04_walk_rel_base_end_s": round(
                    (geom["signals"]["S04"]["walk_start_s"] + geom["signals"]["S04"]["walk_s"] + sh) % CYCLE_S, 1
                ),
                "road_cost_vs_current": paired_road_cost(base_run_rows, sh_run_rows, buses_count),
                "paired_side_contrasts": {
                    "west_vs_east_curb": _paired_route_diff(
                        seed_boarding_by_shift[sh]["nb_west_curb"], seed_boarding_by_shift[sh]["nb_east_curb"]
                    ),
                    "west_vs_east_opposite": _paired_route_diff(
                        seed_boarding_by_shift[sh]["nb_west_curb"], seed_boarding_by_shift[sh]["nb_east_opposite"]
                    ),
                    "west_s03_only_vs_east_opposite": _paired_route_diff(
                        seed_boarding_by_shift[sh]["nb_west_curb_s03_only"], seed_boarding_by_shift[sh]["nb_east_opposite"]
                    ),
                },
                "routes": route_results,
            }

            if sh != 0:
                shift_entry["paired_boarding_vs_current"] = {
                    rkey: _paired_route_diff(seed_boarding_by_shift[sh][rkey], seed_boarding_by_shift[0][rkey])
                    for rkey in ("nb_east_curb", "nb_east_opposite", "sb_east_curb", "sb_east_curb_s04_only")
                }

            plan_entry["shifts"][str(sh)] = shift_entry
        plans_out[exp_id] = plan_entry

    return {
        "epistemic_label": "Demonstrated (Uncalibrated Simulation)",
        "cycle_s": CYCLE_S,
        "seeds": DEFAULT_SEEDS,
        "shifts_s": list(SHIFTS_S),
        "walk_speeds_ms": list(WALK_SPEEDS_MS),
        "lead_times_s": list(LEAD_TIMES_S),
        "lateness_values_s": list(LATENESS_VALUES_S),
        "runs": len(run_rows),
        "runs_with_teleport": sum(int(r["teleports"]) > 0 for r in run_rows),
        "runs_with_collision": sum(int(r["collisions"]) > 0 for r in run_rows),
        "runs_with_unfinished_or_uninserted": sum(
            int(r["unfinished_measured"]) + int(r["uninserted_vehicles"]) > 0 for r in run_rows
        ),
        "geometry": geom,
        "plans": plans_out,
    }


def draw_timing_diagram(summary: dict) -> str:
    """
    Draw docs/figures/paraiso-timing.svg: one 150-second cycle at Parada Metropolitana Paraíso
    (EXP-02 Green Wave) showing NB bus arrival waves & stopped-bus density, East S04 current vs
    shifted -75 s, West S03 + 90 s busway signal, and a 3-step stopwatch check for residents.
    """
    W, H = 960, 646
    L, R = 228, 932
    span = R - L
    exp2 = summary["plans"]["EXP-02"]
    exp0 = summary["plans"]["EXP-00"]
    prof = exp2["bus_phase_profile"]["NB"]
    s04_geom = summary["geometry"]["signals"]["S04"]
    s03_geom = summary["geometry"]["signals"]["S03"]
    e_curb_m = summary["geometry"]["routes"]["nb_east_curb"]["total_m"]
    w_curb_m = summary["geometry"]["routes"]["nb_west_curb"]["total_m"]
    opp_m = summary["geometry"]["routes"]["nb_east_opposite"]["total_m"]
    walk_t_11 = round(e_curb_m / 1.1, 0)

    def tx(sec: float) -> float:
        return L + ((sec % CYCLE_S) / CYCLE_S) * span

    def draw_band(y: float, h: float, start_s: float, dur_s: float, fill: str, stroke: str = "none") -> list[str]:
        s0 = start_s % CYCLE_S
        if s0 + dur_s <= CYCLE_S:
            return [f'<rect x="{L + s0 / CYCLE_S * span:.1f}" y="{y:.1f}" width="{dur_s / CYCLE_S * span:.1f}" height="{h:.1f}" rx="3" fill="{fill}" stroke="{stroke}"/>']
        p1 = CYCLE_S - s0
        p2 = dur_s - p1
        return [
            f'<rect x="{L + s0 / CYCLE_S * span:.1f}" y="{y:.1f}" width="{p1 / CYCLE_S * span:.1f}" height="{h:.1f}" rx="3" fill="{fill}" stroke="{stroke}"/>',
            f'<rect x="{L:.1f}" y="{y:.1f}" width="{p2 / CYCLE_S * span:.1f}" height="{h:.1f}" rx="3" fill="{fill}" stroke="{stroke}"/>',
        ]

    def txt(x: float, y: float, s: str, size: float = 12, fill: str = "#111827", anchor: str = "start", weight: int = 400) -> str:
        safe = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" fill="{fill}" text-anchor="{anchor}" font-weight="{weight}">{safe}</text>'

    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
        'font-family="system-ui, -apple-system, Segoe UI, Helvetica, Arial, sans-serif" role="img" '
        'aria-label="150-second signal and bus timing diagram at Parada Metropolitana Paraiso">',
        f'<rect width="{W}" height="{H}" fill="#ffffff"/>',
        txt(24, 34, "Parada Metropolitana Paraíso: one 150 s cycle (northbound green wave)", 19, "#111827", "start", 700),
        txt(24, 54, f"Seconds from S04 green-wave start (t = 0). Dashed line: 1.1 m/s walk ({walk_t_11:.0f} s). Row stats: 4-speed × 5-lateness averages.", 11.8, "#4b5563"),
    ]

    top_y, bot_y = 86, 442
    for s in range(0, 151, 15):
        xg = L + (s / CYCLE_S) * span
        dash = "" if s % 30 == 0 else ' stroke-dasharray="3 3"'
        out.append(f'<line x1="{xg:.1f}" x2="{xg:.1f}" y1="{top_y}" y2="{bot_y}" stroke="#e5e7eb"{dash}/>')
        out.append(txt(xg, top_y - 8, f"{s}s", 11, "#6b7280", "middle"))

    # Track 1: Bimodal NB bus arrivals (grey) + exact per-5s stopped-bus share (dark slate)
    y1 = 102
    out.append(txt(24, y1 + 16, "Northbound ABD bus", 13, "#111827", "start", 700))
    out.append(txt(24, y1 + 32, f"median dwell {prof['median_dwell_s']:.0f} s", 11.5, "#4b5563"))
    out.append(txt(24, y1 + 46, "20 seeds · 42 buses/h", 11, "#6b7280"))
    max_s = max(prof["stopped_pct_5s"]) or 1.0
    for i, pct in enumerate(prof["stopped_pct_5s"]):
        bh = (pct / max_s) * 34.0
        bx = L + (i * 5 / CYCLE_S) * span
        bw = (5 / CYCLE_S) * span - 1.5
        if bh > 0.5:
            out.append(f'<rect x="{bx + 0.75:.1f}" y="{y1 + 42 - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" fill="#1e293b" opacity="0.82" rx="1.5"/>')
    out.append(txt(tx(58), y1 + 58, f"Wave 1 ({prof['pct_arr_40_60']:.0f}% arrive 40–60s)", 10.5, "#111827", "middle", 700))
    out.append(txt(tx(97), y1 + 58, f"Wave 2 ({prof['pct_arr_70_100']:.0f}% arrive 70–100s)", 10.5, "#111827", "middle", 700))
    deadline_s = (prof["peak_dep_rel_s04"] - e_curb_m / 1.1) % CYCLE_S
    xd = tx(deadline_s)
    out.append(f'<line x1="{xd:.1f}" x2="{xd:.1f}" y1="{y1 + 20}" y2="{bot_y}" stroke="#b93822" stroke-width="1.8" stroke-dasharray="5 3"/>')
    out.append(txt(xd - 6, y1 + 14, f"Wave 1 East deadline ({deadline_s:.0f}s)", 10.8, "#b93822", "end", 700))

    # Track 2: East curb S04 current
    y2 = 196
    cur_e = exp2["shifts"]["0"]["routes"]["nb_east_curb"]["overall"]
    out.append(txt(24, y2 + 16, "East curb (S04 now)", 13, "#111827", "start", 700))
    out.append(txt(24, y2 + 32, f"{e_curb_m:.1f} m · 1 crossing", 11.5, "#4b5563"))
    out.append(txt(24, y2 + 46, f"{cur_e['missed_pct']:.1f}% missed · {cur_e['mean_min_same']:.2f} min", 11, "#b93822", "start", 600))
    out.append(f'<rect x="{L}" y="{y2 + 6}" width="{span}" height="28" rx="4" fill="#fde8e4"/>')
    out += draw_band(y2 + 6, 28, s04_geom["walk_start_s"], s04_geom["walk_s"], "#0b7a6e")
    out += draw_band(y2 + 6, 28, s04_geom["walk_start_s"] + s04_geom["walk_s"], s04_geom["clearance_s"], "#f59e0b")
    out.append(txt(tx(45.5), y2 + 24, "Red wall (0–91s): traps walkers before & during both bus waves", 11, "#8f2817", "middle", 600))
    out.append(txt(tx(114.7), y2 + 24, "Walk 91–138s", 11, "#ffffff", "middle", 700))
    out.append(txt(
        L + 4, y2 + 48,
        f"Walk opens at {s04_geom['walk_start_s']:.1f}s: Wave 1 already left, and Wave 2 leaves before a {walk_t_11:.0f}s walk finishes ({s04_geom['walk_start_s'] + walk_t_11:.0f}s).",
        10.8, "#4b5563",
    ))

    # Track 3: East curb S04 shifted -75 s
    y3 = 282
    sh75 = exp2["shifts"]["-75"]
    sh75_e = sh75["routes"]["nb_east_curb"]["overall"]
    car_cost = sh75["road_cost_vs_current"]["car_nb_delay_s"]["change"]
    exp0_cost = exp0["shifts"]["-45"]["road_cost_vs_current"]["car_nb_delay_s"]["change"]
    exp0_sb = exp0["shifts"]["-45"]["paired_boarding_vs_current"]["sb_east_curb"]["delta_missed_pp"]
    out.append(txt(24, y3 + 16, "East curb (S04 −75 s)", 13, "#0b7a6e", "start", 700))
    out.append(txt(24, y3 + 32, "46.6 s walk + 6 s clear", 11.5, "#4b5563"))
    out.append(txt(24, y3 + 46, f"{sh75_e['missed_pct']:.1f}% missed · {sh75_e['mean_min_same']:.2f} min", 11, "#0b7a6e", "start", 600))
    out.append(f'<rect x="{L}" y="{y3 + 6}" width="{span}" height="28" rx="4" fill="#fde8e4"/>')
    w75_s = (s04_geom["walk_start_s"] - 75.0) % CYCLE_S
    out += draw_band(y3 + 6, 28, w75_s, s04_geom["walk_s"], "#0b7a6e")
    out += draw_band(y3 + 6, 28, w75_s + s04_geom["walk_s"], s04_geom["clearance_s"], "#f59e0b")
    out.append(txt(tx(w75_s + s04_geom["walk_s"] / 2), y3 + 24, "Walk 16–63s (before waves)", 11, "#ffffff", "middle", 700))
    cur_e0 = exp2["shifts"]["0"]["routes"]["nb_east_curb"]["by_lateness"]["0"]["missed_pct"]
    sh75_e0 = sh75["routes"]["nb_east_curb"]["by_lateness"]["0"]["missed_pct"]
    out.append(txt(
        L + 4, y3 + 48,
        f"4-speed on-time misses fall {cur_e0:.1f}% to {sh75_e0:.1f}%, but green wave adds +{car_cost:.0f} s/car (EXP-00 −45 s: +{exp0_cost:.0f} s, SB +{exp0_sb:.1f} pp).",
        10.6, "#4b5563",
    ))

    # Track 4: West curb S03 + 90 s busway signal
    y4 = 368
    cur_w = exp2["shifts"]["0"]["routes"]["nb_west_curb"]["overall"]
    s03_rel_start = (s03_geom["walk_start_s"] + exp2["s03_offset_s"] - exp2["s04_base_offset_s"]) % CYCLE_S
    out.append(txt(24, y4 + 16, "West curb (S03 + ABD)", 13, "#111827", "start", 700))
    out.append(txt(24, y4 + 32, f"{w_curb_m:.1f} m · 2 crossings", 11.5, "#4b5563"))
    out.append(txt(24, y4 + 46, f"{cur_w['missed_pct']:.1f}% missed · {cur_w['mean_min_same']:.2f} min", 11, "#b93822", "start", 600))
    out.append(f'<rect x="{L}" y="{y4 + 6}" width="{span}" height="28" rx="4" fill="#fde8e4"/>')
    out += draw_band(y4 + 6, 28, s03_rel_start, s03_geom["walk_s"], "#0b7a6e")
    out += draw_band(y4 + 6, 28, s03_rel_start + s03_geom["walk_s"], s03_geom["clearance_s"], "#f59e0b")
    out.append(txt(tx(s03_rel_start + s03_geom["walk_s"] / 2), y4 + 24, "15s", 10.5, "#ffffff", "middle", 700))
    out.append(txt(tx(61.5), y4 + 24, "S03 red 135 s/cycle + uncoordinated 90 s busway light (5 s walk)", 11, "#8f2817", "middle", 600))
    opp_e = exp2["shifts"]["0"]["routes"]["nb_east_opposite"]["overall"]
    out.append(txt(
        L + 4, y4 + 48,
        f"Closer in meters, farther in minutes: West curb ({w_curb_m:.1f} m) misses more ({cur_w['missed_pct']:.1f}%) than East opposite ({opp_m:.1f} m, {opp_e['missed_pct']:.1f}%).",
        10.7, "#4b5563",
    ))

    ly = 464
    for lx, col, lbl in (
        (L, "#0b7a6e", "Walk green (legal to step off)"),
        (L + 206, "#f59e0b", "Flashing red clearance (6 s)"),
        (L + 394, "#fde8e4", "Pedestrian red"),
        (L + 510, "#1e293b", "NB buses stopped at platform"),
    ):
        out.append(f'<rect x="{lx}" y="{ly - 10}" width="14" height="12" rx="2" fill="{col}" stroke="#d1d5db"/>')
        out.append(txt(lx + 20, ly, lbl, 11, "#374151"))

    out.append(f'<rect x="24" y="486" width="{W - 48}" height="134" rx="10" fill="#f8fafc" stroke="#cbd5e1"/>')
    out.append(txt(42, 510, "How a resident can check this at Parada Paraíso (Av. Pereira Barreto × Parque Central) in 10 minutes:", 13, "#0f172a", "start", 700))
    out.append(txt(42, 532, "1. Stand at the Parque Central crosswalk (S04) with a phone stopwatch. Time 5 cycles green-to-green plus steady Walk duration.", 11.2, "#334155"))
    out.append(txt(42, 552, "2. Reset lap each time Walk turns green. Log when each northbound ABD bus stops and leaves, vs. your ~41 m walk (35–55 s).", 11.2, "#334155"))
    out.append(txt(42, 572, "3. Cross to Rua Airó (West curb) for 5 cycles. Check if the median busway signal switches with S03/S04 or on its own timer.", 11.2, "#334155"))
    out.append(txt(42, 600, "Uncalibrated simulation (v0.6, seeds 42–61). Signal timings and car volumes are assumptions pending Santo André DET e-SIC #12001820269.", 10.8, "#64748b"))
    out.append("</svg>")
    return "\n".join(out) + "\n"


def web_payload(summary: dict) -> str:
    """Emit only the compact fields consumed by web/bus-stop.html (~55 KB instead of ~380 KB)."""
    slim_plans = {}
    nb_keys = ("nb_east_curb", "nb_east_opposite", "nb_west_curb", "nb_west_curb_s03_only")
    sb_keys = ("sb_west_curb", "sb_east_curb", "sb_east_curb_s04_only")
    for pid, pdata in summary["plans"].items():
        slim_shifts = {}
        for sh_key, sh_data in pdata["shifts"].items():
            slim_routes = {}
            for rk in nb_keys:
                r = sh_data["routes"][rk]
                slim_routes[rk] = {
                    "overall": {k: r["overall"][k] for k in ("missed_pct", "mean_min_same", "mean_min_any", "mean_sig_wait_s")},
                    "by_speed_lateness": r["by_speed_lateness"],
                }
            for rk in sb_keys:
                r = sh_data["routes"][rk]
                slim_routes[rk] = {
                    "overall": {k: r["overall"][k] for k in ("missed_pct", "mean_min_same", "mean_min_any", "mean_sig_wait_s")},
                }
            se = {
                "s04_offset_s": sh_data["s04_offset_s"],
                "road_cost_vs_current": sh_data["road_cost_vs_current"],
                "routes": slim_routes,
            }
            if "paired_boarding_vs_current" in sh_data:
                se["paired_boarding_vs_current"] = sh_data["paired_boarding_vs_current"]
            slim_shifts[sh_key] = se
        slim_plans[pid] = {
            "s03_offset_s": pdata["s03_offset_s"],
            "s04_base_offset_s": pdata["s04_base_offset_s"],
            "bus_phase_profile": {"NB": pdata["bus_phase_profile"]["NB"]},
            "busway_offset_sweep_nb_west": {
                k: pdata["busway_offset_sweep_nb_west"][k]
                for k in ("min_missed_pct", "max_missed_pct", "min_sig_wait_s", "max_sig_wait_s")
            },
            "shifts": slim_shifts,
        }
    compact = {
        "cycle_s": summary["cycle_s"],
        "geometry": summary["geometry"],
        "plans": slim_plans,
    }
    return (
        "// Auto-generated from results/bus_stop_crossing_summary.json by scripts/bus_stop_crossing.py\n"
        f"window.BUS_STOP_DATA = {json.dumps(compact, separators=(',', ':'), ensure_ascii=False)};\n"
    )

def main() -> int:
    args = sys.argv[1:]
    if "--summary" not in args:
        workers = int(args[args.index("--workers") + 1]) if "--workers" in args else 4
        simulate(min(workers, os.cpu_count() or 1))
    summary = build_summary()
    SUMMARY_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    TIMING_SVG.parent.mkdir(parents=True, exist_ok=True)
    TIMING_SVG.write_text(draw_timing_diagram(summary), encoding="utf-8")
    WEB_DATA_JS.write_text(web_payload(summary), encoding="utf-8")
    for exp_id in EXP_IDS:
        p = summary["plans"][exp_id]
        print(f"\n=== {exp_id} ===")
        for sh in SHIFTS_S:
            se = p["shifts"][str(sh)]
            e_ov = se["routes"]["nb_east_curb"]["overall"]
            o_ov = se["routes"]["nb_east_opposite"]["overall"]
            w_ov = se["routes"]["nb_west_curb"]["overall"]
            rc = se["road_cost_vs_current"]
            print(
                f"  shift={sh:+3d}s | East(41.3m)={e_ov['missed_pct']:4.1f}%/{e_ov['mean_min_same']:.2f}m "
                f"| EastOpp({summary['geometry']['routes']['nb_east_opposite']['total_m']:.1f}m)={o_ov['missed_pct']:4.1f}%/{o_ov['mean_min_same']:.2f}m "
                f"| West(45.7m)={w_ov['missed_pct']:4.1f}%/{w_ov['mean_min_same']:.2f}m "
                f"| d_veh_h={rc['veh_hours_total']['change']:+5.2f}±{rc['veh_hours_total']['ci95']:.2f} "
                f"| d_car_nb={rc['car_nb_delay_s']['change']:+5.1f}±{rc['car_nb_delay_s']['ci95']:.1f}s"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
