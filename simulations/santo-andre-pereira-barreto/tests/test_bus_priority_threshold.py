"""Tests for the bus-occupancy transit signal priority threshold study (#7)."""
from __future__ import annotations

import csv
import json
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from scripts.bus_priority_threshold import (  # noqa: E402
    BREAKEVEN_SVG,
    DEFAULT_SEEDS,
    NET_FILE,
    REPORT_MD,
    RUNS_CSV,
    SCENARIO_BY_ID,
    SCENARIOS,
    SUMMARY_JSON,
    TRIGGERS_JSON,
    WEB_DATA_JS,
    _load_net_edge_metadata,
    _spine_edge_set,
    build_ped_approach_models,
    build_summary,
    build_upstream_cross_detectors,
    ci95_raw,
    draw_breakeven_svg,
    evaluate_person_weighted_decision,
    kinematic_eta_s,
    link_stays_green_after_stage0,
    person_minutes_components,
    render_report_tables,
    run_priority_simulation,
    web_payload,
)
from src.run_experiments import TOPO_FILE  # noqa: E402
from src.signals import build_tls_additional_file  # noqa: E402


def test_upstream_cross_detectors_extend_reach_without_spine_leakage():
    """Upstream cross-approach chains extend past short stop edges without capturing spine/busway lanes."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    spine = _spine_edge_set(topo)
    assert len(spine) > 40
    edge_lengths, edge_lanes = _load_net_edge_metadata()

    net_root = ET.parse(NET_FILE).getroot()
    tls_stop_lanes: dict[str, set[str]] = {}
    for conn in net_root.findall("connection"):
        tid = conn.attrib.get("tl")
        frm = conn.attrib.get("from", "")
        fln = conn.attrib.get("fromLane", "")
        if tid and frm and not frm.startswith(":") and frm not in spine:
            ln = f"{frm}_{fln}"
            if ln in edge_lanes.get(frm, ()):
                tls_stop_lanes.setdefault(tid, set()).add(ln)

    tls_by_short = {f"S{i:02d}": t for i, t in enumerate(topo["corridor_tls"], 1)}
    for short in ("S01", "S05", "S07"):
        tid = tls_by_short[short]["tls_id"]
        stop_lanes = sorted(tls_stop_lanes.get(tid, set()))
        assert stop_lanes, f"No non-spine stop lanes found for {short} ({tid})"
        dets, reach = build_upstream_cross_detectors(
            topo, tid, stop_lanes, spine, edge_lengths, edge_lanes
        )
        assert reach > 60.0, f"{short} upstream cross reach too short: {reach:.1f} m"
        for ln, _ in dets:
            ed = ln.rsplit("_", 1)[0]
            assert ed not in spine, f"Spine/busway edge {ed} leaked into {short} cross detector"


def test_ped_approach_models_exclude_exit_side_and_capture_spawn_to_curb():
    """Walking-graph approach models strictly exclude exit sidewalks/walkingareas and match departPos=0."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    tls_by_short = {f"S{i:02d}": t["tls_id"] for i, t in enumerate(topo["corridor_tls"], 1)}
    models = build_ped_approach_models(topo)

    s03_m = models[(tls_by_short["S03"], "115683536#0", "-115683536#0", ":cluster_1306212499_1668154939_6848371884_c3")]
    assert 1.5 <= s03_m["spawn_dist_m"] <= 3.5
    assert "-115683536#0" not in s03_m["approach_edges"]
    assert ":cluster_1306212499_1668154939_6848371884_w1" not in s03_m["approach_edges"]

    s06_m = models[(tls_by_short["S06"], "721646866#7", "154416243", ":cluster_1306389042_1669529780_2070948047_6919302896_#2more_c0")]
    assert 1.5 <= s06_m["spawn_dist_m"] <= 3.5

    s08_m = models[(tls_by_short["S08"], "-1196676694", "720154502#1", ":6814331741_c0")]
    assert 18.0 <= s08_m["spawn_dist_m"] <= 24.0
    assert "720154502#1" not in s08_m["approach_edges"]


def test_overlap_detection_distinguishes_internal_flush_and_kinematic_eta_scales_smoothly():
    """S08 3s internal_flush exits turn yellow after flush (not overlap), while overlap links stay green."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    s08_tid = [t["tls_id"] for i, t in enumerate(topo["corridor_tls"], 1) if i == 8][0]
    with tempfile.TemporaryDirectory() as td:
        tls_meta = build_tls_additional_file(
            topo, Path(td) / "t.tls.xml", program_id="exp_04",
            main_delta_s=0.0, green_wave_speed_kmh=40.0, wave_direction="NB",
        )
    s08_phases = tls_meta[s08_tid]["phases"]
    assert link_stays_green_after_stage0(s08_phases, 0, 0) is False
    assert link_stays_green_after_stage0(s08_phases, 0, 1) is True
    assert 10.0 < kinematic_eta_s(98.56, 2.0) < 13.5


def test_empty_or_ineligible_bus_is_always_denied_by_person_weighted_rule():
    for kind in ("extend", "early"):
        grant, gain, cost, be = evaluate_person_weighted_decision(
            action_kind=kind,
            action_sec=8.0,
            bus_gain_psec=0.0,
            total_bus_save_s_per_pax=8.0 if kind == "early" else 85.0,
            cycle_s=150.0,
            cross_green_total_s=40.0,
            lc_veh_green_s=20.0,
            lc_ped_walk_s=20.0,
            conflict_halt_veh=0,
            conflict_total_veh=0,
            cutoff_cross_veh=0,
            ped_conflict_count=0,
        )
        assert grant is False
        assert gain == pytest.approx(0.0)
        assert cost == pytest.approx(0.0)
        assert be == pytest.approx(0.0)

        g2, _, _, be2 = evaluate_person_weighted_decision(
            action_kind=kind,
            action_sec=8.0,
            bus_gain_psec=0.0,
            total_bus_save_s_per_pax=0.0,
            cycle_s=150.0,
            cross_green_total_s=40.0,
            lc_veh_green_s=20.0,
            lc_ped_walk_s=20.0,
            conflict_halt_veh=2,
            conflict_total_veh=2,
            cutoff_cross_veh=1,
            ped_conflict_count=0,
        )
        assert g2 is False
        assert be2 is None


def test_extend_includes_ped_repayment_and_early_ignores_other_red_cross_halts():
    """Extend repayment charges cross-phase ped cut-offs; early trim only charges last_cross cut-offs."""
    g_ext, _, c_ext_no_ped, be_ext = evaluate_person_weighted_decision(
        action_kind="extend",
        action_sec=8.0,
        bus_gain_psec=10.0 * 85.0,
        total_bus_save_s_per_pax=85.0,
        cycle_s=150.0,
        cross_green_total_s=40.0,
        lc_veh_green_s=20.0,
        lc_ped_walk_s=20.0,
        conflict_halt_veh=1,
        conflict_total_veh=1,
        cutoff_cross_veh=0,
        ped_conflict_count=0,
        ped_arrival_rate_cross_s=0.0,
    )
    _, _, c_ext_with_ped, _ = evaluate_person_weighted_decision(
        action_kind="extend",
        action_sec=8.0,
        bus_gain_psec=10.0 * 85.0,
        total_bus_save_s_per_pax=85.0,
        cycle_s=150.0,
        cross_green_total_s=40.0,
        lc_veh_green_s=20.0,
        lc_ped_walk_s=20.0,
        conflict_halt_veh=1,
        conflict_total_veh=1,
        cutoff_cross_veh=0,
        ped_conflict_count=0,
        ped_arrival_rate_cross_s=0.01,
    )
    assert c_ext_with_ped > c_ext_no_ped

    g_ear_0, _, c_ear_0, be_ear = evaluate_person_weighted_decision(
        action_kind="early",
        action_sec=8.0,
        bus_gain_psec=10.0 * 8.0,
        total_bus_save_s_per_pax=8.0,
        cycle_s=150.0,
        cross_green_total_s=40.0,
        lc_veh_green_s=20.0,
        lc_ped_walk_s=20.0,
        conflict_halt_veh=0,
        conflict_total_veh=0,
        cutoff_cross_veh=1,
        ped_conflict_count=0,
    )
    _, _, c_ear_5, _ = evaluate_person_weighted_decision(
        action_kind="early",
        action_sec=8.0,
        bus_gain_psec=10.0 * 8.0,
        total_bus_save_s_per_pax=8.0,
        cycle_s=150.0,
        cross_green_total_s=40.0,
        lc_veh_green_s=20.0,
        lc_ped_walk_s=20.0,
        conflict_halt_veh=5,
        conflict_total_veh=5,
        cutoff_cross_veh=1,
        ped_conflict_count=0,
    )
    assert c_ear_5 == pytest.approx(c_ear_0)
    assert g_ext is True
    assert g_ear_0 is False
    assert be_ext is not None and be_ear is not None
    assert be_ext < 1.0 < 15.0 < be_ear


def test_ci95_raw_and_person_minutes_exact_loss_accounting():
    assert ci95_raw([1.0, 2.0, 3.0]) > 2.0
    row = {
        "loss_sec_car_nb": 3600.0,
        "loss_sec_car_sb": 3600.0,
        "loss_sec_cross": 1800.0,
        "loss_sec_abd_nb": 600.0,
        "loss_sec_abd_sb": 600.0,
        "loss_sec_mixed_bus": 300.0,
        "loss_sec_ped": 600.0,
    }
    pm = person_minutes_components(row, load_nb=20.0, load_sb=10.0, load_mix=5.0, car_occ=1.3)
    assert pm["bus_total"] == pytest.approx(20.0 * 10.0 + 10.0 * 10.0 + 5.0 * 5.0)
    assert pm["cross"] == pytest.approx(1.3 * 30.0)
    assert pm["ped"] == pytest.approx(10.0)
    assert pm["car_main"] == pytest.approx(1.3 * 120.0)
    assert pm["bus_plus_conflict"] == pytest.approx(pm["bus_total"] + pm["conflict_total"])
    assert pm["all_users"] == pytest.approx(pm["bus_plus_conflict"] + pm["car_main"])


def test_live_traci_ptsp_and_trigger_telemetry():
    """Live SUMO check covering P-TSP safety, overlap phantoms, walking-graph ped catches, and S08/S06 eligibility."""
    row_p3, _ = run_priority_simulation(SCENARIO_BY_ID["1.0x_PTSP_L3"], seed=42)
    assert row_p3["collisions"] == 0
    assert row_p3["teleports"] == 0
    assert row_p3["unfinished_measured"] == 0
    assert row_p3["uninserted_vehicles"] == 0
    assert row_p3["tsp_granted_1h"] > 0
    assert row_p3["tsp_denied_pax_1h"] > 0

    row_e4, evs = run_priority_simulation(
        SCENARIO_BY_ID["1.0x_EXP04"], seed=42, record_triggers=True
    )
    assert row_e4["collisions"] == 0 and row_e4["teleports"] == 0

    ext_overlap = [e for e in evs if e["action_kind"] == "extend" and e["overlap_phantom_buses"] > 0]
    assert len(ext_overlap) > 0
    assert all(e["elig_buses"] == 0 for e in ext_overlap if e["tls"] in ("S07", "S08", "S09"))

    ped_catches = [e for e in evs if e["action_kind"] == "early" and e["ped_conflict"] >= 1]
    assert any(e["tls"] == "S06" and abs(e["step"] - 1698) <= 2 for e in ped_catches)
    assert any(e["tls"] == "S08" and abs(e["step"] - 3452) <= 2 for e in ped_catches)
    assert not any(e["tls"] == "S03" for e in ped_catches)

    s08_earlies = [e for e in evs if e["action_kind"] == "early" and e["tls"] == "S08"]
    assert len(s08_earlies) >= 15
    assert all(e["elig_buses"] >= 1 for e in s08_earlies)

    # S01 has zero cross routes green in last_cross (ph 12), and S07 seed-42 RED cross_002 cars are not counted as cut off
    s01_earlies = [e for e in evs if e["action_kind"] == "early" and e["tls"] == "S01" and e["ped_conflict"] == 0]
    assert len(s01_earlies) >= 4 and all(e["be_pax"] == 0.0 for e in s01_earlies)
    s07_cut = [e for e in evs if e["action_kind"] == "early" and e["tls"] == "S07" and e["cutoff_veh"] > 0]
    assert len(s07_cut) == 0

    _, evs43 = run_priority_simulation(
        SCENARIO_BY_ID["1.0x_EXP04"], seed=43, record_triggers=True
    )
    s06_exts = [e for e in evs43 if e["tls"] == "S06" and e["action_kind"] == "extend"]
    assert len(s06_exts) >= 2 and all(e["elig_buses"] >= 1 for e in s06_exts)
    s08_1503 = [e for e in evs43 if e["tls"] == "S08" and e["step"] in (1503, 1653)]
    assert len(s08_1503) == 2 and all(e["elig_buses"] >= 1 for e in s08_1503)


def test_committed_420_runs_match_baselines_and_all_artifacts_stay_in_sync():
    assert RUNS_CSV.exists() and TRIGGERS_JSON.exists() and SUMMARY_JSON.exists()
    assert BREAKEVEN_SVG.exists() and WEB_DATA_JS.exists() and REPORT_MD.exists()

    # Verify LF line endings are emitted by our writer without breaking Windows core.autocrlf=true checkouts
    assert 'lineterminator="\\n"' in (ROOT / "scripts" / "bus_priority_threshold.py").read_text(encoding="utf-8")

    with RUNS_CSV.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len(SCENARIOS) * len(DEFAULT_SEEDS) == 420
    assert all(int(r["collisions"]) == 0 for r in rows)
    assert all(int(r["unfinished_measured"]) == 0 for r in rows)
    assert all(int(r["uninserted_vehicles"]) == 0 for r in rows)
    normal_1x = [r for r in rows if r["scenario_id"].startswith("1.0x_")]
    assert len(normal_1x) == 240 and all(int(r["teleports"]) == 0 for r in normal_1x)
    assert sum(int(r["teleports"]) for r in rows) <= 2

    with (ROOT / "results" / "runs.csv").open(encoding="utf-8") as f:
        orig = {(r["exp_id"], int(r["seed"])): r for r in csv.DictReader(f)}
    by_key = {(r["scenario_id"], int(r["seed"])): r for r in rows}
    shared_cols = (
        "veh_hours_total", "veh_hours_car_nb", "veh_hours_car_sb", "veh_hours_cross",
        "veh_hours_abd_nb", "veh_hours_abd_sb", "veh_hours_mixed_bus",
        "ped_mean_wait_s", "ped_p95_wait_s", "cross_max_queue_veh", "tsp_granted",
    )
    for sc_id, exp_id in (("1.0x_EXP02", "EXP-02"), ("1.0x_EXP04", "EXP-04"), ("1.25x_EXP04", "EXP-08")):
        for seed in DEFAULT_SEEDS:
            r = by_key[(sc_id, seed)]
            ref = orig[(exp_id, seed)]
            for k in shared_cols:
                assert float(r[k]) == pytest.approx(float(ref[k]), abs=1e-5), f"{sc_id} s{seed} {k}"

    for dem_lbl in ("1.0x", "1.25x"):
        for seed in DEFAULT_SEEDS:
            r0 = by_key[(f"{dem_lbl}_PTSP_L0", seed)]
            r2 = by_key[(f"{dem_lbl}_EXP02", seed)]
            assert int(r0["tsp_granted"]) == 0
            assert float(r0["loss_sec_cross"]) == pytest.approx(float(r2["loss_sec_cross"]), abs=1e-6)
            assert float(r0["loss_sec_abd_nb"]) == pytest.approx(float(r2["loss_sec_abd_nb"]), abs=1e-6)

    trigs = json.loads(TRIGGERS_JSON.read_text(encoding="utf-8"))
    assert len(trigs) == 3710
    assert not any(t["tls"] == "S03" and t["action_kind"] == "early" and t["ped_conflict"] > 0 for t in trigs)

    rebuilt = build_summary()
    committed_summary = json.loads(SUMMARY_JSON.read_text(encoding="utf-8"))
    assert committed_summary == rebuilt
    assert committed_summary["runs"] == 420
    assert committed_summary["runs_with_collision"] == 0
    assert committed_summary["runs_with_unfinished_or_uninserted"] == 0

    for sc_k in ("1.0x_EXP04", "1.25x_EXP04"):
        lb = committed_summary["local_breakeven"][sc_k]
        assert lb["extend"]["min"] <= lb["extend"]["median"] <= lb["extend"]["max"]
        assert lb["early"]["zero_eligible_n"] <= 2
        assert lb["early"]["max"] < 60.0
        assert lb["early"]["pct_with_observed_cutoff_veh"] < 3.5
        assert lb["early"]["n_with_observed_ped"] >= 20
    assert committed_summary["local_breakeven"]["1.25x_EXP04"]["extend_overlap_phantom_n"] >= 111
    be1_13 = committed_summary["breakeven_analysis"]["1.0x_EXP04_vs_EXP02"]["1.3"]
    assert be1_13["stat_sig_all_users_pax"] is None and be1_13["stat_sig_all_users_window"] == [17, 26]
    be125_13 = committed_summary["breakeven_analysis"]["1.25x_EXP04_vs_EXP02"]["1.3"]
    assert be125_13["stat_sig_all_users_pax"] == 22 and be125_13["stat_sig_all_users_window"] is None

    c_e4 = committed_summary["exp04_1x_summary"]["paired_vs_base"]["veh_hours_cross"]["change"]
    c_l90 = committed_summary["ptsp_1x_sweep"]["90"]["paired_vs_base"]["veh_hours_cross"]["change"]
    assert abs(c_l90 - c_e4) < 0.015

    assert BREAKEVEN_SVG.read_text(encoding="utf-8") == draw_breakeven_svg(rebuilt)
    wp = web_payload(rebuilt)
    assert WEB_DATA_JS.read_text(encoding="utf-8") == wp
    assert '"runs_with_unfinished_or_uninserted":0' in wp
    assert WEB_DATA_JS.stat().st_size < 95_000

    md_text = REPORT_MD.read_text(encoding="utf-8")
    tables = render_report_tables(rebuilt)
    assert tables["breakeven_table"] in md_text, "Break-even table in BUS_PRIORITY_THRESHOLD.md is out of sync!"
    assert tables["scenario_table"] in md_text, "Scenario table in BUS_PRIORITY_THRESHOLD.md is out of sync!"
