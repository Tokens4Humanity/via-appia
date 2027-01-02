"""Tests for the Parada Metropolitana Paraíso bus-stop crosswalk timing study."""
from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.bus_stop_crossing import (  # noqa: E402
    DEFAULT_SEEDS,
    EXP_IDS,
    RUNS_CSV,
    SHIFTS_S,
    STOPS_CSV,
    SUMMARY_JSON,
    TIMING_SVG,
    WEB_DATA_JS,
    _circular_bus_profile,
    base_offsets,
    busway_extra_signal_window,
    evaluate_boarding_for_seed,
    measure_paraiso_geometry,
    platform_arrival_time,
    run_sumo_with_stop_log,
    shifted_offsets,
    signal_wait_s,
    web_payload,
)
from src.signals import CYCLE_S  # noqa: E402

TOPO_FILE = ROOT / "data" / "processed" / "corridor_topology.json"
GTFS_FILE = ROOT / "data" / "processed" / "artesp_corridor_buses.json"


def test_signal_wait_allows_only_steady_walk_and_wraps_cycle():
    # With a 150 s cycle, 30 s offset, and [90, 130) steady walk window, riders may legally step off during [120, 160) modulo 150.
    assert signal_wait_s(120.0, 150.0, 30.0, 90.0, 40.0) == pytest.approx(0.0)
    assert signal_wait_s(159.5, 150.0, 30.0, 90.0, 40.0) == pytest.approx(0.0)
    # Exactly at the start of flashing red (rel=130): cannot step off legally; wait 110 s.
    assert signal_wait_s(160.0, 150.0, 30.0, 90.0, 40.0) == pytest.approx(110.0)
    # Arriving at rel=50 (t=80): wait 40 s until rel=90.
    assert signal_wait_s(80.0, 150.0, 30.0, 90.0, 40.0) == pytest.approx(40.0)


def test_platform_arrival_two_signal_route_chains_waits():
    specs = {
        "S1": {"cycle_s": 150.0, "offset_s": 0.0, "walk_start_s": 100.0, "walk_s": 15.0},
        "S2": {"cycle_s": 90.0, "offset_s": 0.0, "walk_start_s": 80.0, "walk_s": 5.0},
    }
    segs = [
        {"kind": "cross", "signal": "S1", "length_m": 10.0},
        {"kind": "walk", "length_m": 10.0},
        {"kind": "cross", "signal": "S2", "length_m": 10.0},
        {"kind": "walk", "length_m": 20.0},
    ]
    # Start at t=90, speed=1.0 m/s:
    # S1 waits 10 s (to 100), crosses 10 s (110), walks 10 s (120).
    # At t=120, S2 rel = 30 -> waits 50 s (to 170), crosses 10 s (180), walks 20 s (200).
    t_plat, wait = platform_arrival_time(90.0, 1.0, segs, specs)
    assert wait == pytest.approx(60.0)
    assert t_plat == pytest.approx(200.0)


def test_shifted_offsets_moves_only_s04_and_preserves_other_signals():
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    s04_id = topo["corridor_tls"][3]["tls_id"]
    for exp_id in EXP_IDS:
        base = base_offsets(topo, exp_id)
        for sh in (-30, -45, -75):
            moved = shifted_offsets(topo, exp_id, sh)
            assert set(moved.keys()) == set(base.keys())
            for tid in base:
                if tid == s04_id:
                    assert moved[tid] == pytest.approx((base[tid] + sh) % CYCLE_S)
                else:
                    assert moved[tid] == pytest.approx(base[tid])


def test_paraiso_geometry_and_busway_clearance_match_osm_and_sumo():
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    gtfs = json.loads(GTFS_FILE.read_text(encoding="utf-8"))
    geom = measure_paraiso_geometry(topo, gtfs)
    routes = geom["routes"]
    # West curb must be legally shorter than East sidewalk opposite shelter, with 2 crossings vs 1.
    assert routes["nb_west_curb"]["total_m"] < routes["nb_east_opposite"]["total_m"] - 20.0
    assert sum(1 for s in routes["nb_west_curb"]["segments"] if s["kind"] == "cross") == 2
    assert sum(1 for s in routes["nb_east_curb"]["segments"] if s["kind"] == "cross") == 1
    assert sum(1 for s in routes["nb_east_opposite"]["segments"] if s["kind"] == "cross") == 1
    # S04 keeps its clean 46.6 s walk and 6.0 s flashing-red clearance; 6848385285 has 5.0 s walk + 5.0 s all-red.
    assert geom["signals"]["S04"]["walk_s"] == pytest.approx(46.6)
    assert geom["signals"]["S04"]["clearance_s"] == pytest.approx(6.0)
    abd = busway_extra_signal_window()
    assert abd["cycle_s"] == pytest.approx(90.0)
    assert abd["walk_s"] == pytest.approx(5.0)
    assert abd["clearance_s"] == pytest.approx(5.0)
    assert abd["clearance_kind"] == "all_red"


def test_boarding_catches_earlier_bus_in_corridor_and_single_bus_modes():
    # Rider targets bus b2 (route 285, dep=300), leaves at t_start=180 (lead=120), reaches platform at t_plat=210.
    # Another trunk bus b1 (route 286, arr=215, dep=235) arrives before b2 (arr=280, dep=300).
    # Even when b2 is caught (not missed), mean_min_any must reflect boarding b1 at t=215 (35 s = 0.583 min),
    # not waiting for b2 at t=280 (100 s = 1.667 min).
    buses = [
        {"vehicle_id": "b1", "route": "286", "arr_s": 215.0, "dep_s": 235.0},
        {"vehicle_id": "b2", "route": "285", "arr_s": 280.0, "dep_s": 300.0},
        {"vehicle_id": "b3", "route": "285", "arr_s": 500.0, "dep_s": 520.0},
    ]
    segs = [{"kind": "walk", "length_m": 30.0}]
    for mode in ("corridor", "single_bus"):
        res = evaluate_boarding_for_seed(
            buses,
            buses,
            segs,
            {},
            speeds_ms=(1.0,),
            lead_times_s=(120,),
            lateness_values_s=(0,),
            lateness_mode=mode,
        )
        assert res["target_buses"] == 1
        assert res["overall"]["missed_pct"] == pytest.approx(0.0)
        assert res["overall"]["mean_min_same"] == pytest.approx((280.0 - 180.0) / 60.0, abs=1e-3)
        assert res["overall"]["mean_min_any"] == pytest.approx((215.0 - 180.0) / 60.0, abs=1e-3)


def test_circular_bus_profile_never_collapses_dwell_on_wraparound():
    # Buses arriving at t=140 and departing at t=162 (wrapped to 12 mod 150) must retain 22 s dwell.
    stops = [{"arr_s": 140.0 + 150.0 * k, "dep_s": 162.0 + 150.0 * k} for k in range(10)]
    prof = _circular_bus_profile(stops, s04_offset_s=0.0, s04_walk_start_s=91.4)
    assert prof["median_dwell_s"] == pytest.approx(22.0)
    assert prof["peak_arr_rel_s04"] == pytest.approx(140.0, abs=0.5)
    assert prof["peak_dep_rel_s04"] == pytest.approx(12.0, abs=0.5)
    assert len(prof["stopped_pct_5s"]) == 30
    assert all(0.0 <= p <= 100.0 for p in prof["stopped_pct_5s"])


def test_live_sumo_run_logs_paraiso_stops_and_is_safe():
    metrics, stops = run_sumo_with_stop_log("EXP-02", -75, seed=42)
    assert metrics["collisions"] == 0
    assert metrics["teleports"] == 0
    assert metrics["unfinished_measured"] == 0
    assert metrics["uninserted_vehicles"] == 0
    nb = [s for s in stops if s["direction"] == "NB"]
    sb = [s for s in stops if s["direction"] == "SB"]
    assert len(nb) == 42
    assert len(sb) == 44
    assert all(s["dep_s"] > s["arr_s"] for s in stops)


def test_committed_runs_repeat_baseline_and_outputs_stay_in_sync():
    assert RUNS_CSV.exists() and STOPS_CSV.exists() and SUMMARY_JSON.exists()
    assert TIMING_SVG.exists() and WEB_DATA_JS.exists()

    with RUNS_CSV.open(encoding="utf-8") as f:
        new_rows = list(csv.DictReader(f))
    assert len(new_rows) == len(EXP_IDS) * len(SHIFTS_S) * len(DEFAULT_SEEDS)
    assert all(int(r["collisions"]) == 0 for r in new_rows)
    assert all(int(r["teleports"]) == 0 for r in new_rows)
    assert all(int(r["unfinished_measured"]) == 0 for r in new_rows)
    assert all(int(r["uninserted_vehicles"]) == 0 for r in new_rows)

    # Every shift=0 run must match committed results/runs.csv bit-for-bit on shared metrics.
    with (ROOT / "results" / "runs.csv").open(encoding="utf-8") as f:
        orig_by_key = {(r["exp_id"], int(r["seed"])): r for r in csv.DictReader(f)}
    for r in new_rows:
        if int(r["s04_shift_s"]) != 0:
            continue
        old = orig_by_key[(r["exp_id"], int(r["seed"]))]
        for k, v in r.items():
            if k in old and k != "exp_id":
                assert float(v) == pytest.approx(float(old[k]), abs=1e-6), f"mismatch on {r['exp_id']} seed={r['seed']} {k}"

    summary = json.loads(SUMMARY_JSON.read_text(encoding="utf-8"))
    assert summary["runs"] == 160
    assert summary["runs_with_collision"] == 0
    assert summary["runs_with_teleport"] == 0
    assert summary["runs_with_unfinished_or_uninserted"] == 0
    # Verify C2 (SB spillover tracked), C3 (true dwell >= 16 s), C5 (9-offset busway sweep), M4 (slim web JS).
    for exp_id in EXP_IDS:
        p = summary["plans"][exp_id]
        assert p["bus_phase_profile"]["NB"]["median_dwell_s"] >= 16.0
        assert len(p["bus_phase_profile"]["NB"]["stopped_pct_5s"]) == 30
        sw = p["busway_offset_sweep_nb_west"]
        assert len(sw["by_offset"]) == 9
        w0 = p["shifts"]["0"]["routes"]["nb_west_curb"]["overall"]["missed_pct"]
        assert sw["min_missed_pct"] <= w0 <= sw["max_missed_pct"]
        assert "sb_east_curb" in p["shifts"]["-45"]["paired_boarding_vs_current"]
    assert WEB_DATA_JS.stat().st_size < 120_000
    assert WEB_DATA_JS.read_text(encoding="utf-8") == web_payload(summary)
