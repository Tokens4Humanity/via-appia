#!/usr/bin/env python3
"""Build the static Via Appia Web Hub bundle directly from canonical repository sources."""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent
REPO_ROOT = WEB_DIR.parent


def utm23s_to_wgs84(x: float, y: float, net_offset_x: float, net_offset_y: float) -> tuple[float, float]:
    """Convert SUMO UTM Zone 23 coordinates (with southern negative northing) to WGS84 lat/lon."""
    easting = x - net_offset_x
    northing = y - net_offset_y

    a = 6378137.0
    f = 1.0 / 298.257223563
    e2 = f * (2.0 - f)
    ep2 = e2 / (1.0 - e2)
    k0 = 0.9996
    lon0 = math.radians(-45.0)

    x_m = easting - 500000.0
    y_m = northing

    meridional = y_m / k0
    mu = meridional / (a * (1.0 - e2 / 4.0 - 3.0 * e2**2 / 64.0 - 5.0 * e2**3 / 256.0))
    e1 = (1.0 - math.sqrt(1.0 - e2)) / (1.0 + math.sqrt(1.0 - e2))

    phi1 = (
        mu
        + (3.0 * e1 / 2.0 - 27.0 * e1**3 / 32.0) * math.sin(2.0 * mu)
        + (21.0 * e1**2 / 16.0 - 55.0 * e1**4 / 32.0) * math.sin(4.0 * mu)
        + (151.0 * e1**3 / 96.0) * math.sin(6.0 * mu)
        + (1097.0 * e1**4 / 512.0) * math.sin(8.0 * mu)
    )
    sinp = math.sin(phi1)
    cosp = math.cos(phi1)
    tanp = math.tan(phi1)
    n1 = a / math.sqrt(1.0 - e2 * sinp * sinp)
    t1 = tanp * tanp
    c1 = ep2 * cosp * cosp
    r1 = a * (1.0 - e2) / ((1.0 - e2 * sinp * sinp) ** 1.5)
    d = x_m / (n1 * k0)

    lat = phi1 - (n1 * tanp / r1) * (
        d**2 / 2.0
        - (5.0 + 3.0 * t1 + 10.0 * c1 - 4.0 * c1**2 - 9.0 * ep2) * d**4 / 24.0
        + (61.0 + 90.0 * t1 + 298.0 * c1 + 45.0 * t1**2 - 252.0 * ep2 - 3.0 * c1**2) * d**6 / 720.0
    )
    lon = lon0 + (
        d
        - (1.0 + 2.0 * t1 + c1) * d**3 / 6.0
        + (5.0 - 2.0 * c1 + 28.0 * t1 - 3.0 * c1**2 + 8.0 * ep2 + 24.0 * t1**2) * d**5 / 120.0
    ) / cosp
    return round(math.degrees(lat), 6), round(math.degrees(lon), 6)


def interp_polyline_slice(coords_latlon: list[list[float]], cum_m: list[float], start_m: float, end_m: float) -> list[list[float]]:
    """Return the geographic polyline slice bounded between start_m and end_m along the corridor."""
    def point_at(target_m: float) -> list[float]:
        if target_m <= cum_m[0]:
            return coords_latlon[0]
        if target_m >= cum_m[-1]:
            return coords_latlon[-1]
        for i in range(len(cum_m) - 1):
            if cum_m[i] <= target_m <= cum_m[i + 1]:
                span = cum_m[i + 1] - cum_m[i]
                frac = (target_m - cum_m[i]) / span if span > 1e-6 else 0.0
                lat = coords_latlon[i][0] + frac * (coords_latlon[i + 1][0] - coords_latlon[i][0])
                lon = coords_latlon[i][1] + frac * (coords_latlon[i + 1][1] - coords_latlon[i][1])
                return [round(lat, 6), round(lon, 6)]
        return coords_latlon[-1]

    pts = [point_at(start_m)]
    for coord, dist_m in zip(coords_latlon, cum_m):
        if start_m < dist_m < end_m:
            pts.append(coord)
    pts.append(point_at(end_m))
    deduped = [pts[0]]
    for pt in pts[1:]:
        if abs(pt[0] - deduped[-1][0]) > 1e-6 or abs(pt[1] - deduped[-1][1]) > 1e-6:
            deduped.append(pt)
    return deduped


def build_pereira_barreto(repo_root: Path) -> dict:
    """Extract street segments, 9 active signals, and SUMO scenarios for Pereira Barreto."""
    sim_dir = repo_root / "simulations" / "santo-andre-pereira-barreto"
    topo = json.loads((sim_dir / "data" / "processed" / "corridor_topology.json").read_text(encoding="utf-8"))
    summ = json.loads((sim_dir / "results" / "summary.json").read_text(encoding="utf-8"))
    net_root = ET.parse(sim_dir / "net" / "pereira_barreto.net.xml").getroot()
    loc = net_root.find("location")
    ox, oy = [float(v) for v in loc.attrib["netOffset"].split(",")]

    edge_shapes: dict[str, list[list[float]]] = {}
    for edge in net_root.findall("edge"):
        eid = edge.get("id")
        if not eid or edge.get("function"):
            continue
        lane = edge.find("lane")
        if lane is not None and lane.get("shape"):
            pts = []
            for pair in lane.get("shape").split():
                xs, ys = pair.split(",")
                lat, lon = utm23s_to_wgs84(float(xs), float(ys), ox, oy)
                pts.append([lat, lon])
            edge_shapes[eid] = pts

    # Validate inverse UTM accuracy against the first observed OpenStreetMap edge endpoint.
    pb0 = topo["pb_edges"][0]
    if pb0["id"] in edge_shapes:
        p0 = edge_shapes[pb0["id"]][0]
        err_m = math.hypot((p0[0] - pb0["start_lat"]) * 111000, (p0[1] - pb0["start_lon"]) * 101800)
        if err_m >= 15.0:
            raise ValueError(f"Pereira Barreto coordinate check exceeded tolerance: {err_m:.2f} m")

    sigs = [x for x in summ["intersections"] if x.get("is_active_signal")]
    sigs.sort(key=lambda x: x["cum_dist_m"])

    nb_edges = [e for e in topo["pb_edges"] if e.get("direction") == "NB" and e["id"] in edge_shapes]
    s0_lat, s0_lon = sigs[0]["lat"], sigs[0]["lon"]

    def dist_from_start(pt: list[float]) -> float:
        return math.hypot((pt[0] - s0_lat) * 111000, (pt[1] - s0_lon) * 101800)

    ordered_nb = []
    for edge in nb_edges:
        pts = edge_shapes[edge["id"]]
        mid = pts[len(pts) // 2]
        ordered_nb.append((dist_from_start(mid), edge, pts))
    ordered_nb.sort(key=lambda item: item[0])
    max_d = max(item[0] for item in ordered_nb) or 2400.0

    segments = []
    for idx, (dist_m, edge, pts) in enumerate(ordered_nb):
        sec = min(3, int(4 * dist_m / (max_d + 1.0)))
        segments.append({
            "id": f"pb_{idx}",
            "role": "main",
            "sec": sec,
            "name": edge.get("name") or "Av. Pereira Barreto",
            "lanes": edge.get("lanes", 2),
            "lenKm": round(edge.get("length_m", 30.0) / 1000.0, 3),
            "coords": pts,
        })

    for cross_edge in topo["cross_approach_edges"]:
        if cross_edge["id"] in edge_shapes and len(edge_shapes[cross_edge["id"]]) >= 2:
            segments.append({
                "id": f"cross_{cross_edge['id']}",
                "role": "cross",
                "name": f"Cross Street ({cross_edge.get('name', 'Side Arm')})",
                "lanes": 2,
                "lenKm": 0.05,
                "coords": edge_shapes[cross_edge["id"]],
            })

    ex_by_id = {e["exp_id"]: e for e in summ["experiments"]}
    spine_km = summ["network_stats"]["nb_spine_length_m"] / 1000.0

    def nb_speed(exp_id: str) -> float:
        return round(spine_km / (ex_by_id[exp_id]["car_nb_mean_time_s_mean"] / 3600.0), 1)

    def fmt_min_sec(sec: float) -> str:
        total = int(round(sec))
        return f"{total // 60}m {total % 60:02d}s"

    ex0 = ex_by_id["EXP-00"]
    ex1 = ex_by_id["EXP-01"]
    ex2 = ex_by_id["EXP-02"]
    ex6 = ex_by_id["EXP-06"]

    pick = [
        ("before", "EXP-00", {"en": "Before: Unsynced", "pt": "Antes: Sem sincronia"}, "baseline"),
        (
            "wave",
            "EXP-02",
            {
                "en": f"Green Wave ({ex2['delta_pct_person_hours_lost']:+.0f}% ph)",
                "pt": f"Onda Verde ({ex2['delta_pct_person_hours_lost']:+.0f}% hp)",
            },
            "after",
        ),
        (
            "combined",
            "EXP-06",
            {
                "en": f"Wave + Flex ({ex6['delta_pct_veh_hours_total']:+.0f}% vh)",
                "pt": f"Onda + Flex ({ex6['delta_pct_veh_hours_total']:+.0f}% hv)",
            },
            "best",
        ),
        (
            "steal",
            "EXP-01",
            {
                "en": f"Steal +15s ({ex1['delta_pct_person_hours_lost']:+.0f}% ph)",
                "pt": f"Tirar +15s ({ex1['delta_pct_person_hours_lost']:+.0f}% hp)",
            },
            "warn",
        ),
    ]
    notes = {
        "before": {
            "en": f"v0.6 two-way ABD busway: unsynced 9 signals average {fmt_min_sec(ex0['car_nb_mean_time_s_mean'])} over 2.4 km (~{nb_speed('EXP-00'):.1f} km/h).",
            "pt": f"v0.6 faixa ABD bidirecional: 9 semáforos sem sincronia levam {fmt_min_sec(ex0['car_nb_mean_time_s_mean'])} nos 2,4 km (~{nb_speed('EXP-00'):.1f} km/h).",
        },
        "wave": {
            "en": f"Coordinating all 9 lights cuts {ex2['delta_pct_veh_hours_total']:+.1f}% veh-h and {ex2['delta_pct_person_hours_lost']:+.1f}% person-h, speeds NB ABD {ex2['delta_pct_trolley_nb_speed_kmh']:+.1f}%, and keeps pedestrian wait flat ({ex2['paired_delta_ped_mean_wait_s_mean']:+.1f}s).",
            "pt": f"Sincronizar os 9 semáforos corta {ex2['delta_pct_veh_hours_total']:+.1f}% h-veíc e {ex2['delta_pct_person_hours_lost']:+.1f}% horas-pessoa, acelera o ABD norte {ex2['delta_pct_trolley_nb_speed_kmh']:+.1f}% e mantém pedestres estáveis ({ex2['paired_delta_ped_mean_wait_s_mean']:+.1f}s).",
        },
        "combined": {
            "en": f"Green wave + TSP + 15% core-peak stagger cuts car trips {fmt_min_sec(ex0['car_nb_mean_time_s_mean'])} → {fmt_min_sec(ex6['car_nb_mean_time_s_mean'])} ({ex6['delta_pct_veh_hours_total']:+.1f}% veh-h, {ex6['delta_pct_person_hours_lost']:+.1f}% person-h).",
            "pt": f"Onda verde + TSP + 15% de escalonamento reduz a viagem de {fmt_min_sec(ex0['car_nb_mean_time_s_mean'])} → {fmt_min_sec(ex6['car_nb_mean_time_s_mean'])} ({ex6['delta_pct_veh_hours_total']:+.1f}% h-veíc, {ex6['delta_pct_person_hours_lost']:+.1f}% horas-pessoa).",
        },
        "steal": {
            "en": f"Stealing +15s from cross streets speeds both bus ways ({ex1['delta_pct_person_hours_lost']:+.1f}% person-h), but grows cross queues {ex1['delta_pct_cross_max_queue_veh']:+.1f}% and pedestrian wait {ex1['paired_delta_ped_mean_wait_s_mean']:+.1f}s.",
            "pt": f"Tirar +15s das transversais acelera ônibus nos dois sentidos ({ex1['delta_pct_person_hours_lost']:+.1f}% horas-pessoa), mas aumenta filas laterais {ex1['delta_pct_cross_max_queue_veh']:+.1f}% e espera de pedestres {ex1['paired_delta_ped_mean_wait_s_mean']:+.1f}s.",
        },
    }

    scenarios = {}
    for key, exp_id, label, tone in pick:
        ex = ex_by_id[exp_id]
        main_v = nb_speed(exp_id)
        cross_v = {"steal": 9.5, "before": 21.0, "wave": 28.0, "combined": 32.0}[key]

        sp_map = {}
        for seg in segments:
            if seg["role"] == "main":
                factor = [1.06, 0.92, 0.95, 1.04][seg["sec"]] if key == "before" else 1.0
                sp_map[seg["id"]] = round(main_v * factor, 1)
            else:
                sp_map[seg["id"]] = cross_v

        trip_str = fmt_min_sec(ex["car_nb_mean_time_s_mean"])
        scenarios[key] = {
            "label": label,
            "tone": tone,
            "kpis": {
                "en": [
                    {"l": "NB Car Trip", "v": trip_str},
                    {"l": "Person-Hours Δ", "v": f"{ex.get('delta_pct_person_hours_lost', 0.0):+.1f}%"},
                    {"l": "ABD NB / SB", "v": f"{ex['trolley_nb_speed_kmh_mean']:.1f} / {ex['trolley_sb_speed_kmh_mean']:.1f}"},
                    {"l": "Cross Queue Δ", "v": f"{ex.get('delta_pct_cross_max_queue_veh', 0.0):+.1f}%"},
                ],
                "pt": [
                    {"l": "Carro Centro", "v": trip_str},
                    {"l": "Horas-Pessoa Δ", "v": f"{ex.get('delta_pct_person_hours_lost', 0.0):+.1f}%"},
                    {"l": "ABD N / S", "v": f"{ex['trolley_nb_speed_kmh_mean']:.1f} / {ex['trolley_sb_speed_kmh_mean']:.1f}"},
                    {"l": "Fila Lateral Δ", "v": f"{ex.get('delta_pct_cross_max_queue_veh', 0.0):+.1f}%"},
                ],
            },
            "note": notes[key],
            "speeds": sp_map,
        }

    all_pts = [pt for seg in segments for pt in seg["coords"]]
    landmarks = [
        {"name": f"S{s['index']}: {s['label']}", "lat": round(s["lat"], 6), "lng": round(s["lon"], 6), "kind": "signal"}
        for s in sigs
    ]
    return {
        "bounds": [
            [min(p[0] for p in all_pts), min(p[1] for p in all_pts)],
            [max(p[0] for p in all_pts), max(p[1] for p in all_pts)],
        ],
        "defaultScenario": "before",
        "scenarios": scenarios,
        "segments": segments,
        "landmarks": landmarks,
    }


def build_bh_roundabout(repo_root: Path) -> dict:
    """Extract roundabout and avenue geometry plus 1,200 cars/h SUMO scenarios for Belo Horizonte."""
    sim_dir = repo_root / "simulations" / "belo-horizonte-paulo-piedade-campos"
    summ = json.loads((sim_dir / "results" / "summary.json").read_text(encoding="utf-8"))
    root = ET.parse(sim_dir / "net" / "intersection.net.xml").getroot()
    loc = root.find("location")
    ox, oy = [float(v) for v in loc.attrib["netOffset"].split(",")]
    ob = [float(v) for v in loc.attrib["origBoundary"].split(",")]

    segments = []
    for edge in root.findall("edge"):
        eid = edge.get("id")
        if not eid or edge.get("function"):
            continue
        lane = edge.find("lane")
        if lane is None or not lane.get("shape"):
            continue
        pts = []
        for pair in lane.get("shape").split():
            xs, ys = pair.split(",")
            lat, lon = utm23s_to_wgs84(float(xs), float(ys), ox, oy)
            pts.append([lat, lon])
        if len(pts) < 2:
            continue
        name = edge.get("name") or "Praça Paulo Piedade Campos"
        role = "avenue" if "Homem de Melo" in name else "roundabout"
        segments.append({
            "id": f"bh_{eid}",
            "role": role,
            "name": name,
            "lanes": len(edge.findall("lane")),
            "lenKm": round(float(lane.get("length", "50")) / 1000.0, 3),
            "coords": pts,
        })

    lats = [p[0] for s in segments for p in s["coords"]]
    lons = [p[1] for s in segments for p in s["coords"]]
    if abs(min(lats) - ob[1]) >= 0.002 or abs(min(lons) - ob[0]) >= 0.002:
        raise ValueError("Belo Horizonte inverse UTM bounds check failed")

    def row(pattern: str, scenario: str) -> dict:
        return next(r for r in summ if r["level"] == 1200 and r["pattern"] == pattern and r["scenario"] == scenario)

    def delay_to_visual_kmh(delay_s: float) -> float:
        if delay_s >= 140:
            return 7.0
        if delay_s >= 75:
            return 11.0
        if delay_s >= 40:
            return 20.0
        if delay_s >= 25:
            return 31.0
        return 44.0

    specs = [
        ("before_toward", row("toward_avenue", "reference"), {"en": "Before: Ref (1200/h)", "pt": "Antes: Ref (1200/h)"}, "baseline",
         {"en": "Traffic heading toward Av. Barão Homem de Melo backs up into the roundabout 41% of the hour (691s delay).",
          "pt": "Fluxo rumo à Av. Barão Homem de Melo trava a rotatória em 41% da hora (691s de atraso)."}),
        ("after_toward", row("toward_avenue", "side_green_plus_10s"), {"en": "+10s Toward Ave (−96.8h)", "pt": "+10s Indo à Av. (−96,8h)"}, "best",
         {"en": "+10s side green frees the roundabout (691s → 389s, −96.8 veh-h saved) while avenue drivers wait only +7s.",
          "pt": "+10s de verde lateral destrava a rotatória (691s → 389s, −96,8 h-veíc) custando só +7s na avenida."}),
        ("after_from", row("from_avenue", "side_green_plus_10s"), {"en": "Trap: +10s From Ave (+39.8h)", "pt": "Armadilha: Da Av. (+39,8h)"}, "warn",
         {"en": "The EXACT same +10s change turns Av. Barão Homem de Melo crimson (51s → 92s) and WORSENS total loss by +39.8 veh-h!",
          "pt": "O MESMO ajuste de +10s trava a Av. Barão Homem de Melo (51s → 92s) e PIORA o trânsito em +39,8 h-veíc!"}),
        ("after_flat", row("from_avenue", "flat_arrivals"), {"en": "Flat Arrivals (−39.3h)", "pt": "Sem Pico 20m (−39,3h)"}, "after",
         {"en": "Smoothing the 20-min arrival spike turns both the roundabout (32s) and avenue (23s) green — never hurts either direction.",
          "pt": "Suavizar o pico de 20 min deixa rotatória (32s) e avenida (23s) verdes — funciona nos dois sentidos."}),
    ]

    scenarios = {}
    for key, rec, label, tone, note in specs:
        rb_v = 22.0 if key == "after_toward" else delay_to_visual_kmh(rec["roundabout_delay_s"]["mean"])
        av_v = delay_to_visual_kmh(rec["avenue_delay_s"]["mean"])
        sp_map = {s["id"]: (av_v if s["role"] == "avenue" else rb_v) for s in segments}
        scenarios[key] = {
            "label": label,
            "tone": tone,
            "kpis": {
                "en": [
                    {"l": "Roundabout Delay", "v": f"{rec['roundabout_delay_s']['mean']:.0f} s"},
                    {"l": "Avenue Delay", "v": f"{rec['avenue_delay_s']['mean']:.0f} s"},
                    {"l": "Ring Blocked", "v": f"{rec['spillback_pct_of_hour']['mean']:.0f}%"},
                    {"l": "Total Δ vs Ref", "v": f"{rec['total_vehicle_hours_lost']['vs_reference']:+.1f} h"},
                ],
                "pt": [
                    {"l": "Atraso Rotatória", "v": f"{rec['roundabout_delay_s']['mean']:.0f} s"},
                    {"l": "Atraso Avenida", "v": f"{rec['avenue_delay_s']['mean']:.0f} s"},
                    {"l": "Anel Travado", "v": f"{rec['spillback_pct_of_hour']['mean']:.0f}%"},
                    {"l": "Saldo Total", "v": f"{rec['total_vehicle_hours_lost']['vs_reference']:+.1f} h"},
                ],
            },
            "note": note,
            "speeds": sp_map,
        }

    landmarks = [
        {"name": "Praça Paulo Piedade Campos (Roundabout)", "lat": -19.96123, "lng": -43.96528, "kind": "roundabout"},
        {"name": "Signal: Av. Barão Homem de Melo × R. Nilo Gazire", "lat": -19.96095, "lng": -43.96438, "kind": "signal"},
    ]
    return {
        "bounds": [[min(lats), min(lons)], [max(lats), max(lons)]],
        "defaultScenario": "before_toward",
        "scenarios": scenarios,
        "segments": segments,
        "landmarks": landmarks,
    }


def build_av_dos_estados(repo_root: Path) -> dict:
    """Extract street segments, CPTM stations, and 0.80x SUMO scenarios for Av. dos Estados."""
    sim_dir = repo_root / "simulations" / "santo-andre-av-dos-estados"
    geom = json.loads((sim_dir / "corridor_geometry.json").read_text(encoding="utf-8"))
    res = json.loads((sim_dir / "experiment_results.json").read_text(encoding="utf-8"))
    build_src = (sim_dir / "build_replay_html.py").read_text(encoding="utf-8")

    match = re.search(r"SEG_META\s*=\s*\[(.*?)\n\]", build_src, re.S)
    seg_meta = []
    for line in match.group(1).splitlines():
        tup = re.search(r'\("([^"]+)",\s*"([^"]+)",\s*([\d.]+),\s*([\d.]+),\s*(\d+),\s*(\d+)\)', line)
        if tup:
            seg_meta.append({
                "id": tup.group(1),
                "name": tup.group(2),
                "sKm": float(tup.group(3)),
                "eKm": float(tup.group(4)),
                "lanes": int(tup.group(5)),
                "maxKmh": int(tup.group(6)),
            })

    ox, oy = [float(v) for v in geom["location"]["netOffset"].split(",")]
    coords_ll = [list(utm23s_to_wgs84(px, py, ox, oy)) for px, py in geom["polyline_xy"]]
    cum_m = geom["polyline_cum_m"]

    by_id = {r["scenario_id"]: r for r in res["results"] if r["load_scale"] == 0.8}
    pick = [
        ("before", "S0_baseline", {"en": "Before: Today", "pt": "Antes: Hoje"}, "baseline"),
        ("retime", "S1c_signal_opt_tsp", {"en": "After: +8s Signal (R$ 0)", "pt": "Depois: Semáforo +8s (R$ 0)"}, "after"),
        ("combined", "S5_combined_package", {"en": "After: Combined (−84%)", "pt": "Depois: Combinado (−84%)"}, "best"),
        ("widen_abc", "S1a_widen_abc_5l", {"en": "Ruled out: Widen ABC", "pt": "Não funciona: Alargar ABC"}, "warn"),
    ]
    notes = {
        "before": {
            "en": "2.3 km red queue backs up from the 2-lane signalized pinch at Tamanduateí (13.8 km/h).",
            "pt": "Fila vermelha de 2,3 km trava antes do gargalo semaforizado de 2 faixas em Tamanduateí (13,8 km/h).",
        },
        "retime": {
            "en": "+8s green at one Tamanduateí signal shrinks the jam 40% (2.3 → 1.4 km) at near-zero cost (+651 ph/AM).",
            "pt": "+8s de verde em um semáforo de Tamanduateí encolhe a fila em 40% (2,3 → 1,4 km) a custo quase zero (+651 hp).",
        },
        "combined": {
            "en": "Curb bus lane (ABC 4L) + 15% flex + 10% CPTM L10 + 5% express cuts jam 84% (2.3 → 0.4 km) and car trip −6.5 min.",
            "pt": "Faixa ônibus no ABC + 15% flex + 10% CPTM L10 + 5% expresso reduz a fila em 84% (2,3 → 0,4 km) e −6,5 min no carro.",
        },
        "widen_abc": {
            "en": "Widening Av. dos Estados in Santo André / SCS (4L → 5L) leaves the 2.3 km Tamanduateí jam untouched (+14 ph, flat).",
            "pt": "Alargar a Av. dos Estados no ABC (4 → 5 faixas) deixa a fila de 2,3 km em Tamanduateí idêntica (+14 hp, nulo).",
        },
    }

    scenarios = {}
    for key, sid, label, tone in pick:
        rec = by_id[sid]
        seg_speeds = {}
        for seg in seg_meta:
            arr = rec["seed0_segment_speeds"].get(seg["id"], [])
            sl = arr[15:27] if len(arr) >= 27 else arr
            seg_speeds[seg["id"]] = round(sum(sl) / len(sl), 1) if sl else float(seg["maxKmh"])
        scenarios[key] = {
            "label": label,
            "tone": tone,
            "kpis": {
                "en": [
                    {"l": "Peak Queue", "v": f"{rec['max_contig_cong_km']:.1f} km"},
                    {"l": "SA → SP Car", "v": f"{rec['car_13km_mean_min']:.1f} min"},
                    {"l": "2L Pinch Min", "v": f"{rec['seg7_min_kmh']:.1f} km/h"},
                    {"l": "Net AM Saved", "v": f"{rec['saved_person_hours_am']:+.0f} ph"},
                ],
                "pt": [
                    {"l": "Fila Máxima", "v": f"{rec['max_contig_cong_km']:.1f} km"},
                    {"l": "Carro SA → SP", "v": f"{rec['car_13km_mean_min']:.1f} min"},
                    {"l": "Gargalo 2F", "v": f"{rec['seg7_min_kmh']:.1f} km/h"},
                    {"l": "Saldo Manhã", "v": f"{rec['saved_person_hours_am']:+.0f} hp"},
                ],
            },
            "note": notes[key],
            "speeds": seg_speeds,
        }

    segments = [
        {
            "id": s["id"],
            "name": s["name"],
            "lanes": s["lanes"],
            "lenKm": round(s["eKm"] - s["sKm"], 2),
            "coords": interp_polyline_slice(coords_ll, cum_m, s["sKm"] * 1000.0, s["eKm"] * 1000.0),
        }
        for s in seg_meta
    ]
    landmarks = [
        {"name": st["name"], "lat": round(st["lat"], 6), "lng": round(st["lon"], 6), "kind": "station"}
        for st in geom["stations"]
    ]
    return {
        "bounds": [
            [min(p[0] for p in coords_ll), min(p[1] for p in coords_ll)],
            [max(p[0] for p in coords_ll), max(p[1] for p in coords_ll)],
        ],
        "defaultScenario": "before",
        "scenarios": scenarios,
        "segments": segments,
        "landmarks": landmarks,
    }


def crossing_notes(summary: dict) -> dict[str, str]:
    """Use the same crossing times and green-wave delays as the walking-speed viewer."""
    speed = summary["slow_speed_ms"]
    cycles = summary["shortest_cycle_s"]
    index = cycles["speeds_ms"].index(speed)
    minimum, signal = max((times[index], key) for key, times in cycles.items() if key != "speeds_ms")
    base, slow = summary["cycle_s"], summary["slow_cycle_s"]
    cost = summary["cost"]["EXP-02"]["total"]
    car = f"{cost['car']['change_s']:+.1f}"
    bus = f"{cost['bus_passenger']['change_s']:+.1f}"
    return {
        "en": (
            f"At {speed:g} m/s, {signal} needs at least {minimum:g} s. The study tested a {slow:g} s cycle "
            f"instead of {base:g} s. With the green wave, the average change in delay was {car} s per car "
            f"and {bus} s per bus passenger."
        ),
        "pt": (
            f"A {str(speed).replace('.', ',')} m/s, o {signal} precisa de pelo menos {minimum:g} s. "
            f"O estudo testou um ciclo de {slow:g} s em vez de {base:g} s. Com a onda verde, a variação média "
            f"do atraso foi de {car.replace('.', ',')} s por carro e {bus.replace('.', ',')} s por passageiro de ônibus."
        ),
    }


def build_site(repo_root: Path, out_dir: Path) -> dict:
    """Assemble a self-contained static Via Appia Web Hub inside out_dir."""
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "assets").mkdir(parents=True, exist_ok=True)
    (out_dir / "data").mkdir(parents=True, exist_ok=True)
    (out_dir / "sims").mkdir(parents=True, exist_ok=True)
    (out_dir / "studies").mkdir(parents=True, exist_ok=True)

    # Copy core web shell files.
    for fname in ("index.html", "style.css", "app.js"):
        shutil.copy2(repo_root / "web" / fname, out_dir / fname)

    # Copy canonical repository assets without duplicating binaries in version control.
    shutil.copy2(repo_root / "assets" / "via-appia-icon.png", out_dir / "assets" / "via-appia-icon.png")
    shutil.copy2(repo_root / "studies" / "road-deaths-and-traffic" / "br-116.svg", out_dir / "assets" / "br-116.svg")
    shutil.copy2(repo_root / "studies" / "closing-roads" / "closing-roads.svg", out_dir / "assets" / "closing-roads.svg")

    pb_web = repo_root / "simulations" / "santo-andre-pereira-barreto" / "web"
    shutil.copytree(pb_web, out_dir / "sims" / "pereira-barreto")
    inter_font = pb_web / "fonts" / "inter.woff2"
    if inter_font.exists():
        shutil.copy2(inter_font, out_dir / "assets" / "inter.woff2")

    av_html = repo_root / "simulations" / "santo-andre-av-dos-estados" / "web" / "index.html"
    (out_dir / "sims" / "av-dos-estados").mkdir(parents=True, exist_ok=True)
    shutil.copy2(av_html, out_dir / "sims" / "av-dos-estados" / "index.html")

    hfc_web = repo_root / "studies" / "how-few-cars" / "web"
    shutil.copytree(hfc_web, out_dir / "studies" / "how-few-cars")

    shutil.copy2(
        repo_root / "simulations" / "belo-horizonte-paulo-piedade-campos" / "results" / "summary.json",
        out_dir / "data" / "bh_summary.json",
    )

    manifest = json.loads((repo_root / "web" / "studies.json").read_text(encoding="utf-8"))
    pb = next(study for study in manifest["studies"] if study["id"] == "santo-andre-pereira-barreto")
    walking = json.loads((pb_web.parent / "results" / "walking_speed_summary.json").read_text(encoding="utf-8"))
    for lang, note in crossing_notes(walking).items():
        pb["whoGainedWhoWaited"][lang].append(note)

    streets = {
        "santo-andre-av-dos-estados": build_av_dos_estados(repo_root),
        "santo-andre-pereira-barreto": build_pereira_barreto(repo_root),
        "belo-horizonte-roundabout": build_bh_roundabout(repo_root),
    }

    (out_dir / "studies.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (out_dir / "data" / "streets.json").write_text(json.dumps(streets, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
    return {"studies": len(manifest["studies"]), "corridors_with_streets": len(streets), "out_dir": str(out_dir)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the static Via Appia Web Hub bundle.")
    parser.add_argument("--out", type=Path, default=WEB_DIR / "dist", help="Output directory for static files.")
    args = parser.parse_args()
    summary = build_site(REPO_ROOT, args.out)
    print(f"Built Via Appia Web Hub: {summary['studies']} studies, {summary['corridors_with_streets']} street overlays -> {summary['out_dir']}")


if __name__ == "__main__":
    main()
