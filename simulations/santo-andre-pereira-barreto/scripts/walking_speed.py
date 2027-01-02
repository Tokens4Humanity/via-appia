#!/usr/bin/env python3
"""
What would it cost to time the crossings for slower walkers?

The published plans work out every pedestrian clearance for 1.1 m/s in a 150 s cycle. Clearances for
0.9 m/s do not fit in that cycle at every signal, so the slower plan needs a longer one. This script
repeats EXP-00 and EXP-02 with three plans and compares them seed by seed:

  published      1.1 m/s, 150 s cycle
  longer_cycle   1.1 m/s, the shortest cycle in steps of 5 s that fits every signal at 0.9 m/s
  slower_pace    0.9 m/s, the same longer cycle

The total cost is slower_pace minus published. It has two parts: longer_cycle minus published, and
slower_pace minus longer_cycle, which is the longer crossing times alone. Network, trips and seeds
stay the same. The people simulated on foot keep SUMO's usual pace: only the signal times change.
This script never writes results/runs.csv.

The network draws one crossing at S09 at a slant, 32.4 m long. Its line on OpenStreetMap is 14.2 m
long. The runs are repeated with that crossing timed for 14.2 m, to show how much it matters.

It also lists every crossing with its signal times, and the shortest cycle that fits at each signal
for a range of walking speeds.

Usage:
  uv run python scripts/walking_speed.py              # simulate (240 runs), then summarize
  uv run python scripts/walking_speed.py --summary    # recompute the summary and the page data
  uv run python scripts/walking_speed.py --workers 3  # limit the parallel runs (default 10)
"""
from __future__ import annotations

import csv
import json
import math
import os
import statistics
import sys
import xml.etree.ElementTree as ET
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.build_network import OSM_FILE, haversine_m  # noqa: E402
from src.demand import ABD_OCCUPANCY_SENSITIVITY, ABD_TRUNK_ROUTES, MIXED_BUS_OCCUPANCY  # noqa: E402
from src.run_experiments import (  # noqa: E402
    DEFAULT_SEEDS, EXPERIMENTS, GTFS_FILE, NET_FILE, RESULTS_DIR, TOPO_FILE, _ci95, run_single,
)
from src.signals import CYCLE_S, PED_WALK_SPEED_MS, build_clean_cycle_phases  # noqa: E402

SLOW_SPEED_MS = 0.9
CYCLE_STEP_S = 5.0
EXP_IDS = ("EXP-00", "EXP-02")
S09_CROSSING_OSM_WAY = "754423611"  # The marked crossing of Av. Lauro Gomes
TABLE_SPEEDS_MS = [round(0.05 * k, 2) for k in range(8, 29)]  # 0.4 to 1.4 m/s
RUNS_CSV = RESULTS_DIR / "walking_speed_runs.csv"
SUMMARY_JSON = RESULTS_DIR / "walking_speed_summary.json"
WEB_DATA_JS = ROOT / "web" / "crossing-data.js"
METRICS = (
    "total_trips", "completed_main_cars", "completed_cross_cars", "completed_trolleys",
    "completed_mixed_buses", "completed_peds", "veh_hours_total", "veh_hours_car_nb",
    "veh_hours_car_sb", "veh_hours_cross", "veh_hours_abd_nb", "veh_hours_abd_sb",
    "veh_hours_mixed_bus", "person_hours_lost", "cross_max_queue_veh", "ped_mean_wait_s",
)
SAFETY = ("unfinished_measured", "uninserted_vehicles", "teleports", "collisions")


def load_topology(s09_mapped: bool = False) -> dict:
    """The corridor's signals. `s09_mapped` gives S09's longest crossing the length of its OpenStreetMap line."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    if s09_mapped:
        osm = ET.parse(OSM_FILE).getroot()
        nodes = {n.get("id"): (float(n.get("lon")), float(n.get("lat"))) for n in osm.iter("node")}
        way = next(w for w in osm.iter("way") if w.get("id") == S09_CROSSING_OSM_WAY)
        points = [nodes[nd.get("ref")] for nd in way.iter("nd")]
        lengths = topo["corridor_tls"][8]["crossing_lengths_m"]
        longest = max(lengths, key=lengths.get)
        lengths[longest] = round(sum(haversine_m(*a, *b) for a, b in zip(points, points[1:])), 1)
    return topo


def crossing_windows(tls: dict, phases: list[dict]) -> list[dict]:
    """
    Signal times of every crossing at one signal. Cross traffic starts with the first green, after
    the walk signal, of any movement that conflicts with the crossing.
    """
    foes: dict[int, set[int]] = {}
    for a, b in tls["foe_pairs"]:
        foes.setdefault(a, set()).add(b)
        foes.setdefault(b, set()).add(a)
    starts = [sum(p["duration"] for p in phases[:i]) for i in range(len(phases))]

    out = []
    for key, length in tls["crossing_lengths_m"].items():
        link = int(key)
        walk = [i for i, p in enumerate(phases) if p["state"][link] in "Gg"]
        after = [phases[(walk[-1] + 1 + i) % len(phases)] for i in range(len(phases))]
        clearance = after[0]["duration"] if after[0]["kind"] == "ped_clear" else 0.0
        until_cross = 0.0
        for p in after:
            if any(p["state"][f] in "Gg" for f in foes[link]):
                break
            until_cross += p["duration"]
        out.append({
            "link": link,
            "length_m": length,
            "walk_starts_s": round(starts[walk[0]], 1),
            "walk_s": round(sum(phases[i]["duration"] for i in walk), 1),
            "clearance_s": round(clearance, 1),
            "cross_traffic_after_walk_s": round(until_cross, 1),
        })
    return sorted(out, key=lambda c: c["link"])


def shortest_cycle_s(tls: dict, speed_ms: float) -> float:
    """Shortest cycle that keeps every minimum green, clearance, yellow and all-red at one signal."""
    phases = build_clean_cycle_phases(tls, target_cycle_s=1000.0, ped_walk_speed_ms=speed_ms)
    return round(sum(p["min_duration_s"] for p in phases), 1)


def shared_cycle_s(topo: dict, speed_ms: float) -> float:
    """Shortest cycle, in steps of 5 s, that fits every signal at one walking speed. They all share it."""
    needed = max(shortest_cycle_s(t, speed_ms) for t in topo["corridor_tls"] if t["is_active_signal"])
    return math.ceil(needed / CYCLE_STEP_S) * CYCLE_STEP_S


def signal_plans() -> dict[str, tuple[float, float]]:
    """Walking speed and cycle length of the three plans."""
    longer = max(CYCLE_S, shared_cycle_s(load_topology(), SLOW_SPEED_MS))
    return {
        "published": (PED_WALK_SPEED_MS, CYCLE_S),
        "longer_cycle": (PED_WALK_SPEED_MS, longer),
        "slower_pace": (SLOW_SPEED_MS, longer),
    }


def paired_cost(base: list[dict], slow: list[dict], buses: dict[str, int]) -> dict:
    """Seconds per person or vehicle under `base`, and the seed-by-seed change to `slow` with its 95% CI."""
    def car(r: dict) -> float:
        hours = sum(float(r[f"veh_hours_{k}"]) for k in ("car_nb", "car_sb", "cross"))
        return hours * 3600.0 / (int(r["completed_main_cars"]) + int(r["completed_cross_cars"]))

    def bus_passenger(occupancy: tuple[float, float]):
        weight = {"abd_nb": occupancy[0], "abd_sb": occupancy[1], "mixed": MIXED_BUS_OCCUPANCY}
        passengers = sum(weight[k] * buses[k] for k in weight)
        field = {"abd_nb": "veh_hours_abd_nb", "abd_sb": "veh_hours_abd_sb", "mixed": "veh_hours_mixed_bus"}
        return lambda r: sum(float(r[field[k]]) * weight[k] for k in weight) * 3600.0 / passengers

    measures = {
        "car": car,
        "bus_passenger": bus_passenger(ABD_OCCUPANCY_SENSITIVITY["mid"]),
        "bus_passenger_low_occupancy": bus_passenger(ABD_OCCUPANCY_SENSITIVITY["low"]),
        "bus_passenger_high_occupancy": bus_passenger(ABD_OCCUPANCY_SENSITIVITY["high"]),
        "pedestrian_wait": lambda r: float(r["ped_mean_wait_s"]),
    }
    base_by_seed = {int(r["seed"]): r for r in base}
    slow_by_seed = {int(r["seed"]): r for r in slow}
    if not base or set(base_by_seed) != set(slow_by_seed):
        raise ValueError("Every plan needs runs with the same seeds")
    out = {}
    for name, measure in measures.items():
        before = [measure(base_by_seed[s]) for s in sorted(base_by_seed)]
        change = [measure(slow_by_seed[s]) - measure(base_by_seed[s]) for s in sorted(base_by_seed)]
        out[name] = {
            # The page and the text round these to 1 decimal, so keep 3. _ci95 rounds to 2 decimals for
            # the published results, so it gets milliseconds here.
            "base_s": round(statistics.mean(before), 3),
            "change_s": round(statistics.mean(change), 3),
            "ci95_s": round(_ci95([1000.0 * c for c in change]) / 1000.0, 3),
            "change_pct": round(statistics.mean(change) / statistics.mean(before) * 100.0, 1),
        }
    return out


def cost_with_parts(
    published: list[dict], longer_cycle: list[dict], slower_pace: list[dict], buses: dict[str, int]
) -> dict:
    """The whole change from the published plan to the slower one, and the two parts that add up to it."""
    return {
        "total": paired_cost(published, slower_pace, buses),
        "longer_cycle": paired_cost(published, longer_cycle, buses),
        "longer_crossing_times": paired_cost(longer_cycle, slower_pace, buses),
    }


def _streets_crossed() -> dict[tuple[str, int], list[str]]:
    net = ET.parse(NET_FILE).getroot()
    edges = {e.get("id"): e for e in net.iter("edge")}
    out = {}
    for c in net.iter("connection"):
        crossing = edges.get(c.get("to"))
        if c.get("tl") and crossing is not None and crossing.get("function") == "crossing":
            names = [edges[e].get("name") for e in crossing.get("crossingEdges").split()]
            out[c.get("tl"), int(c.get("linkIndex"))] = list(dict.fromkeys(names))
    return out


def _job(args: tuple[str, str, float, float, int, int]) -> dict:
    s09, exp_id, speed, cycle, seed, port = args
    topo = load_topology(s09_mapped=s09 == "mapped")
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    published = next(e for e in EXPERIMENTS if e.exp_id == exp_id)
    spec = replace(
        published, exp_id=f"{exp_id}-walk{speed}-cycle{cycle:g}-{s09}", ped_walk_speed_ms=speed, cycle_s=cycle
    )
    m = run_single(spec, seed, topo, gtfs, port=port)
    return {
        "s09_crossing": s09, "exp_id": exp_id, "ped_walk_speed_ms": speed, "cycle_s": cycle, "seed": seed,
        **{k: m[k] for k in METRICS + SAFETY},
    }


def simulate(workers: int) -> None:
    plans = signal_plans().values()
    jobs = [(c, e, *p, s) for c in ("drawn", "mapped") for e in EXP_IDS for p in plans for s in DEFAULT_SEEDS]
    jobs = [(*job, 34100 + n) for n, job in enumerate(jobs)]
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for row in pool.map(_job, jobs):
            rows.append(row)
            print(f"{len(rows)}/{len(jobs)} S09 {row['s09_crossing']} {row['exp_id']} {row['ped_walk_speed_ms']} m/s "
                  f"{row['cycle_s']:g} s seed={row['seed']} veh_h={row['veh_hours_total']}", flush=True)
    with RUNS_CSV.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def build_summary() -> dict:
    topo = load_topology()
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    with RUNS_CSV.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    hour = [b for b in gtfs["weekday_peak_departures"] if 0 <= b["dep_offset_sec_from_0700"] < 3600]
    trunk = [b["direction"] for b in hour if b["route_short_name"] in ABD_TRUNK_ROUTES]
    buses = {"abd_nb": trunk.count("NB"), "abd_sb": trunk.count("SB"), "mixed": len(hour) - len(trunk)}

    plans = signal_plans()

    def runs(s09: str, exp_id: str, plan: tuple[float, float]) -> list[dict]:
        wanted = (s09, exp_id, *map(str, plan))
        return [r for r in rows if (r["s09_crossing"], r["exp_id"], r["ped_walk_speed_ms"], r["cycle_s"]) == wanted]

    def cost(s09: str) -> dict:
        return {e: cost_with_parts(*(runs(s09, e, p) for p in plans.values()), buses) for e in EXP_IDS}

    streets = _streets_crossed()
    crossings, shortest = [], {}
    for i, tls in enumerate(topo["corridor_tls"], 1):
        if not tls["is_active_signal"]:
            continue
        signal = f"S{i:02d}"
        shortest[signal] = [shortest_cycle_s(tls, v) for v in TABLE_SPEEDS_MS]
        for c in crossing_windows(tls, build_clean_cycle_phases(tls)):
            pace = c["length_m"] / c["cross_traffic_after_walk_s"]
            crossings.append({
                "signal": signal,
                "streets": streets[tls["tls_id"], c["link"]],
                **c,
                # Slowest pace, rounded up, that gets a last-moment starter across before cross traffic.
                "slowest_safe_pace_ms": math.ceil(pace * 100 - 1e-9) / 100,
            })

    s09_drawn, s09_mapped = topo["corridor_tls"][8], load_topology(s09_mapped=True)["corridor_tls"][8]

    return {
        "epistemic_label": "Demonstrated (Uncalibrated Simulation)",
        "cycle_s": CYCLE_S,
        "plan_speed_ms": PED_WALK_SPEED_MS,
        "slow_speed_ms": SLOW_SPEED_MS,
        "slow_cycle_s": plans["slower_pace"][1],
        "seeds": DEFAULT_SEEDS,
        "runs": len(rows),
        "runs_with_teleport": sum(int(r["teleports"]) > 0 for r in rows),
        "runs_with_collision": sum(int(r["collisions"]) > 0 for r in rows),
        "runs_with_unfinished_or_uninserted": sum(
            int(r["unfinished_measured"]) + int(r["uninserted_vehicles"]) > 0 for r in rows
        ),
        "cost": cost("drawn"),
        "shortest_cycle_s": {"speeds_ms": TABLE_SPEEDS_MS, **shortest},
        "s09_as_mapped": {
            "drawn_m": max(s09_drawn["crossing_lengths_m"].values()),
            "mapped_m": max(s09_mapped["crossing_lengths_m"].values()),
            "cost": cost("mapped"),
            "shortest_cycle_s": [shortest_cycle_s(s09_mapped, v) for v in TABLE_SPEEDS_MS],
        },
        "crossings": crossings,
    }


def web_payload(summary: dict) -> str:
    return (
        "// Auto-generated from results/walking_speed_summary.json by scripts/walking_speed.py\n"
        f"window.CROSSING_DATA = {json.dumps(summary, indent=2, ensure_ascii=False)};\n"
    )


def main() -> int:
    args = sys.argv[1:]
    if "--summary" not in args:
        workers = int(args[args.index("--workers") + 1]) if "--workers" in args else 10
        simulate(min(workers, os.cpu_count() or 1))
    summary = build_summary()
    SUMMARY_JSON.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    WEB_DATA_JS.write_text(web_payload(summary), encoding="utf-8")
    print(json.dumps({"cost": summary["cost"], "s09_as_mapped": summary["s09_as_mapped"]["cost"]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
