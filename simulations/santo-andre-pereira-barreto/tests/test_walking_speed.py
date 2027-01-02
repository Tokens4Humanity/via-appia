"""
Tests for the walking speed behind the crossing times (scripts/walking_speed.py).

Expected values are worked out by hand on a small made-up junction, so they do not depend on the
road network. One live SUMO run then checks the signal times on the real network.

Run via: uv run pytest -q
"""
from __future__ import annotations

import csv
import json
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path

import pytest
import traci

from scripts import walking_speed
from scripts.walking_speed import (
    CYCLE_S,
    RUNS_CSV,
    SUMMARY_JSON,
    WEB_DATA_JS,
    build_summary,
    cost_with_parts,
    crossing_windows,
    load_topology,
    paired_cost,
    shared_cycle_s,
    shortest_cycle_s,
    web_payload,
)
from src import run_experiments
from src.signals import build_clean_cycle_phases, build_tls_additional_file

ROOT = Path(__file__).resolve().parent.parent
NET_FILE = ROOT / "net" / "pereira_barreto.net.xml"
TOPO_FILE = ROOT / "data" / "processed" / "corridor_topology.json"

# Links 0 and 1 are the avenue, link 2 is a side street and link 3 is a 9 m crossing of the avenue.
# The avenue takes ceil((30 + 4.5) / 11) = 4 s of all-red and the side street the 3 s minimum.
JUNCTION = {
    "tls_id": "made_up",
    "num_links": 4,
    "is_active_signal": True,
    "foe_pairs": [[0, 2], [1, 2], [0, 3], [1, 3]],
    "nb_thru_links": [0],
    "sb_thru_links": [1],
    "main_veh_links": [0, 1],
    "ped_links": [3],
    "crossing_lengths_m": {"3": 9.0},
    "via_lengths_m": {"0": 30.0, "1": 30.0, "2": 20.0},
}


def test_clearance_follows_the_walking_speed():
    # 9 m take 8.2 s at 1.1 m/s, 10 s at 0.9 m/s and 12 s at 0.75 m/s.
    for speed, clearance in ((1.1, 9.0), (0.9, 10.0), (0.75, 12.0)):
        phases = build_clean_cycle_phases(JUNCTION, target_cycle_s=58.0, ped_walk_speed_ms=speed)
        assert [p["duration"] for p in phases if p["kind"] == "ped_clear"] == [clearance]
        assert sum(p["duration"] for p in phases) == pytest.approx(58.0)


def test_shortest_cycle_and_a_cycle_that_is_too_short():
    # Avenue: 10 s green + 3 s yellow + 4 s all-red. Side street with the crossing: 6 s walk +
    # clearance + 3 s yellow + 3 s all-red. That is 29 s plus the clearance.
    assert shortest_cycle_s(JUNCTION, 1.1) == 38.0
    assert shortest_cycle_s(JUNCTION, 0.9) == 39.0
    assert shortest_cycle_s(JUNCTION, 0.5) == 47.0

    build_clean_cycle_phases(JUNCTION, target_cycle_s=39.0, ped_walk_speed_ms=0.9)
    with pytest.raises(ValueError, match="too short"):
        build_clean_cycle_phases(JUNCTION, target_cycle_s=38.0, ped_walk_speed_ms=0.9)


def test_shared_cycle_is_the_shortest_5_s_step_that_fits_every_signal():
    # The junction needs 38 s at 1.1 m/s, 40 s at 0.85 m/s and 47 s at 0.5 m/s.
    made_up = {"corridor_tls": [JUNCTION]}
    assert [shared_cycle_s(made_up, v) for v in (1.1, 0.85, 0.5)] == [40.0, 40.0, 50.0]

    signals = [t for t in load_topology()["corridor_tls"] if t["is_active_signal"]]
    cycle = shared_cycle_s(load_topology(), 0.9)
    for tls in signals:
        build_clean_cycle_phases(tls, target_cycle_s=cycle, ped_walk_speed_ms=0.9)
    with pytest.raises(ValueError, match="too short"):
        for tls in signals:
            build_clean_cycle_phases(tls, target_cycle_s=cycle - 5, ped_walk_speed_ms=0.9)


@pytest.mark.parametrize(("cycle", "direction", "offset"), [
    (150.0, "NB", 3.0), (155.0, "NB", 153.0), (306.0, "NB", 153.0), (306.0, "BOTH", 153.0),
])
def test_green_wave_offsets_use_the_cycle_of_the_plan(tmp_path, cycle, direction, offset):
    # 1,700 m at 40 km/h take 153 s. In a 306 s cycle that is half a cycle, so the same offset
    # suits both directions.
    common = {"label": "made up", "main_incoming_lanes": [], "main_outgoing_lanes": []}
    topo = {"corridor_tls": [
        {**JUNCTION, **common, "tls_id": "north", "cum_dist_m": 0.0},
        {**JUNCTION, **common, "tls_id": "south", "cum_dist_m": 1700.0},
    ]}
    wave = {"green_wave_speed_kmh": 40.0, "wave_direction": direction}
    build_tls_additional_file(topo, tmp_path / "wave.xml", "wave", **wave, cycle_s=cycle)
    plans = {p.get("id"): p for p in ET.parse(tmp_path / "wave.xml").getroot()}
    assert float(plans["north"].get("offset")) == offset
    assert float(plans["south"].get("offset")) == 0.0
    for plan in plans.values():
        assert sum(float(p.get("duration")) for p in plan) == pytest.approx(cycle)

    given = {"north": cycle + 2, "south": cycle - 1}
    build_tls_additional_file(topo, tmp_path / "given.xml", "given", offsets_s=given, cycle_s=cycle)
    offsets = [float(p.get("offset")) for p in ET.parse(tmp_path / "given.xml").getroot()]
    assert offsets == [2.0, cycle - 1]


def test_cross_traffic_waits_for_the_clearance_the_yellow_and_the_all_red():
    # 58 s cycle: 13 s of yellow and all-red leave 45 s of green. The minimums take 10 + 15 s and
    # the avenue gets 65% of the 20 s left, so its green is 23 s and the walk signal starts at 30 s.
    phases = build_clean_cycle_phases(JUNCTION, target_cycle_s=58.0)
    (crossing,) = crossing_windows(JUNCTION, phases)
    assert crossing["length_m"] == 9.0
    assert crossing["walk_starts_s"] == 30.0
    assert crossing["walk_s"] == 13.0
    assert crossing["clearance_s"] == 9.0
    assert crossing["cross_traffic_after_walk_s"] == 15.0


def row(seed: int, car_hours: float, wait: float) -> dict:
    """One made-up run with 1,800 cars, so one car-hour is 2 s per car."""
    return {
        "seed": str(seed), "completed_main_cars": "1000", "completed_cross_cars": "800",
        "veh_hours_car_nb": str(car_hours - 30), "veh_hours_car_sb": "20", "veh_hours_cross": "10",
        "veh_hours_abd_nb": "2", "veh_hours_abd_sb": "4", "veh_hours_mixed_bus": "1",
        "ped_mean_wait_s": str(wait),
    }


def test_cost_is_paired_by_seed_and_weighted_by_passengers():
    base = [row(1, 100, 60), row(2, 101, 60), row(3, 102, 60)]
    slow = [row(3, 116, 61), row(1, 110, 61), row(2, 113, 61)]
    cost = paired_cost(base, slow, {"abd_nb": 40, "abd_sb": 40, "mixed": 10})

    # The three seeds have the same number of cars, and each car loses 20, 24 or 28 s. The mean of
    # these losses is 24 s and their standard deviation is 4 s, so the interval must be
    # 4.303 * 4 / sqrt(3). The function keeps three decimals because the page rounds it again.
    assert cost["car"]["base_s"] == 202.0
    assert cost["car"]["change_s"] == 24.0
    assert cost["car"]["ci95_s"] == 9.937
    # Mid occupancy: 2 h * 70 + 4 h * 40 + 1 h * 35 = 335 h over 4,750 passengers.
    assert cost["bus_passenger"]["base_s"] == pytest.approx(335 * 3600 / 4750, abs=0.05)
    assert cost["bus_passenger"]["change_s"] == 0.0
    assert cost["pedestrian_wait"]["change_s"] == 1.0


def test_total_cost_is_the_longer_cycle_plus_the_longer_crossing_times():
    buses = {"abd_nb": 40, "abd_sb": 40, "mixed": 10}
    published = [row(1, 100, 60), row(2, 101, 60), row(3, 102, 60)]
    longer_cycle = [row(2, 100, 63), row(3, 98, 62), row(1, 97, 61)]
    slower_pace = [row(3, 116, 61), row(1, 110, 61), row(2, 113, 61)]
    cost = cost_with_parts(published, longer_cycle, slower_pace, buses)

    # Seconds per car, seeds 1 to 3: 200, 202, 204, then 194, 200, 196, then 220, 226, 232.
    # The longer cycle changes them by -6, -2 and -8 s, the crossing times by 26, 26 and 36 s.
    assert cost["total"]["car"]["change_s"] == 24.0
    assert cost["longer_cycle"]["car"]["change_s"] == pytest.approx(-16 / 3, abs=0.0005)
    assert cost["longer_crossing_times"]["car"]["change_s"] == pytest.approx(88 / 3, abs=0.0005)
    # Deviations of 3.055 and 5.774 s, times 4.303 / sqrt(3).
    assert cost["longer_cycle"]["car"]["ci95_s"] == pytest.approx(7.59, abs=0.01)
    assert cost["longer_crossing_times"]["car"]["ci95_s"] == pytest.approx(14.34, abs=0.01)
    waits = [cost[k]["pedestrian_wait"]["change_s"] for k in ("total", "longer_cycle", "longer_crossing_times")]
    assert waits == [1.0, 2.0, -1.0]

    for broken in ((published[:2], longer_cycle, slower_pace), (published, longer_cycle[:2], slower_pace),
                   (published, longer_cycle, slower_pace[:2]), ([], [], [])):
        with pytest.raises(ValueError, match="same seeds"):
            cost_with_parts(*broken, buses)


def test_s09_can_use_the_crossing_length_on_the_map():
    # OpenStreetMap way 754423611 has two pieces of about 5.9 m and 8.3 m. The simulated network
    # draws the same crossing 32.4 m long. At 1.1 m/s that is 13 s of clearance instead of 30 s.
    drawn, mapped = load_topology()["corridor_tls"], load_topology(s09_mapped=True)["corridor_tls"]
    changed = [
        (i, before, after)
        for i, (a, b) in enumerate(zip(drawn, mapped), 1)
        for before, after in zip(a["crossing_lengths_m"].values(), b["crossing_lengths_m"].values())
        if before != after
    ]
    assert changed == [(9, 32.4, pytest.approx(14.2, abs=0.1))]
    assert shortest_cycle_s(drawn[8], 1.1) - shortest_cycle_s(mapped[8], 1.1) == 30 - 13
    assert shortest_cycle_s(drawn[8], 0.9) - shortest_cycle_s(mapped[8], 0.9) == 36 - 16


def test_published_runs_repeat_and_nothing_is_out_of_date():
    """
    The runs of the published plan on the network as drawn must equal results/runs.csv, and the
    summary and the page must match the runs.
    """
    with (ROOT / "results" / "runs.csv").open(encoding="utf-8") as f:
        published = {(r["exp_id"], r["seed"]): r for r in csv.DictReader(f)}
    with RUNS_CSV.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    seeds: dict[tuple, set[str]] = {}
    for r in rows:
        plan = r["s09_crossing"], r["exp_id"], r["ped_walk_speed_ms"], r["cycle_s"]
        seeds.setdefault(plan, set()).add(r["seed"])
    plans = {("1.1", "150.0"), ("1.1", "155.0"), ("0.9", "155.0")}
    assert set(seeds) == {(c, e, *p) for c in ("drawn", "mapped") for e in ("EXP-00", "EXP-02") for p in plans}
    assert all(s == {str(n) for n in range(42, 62)} for s in seeds.values()) and len(rows) == 240

    for r in rows:
        if (r["s09_crossing"], r["ped_walk_speed_ms"], r["cycle_s"]) != ("drawn", "1.1", "150.0"):
            continue
        old = published[r["exp_id"], r["seed"]]
        assert {k: v for k, v in r.items() if k in old} == {k: old[k] for k in r if k in old}

    hint = "Run scripts/walking_speed.py again: the network, the plans or the runs changed"
    summary = json.loads(SUMMARY_JSON.read_text(encoding="utf-8"))
    assert summary == json.loads(json.dumps(build_summary())), hint
    assert WEB_DATA_JS.read_text(encoding="utf-8") == web_payload(summary), hint
    for costs in (summary["cost"], summary["s09_as_mapped"]["cost"]):
        for cost in costs.values():
            for who, total in cost["total"].items():
                parts = [cost[k][who]["change_s"] for k in ("longer_cycle", "longer_crossing_times")]
                assert total["change_s"] == pytest.approx(sum(parts), abs=0.0016)


def assert_cycle(plans: ET.Element, cycle: float) -> None:
    for plan in plans:
        assert sum(float(p.get("duration")) for p in plan) == pytest.approx(cycle), plan.get("id")


def flashing_red_s(plans: ET.Element, tls: dict) -> str:
    """Flashing red of the longest crossing at one signal, as written in the plan SUMO reads."""
    link = int(max(tls["crossing_lengths_m"], key=tls["crossing_lengths_m"].get))
    phases = plans.findall(f"tlLogic[@id='{tls['tls_id']}']/phase")
    after = max(i for i, p in enumerate(phases) if p.get("state")[link] == "G") + 1
    assert phases[after].get("state")[link] == "r"
    return phases[after].get("duration")


@pytest.mark.parametrize(("asked", "cycle", "flashing_red"), [
    ({}, 150.0, "13.0"),
    ({"ped_walk_speed_ms": 1.0}, 150.0, "14.0"),
    ({"cycle_s": 155.0}, 155.0, "13.0"),
    ({"ped_walk_speed_ms": 0.9, "cycle_s": 155.0}, 155.0, "16.0"),
])
def test_a_run_gives_sumo_the_plan_it_asks_for(tmp_path, monkeypatch, asked, cycle, flashing_red):
    # S07 has one crossing, 13.6 m long: 12.4 s at 1.1 m/s, 13.6 s at 1.0 m/s and 15.1 s at 0.9 m/s.
    monkeypatch.setattr(run_experiments, "RAW_RUNS_DIR", tmp_path)
    monkeypatch.setattr(run_experiments, "SIM_END_S", 1)
    topo = load_topology()
    gtfs = json.loads(run_experiments.GTFS_FILE.read_text(encoding="utf-8"))
    spec = replace(run_experiments.EXPERIMENTS[0], **asked)
    run_experiments.run_single(spec, 42, topo, gtfs)

    plans = ET.parse(tmp_path / "EXP-00_seed42" / "tls.add.xml").getroot()
    assert len(plans) == len(topo["corridor_tls"])
    assert_cycle(plans, cycle)
    assert flashing_red_s(plans, topo["corridor_tls"][6]) == flashing_red


@pytest.mark.parametrize(("job", "cycle", "s07_red", "s09_red", "green_wave"), [
    (("drawn", "EXP-02", 1.1, 155.0), 155.0, "13.0", "30.0", True),
    (("mapped", "EXP-00", 0.9, 155.0), 155.0, "16.0", "16.0", False),
])
def test_a_job_simulates_the_plan_its_row_names(tmp_path, monkeypatch, job, cycle, s07_red, s09_red, green_wave):
    # The long crossing at S09 takes 32.4 m / 1.1 m/s = 29.5 s as drawn and 14.2 m / 0.9 m/s = 15.8 s
    # on the map. Without a green wave every signal starts at 0 s.
    monkeypatch.setattr(run_experiments, "RAW_RUNS_DIR", tmp_path)
    monkeypatch.setattr(run_experiments, "SIM_END_S", 1)
    row = walking_speed._job((*job, 43, None))
    named = [row[k] for k in ("s09_crossing", "exp_id", "ped_walk_speed_ms", "cycle_s", "seed")]
    assert named == [*job, 43]

    (plan_file,) = tmp_path.glob("*_seed43/tls.add.xml")
    plans = ET.parse(plan_file).getroot()
    signals = load_topology()["corridor_tls"]
    assert_cycle(plans, cycle)
    assert flashing_red_s(plans, signals[6]) == s07_red
    assert flashing_red_s(plans, signals[8]) == s09_red
    assert any(float(p.get("offset")) > 0 for p in plans) == green_wave


@pytest.mark.parametrize(("speed", "cycle"), [(1.1, CYCLE_S), (0.9, 155.0)])
def test_signal_times_in_live_sumo(tmp_path, speed, cycle):
    """
    In SUMO, every signal must repeat after one cycle, and every crossing's cross traffic must
    start when crossing_windows says it does.
    """
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    plan = tmp_path / "plan.add.xml"
    build_tls_additional_file(topo, plan, "walk", ped_walk_speed_ms=speed, cycle_s=cycle)
    end = int(cycle * 2)
    traci.start([
        "sumo", "--net-file", str(NET_FILE), "--additional-files", str(plan), "--end", str(end),
        "--no-step-log", "true", "--no-warnings", "true",
    ])
    states: dict[str, list[str]] = {t["tls_id"]: [] for t in topo["corridor_tls"] if t["ped_links"]}
    try:
        for _ in range(end - 1):
            traci.simulationStep()
            for tid, seen in states.items():
                seen.append(traci.trafficlight.getRedYellowGreenState(tid))
    finally:
        traci.close()

    checked = 0
    for tls in topo["corridor_tls"]:
        if not tls["ped_links"]:
            continue
        seen = states[tls["tls_id"]]
        assert seen[int(cycle):] == seen[:len(seen) - int(cycle)]
        for c in crossing_windows(tls, build_clean_cycle_phases(tls, cycle, ped_walk_speed_ms=speed)):
            link = c["link"]
            foes = {a + b - link for a, b in tls["foe_pairs"] if link in (a, b)}
            starts = next(i for i in range(1, end) if seen[i - 1][link] == "r" and seen[i][link] == "G")
            ends = next(i for i in range(starts, end) if seen[i][link] == "r")
            cross = next(i for i in range(ends, end) if any(seen[i][f] == "G" for f in foes))
            assert ends - starts == pytest.approx(c["walk_s"], abs=1)
            assert cross - ends == pytest.approx(c["cross_traffic_after_walk_s"], abs=1)
            checked += 1
    assert checked == sum(len(t["crossing_lengths_m"]) for t in topo["corridor_tls"])
