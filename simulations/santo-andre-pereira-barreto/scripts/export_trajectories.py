#!/usr/bin/env python3
"""
Export every vehicle of one rush hour as a line, for web/lines.html.

Runs EXP-00 and EXP-02 with seed 42 through the study's own runner, with two extra SUMO outputs:
positions every second and stops at bus stations. Every metric of both runs must equal the seed 42
rows of results/runs.csv, or nothing is written.

The result is web/lines-data.js, which sets `window.LINES_DATA`. Times are seconds after 07:00 and
places are metres along the avenue, measured on the centre line of the northbound busway.

  seed            seed of the run that is drawn
  plans           experiment behind each plan: "together" (EXP-00) and "wave" (EXP-02)
  axis_m          the two ends of the drawing: where northbound cars enter and leave
  standing_step_s seconds between two values of "standing"
  all_runs        change in mean time lost per trip, wave minus together, for each seed in
                  results/runs.csv: cars, and buses of the busway (route 196 is not in them)
  directions      "nb" is toward Centro, "sb" toward São Bernardo. For each one:
    signals       stop lines, in the order vehicles meet them: the signal (S01 to S09, or its id in
                  the road network if it is not one of the nine), who it is for ("car" or "bus" for
                  the busway), the road edge that ends there, the place, the length of its cycle, and
                  the red of each plan as [start, end) in one cycle. An end above cycle_s runs into
                  the next one.
    standing      vehicles standing still every standing_step_s from 07:00 until the last counted
                  trip is over, by plan. No trip starts after 08:00.
    trips         counts and medians over whole trips that start from 07:00 to 08:00, from SUMO's
                  trip summary. "car" includes cars that turn off, "bus" includes route 196.
                  "more_places" counts trips that stand still in more places with the wave.
    follow        the car followed when the page opens (see `followed_car`)
    vehicles      one text per vehicle, by kind: "car" drives the whole avenue, "turn" turns off
                  it, "side" comes from a side street, "trunk" is a busway bus, "bus" is route 196

The text of a vehicle has fields separated by spaces: SUMO id, line in "together", line in "wave"
and, if its trip counts, four numbers: trip time in each plan and time standing still in each plan.
"*" means that the vehicle is not on the avenue in that plan. Ids that start with "wu_" entered in
the warm-up before 07:00, and their lines start at 07:00.

A line is a run of whole numbers: second and metre of its first point, then seconds and metres to
each next point. Metres count in the direction of travel. A "." before a pair means that the vehicle
stands still in it (under 0.1 m/s) and a "," that it serves a bus station. Each number is written in
base64 digits (A-Z a-z 0-9 - _) of 5 bits, lowest first, plus 32 when another digit follows. Moving
stretches keep only the points needed to stay within 3 m of SUMO's positions. Toward São Bernardo the
car lanes bend away from the busway at Av. Gilda, and lines there are up to 8 m off.

Usage:
  uv run python scripts/export_trajectories.py
"""
from __future__ import annotations

import csv
import json
import re
import statistics
import sys
import tempfile
import xml.etree.ElementTree as ET
from bisect import bisect_left, bisect_right
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from itertools import accumulate, groupby
from math import ceil, hypot
from pathlib import Path
from unittest.mock import patch

import sumolib
import traci

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src import run_experiments  # noqa: E402
from src.demand import MEASURE_START_S  # noqa: E402
from src.run_experiments import EXPERIMENTS, GTFS_FILE, NET_FILE, RESULTS_DIR, SIM_END_S, TOPO_FILE  # noqa: E402

SEED = 42  # The first of the study's 20 seeds
PLANS = {"together": "EXP-00", "wave": "EXP-02"}
WEB_DATA_JS = ROOT / "web" / "lines-data.js"
SPINES = {  # Edges of each direction: the car lanes, then the busway
    "nb": {"car": "nb_spine_edges", "bus": "abd_nb_spine_edges"},
    "sb": {"car": "sb_spine_edges", "bus": "abd_sb_spine_edges"},
}
COUNTED = {"car": ("car", "turn"), "bus": ("trunk", "bus")}
MOVING, STANDING, BOARDING = 0, 1, 2
STANDING_MS = 0.1         # SUMO's own limit for waiting time
STANDING_STEP_S = 10
LAST_S = 4500             # Every trip that starts before 08:00 has left the avenue by then
TOLERANCE_M = 3.0
SAME_PLACE_M = 30.0       # Creeping inside one queue counts as one place
SHORTEST_LINE_M = 60.0    # Leaves out cars that only cut across the avenue
FOLLOW_FROM_S, FOLLOW_TO_S = 1200, 1800
DIGITS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


# --- Simulation -----------------------------------------------------------------------------------

def run_dir(raw: Path, plan: str) -> Path:
    return raw / f"{PLANS[plan]}_seed{SEED}"


def simulate(plan: str, raw: Path, end_s: int = SIM_END_S) -> dict:
    """One run with the study's runner. Only outputs are added to the SUMO command."""
    out = run_dir(raw, plan)
    out.mkdir(parents=True, exist_ok=True)
    start = traci.start
    extra = [
        "--fcd-output", f"{out}/positions.csv", "--fcd-output.attributes", "id,x,y,speed,lane",
        "--stop-output", f"{out}/stations.xml",
    ]
    spec = next(e for e in EXPERIMENTS if e.exp_id == PLANS[plan])
    topo, gtfs = (json.loads(f.read_text(encoding="utf-8")) for f in (TOPO_FILE, GTFS_FILE))
    with (
        patch.object(run_experiments, "RAW_RUNS_DIR", raw),
        patch.object(run_experiments, "SIM_END_S", end_s),
        patch.object(traci, "start", lambda cmd, **options: start([*cmd, *extra], **options)),
    ):
        return run_experiments.run_single(spec, SEED, topo, gtfs)


def published_runs() -> dict[tuple[str, int], dict]:
    with (RESULTS_DIR / "runs.csv").open(encoding="utf-8") as f:
        return {(r["exp_id"], int(r["seed"])): r for r in csv.DictReader(f)}


def check_published(plan: str, metrics: dict) -> int:
    """Every metric must equal its published value. Returns how many were compared."""
    row = published_runs()[PLANS[plan], SEED]
    if set(row) != set(metrics):
        raise SystemExit(f"{PLANS[plan]}: results/runs.csv has other columns than the runner")
    wrong = {k: (v, str(metrics[k])) for k, v in row.items() if v != str(metrics[k])}
    if wrong:
        raise SystemExit(f"{PLANS[plan]} seed {SEED} is not the published run: {wrong}")
    return len(row)


# --- Places on the avenue -------------------------------------------------------------------------

class Axis:
    """Metres along a centre line, for positions near it."""

    def __init__(self, points: list[tuple[float, float]]):
        self.points = [points[0]]
        for p in points[1:]:
            if hypot(p[0] - self.points[-1][0], p[1] - self.points[-1][1]) > 0.5:
                self.points.append(p)
        self.at = list(accumulate(
            (hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(self.points, self.points[1:])), initial=0.0))

    def metres(self, x: float, y: float, near: float | None = None) -> float:
        """Closest point of the line. `near` limits the search to 60 m around an earlier result."""
        first, last = 0, len(self.at) - 1
        if near is not None:
            first = max(0, bisect_right(self.at, near - 60.0) - 1)
            last = min(last, bisect_left(self.at, near + 60.0))
        best = (float("inf"), 0.0)
        for i in range(first, last):
            (ax, ay), (bx, by) = self.points[i], self.points[i + 1]
            length = self.at[i + 1] - self.at[i]
            u = ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / length**2
            u = min(1.0, max(0.0, u))
            best = min(best, (hypot(ax + u * (bx - ax) - x, ay + u * (by - ay) - y), self.at[i] + u * length))
        return best[1]


def read_avenue() -> tuple[dict, sumolib.net.Net, Axis, list[int]]:
    """Topology, road network, axis and the two ends of the drawing."""
    topo = json.loads(TOPO_FILE.read_text(encoding="utf-8"))
    net = sumolib.net.readNet(str(NET_FILE))
    axis = Axis([p[:2] for e in topo[SPINES["nb"]["bus"]] for p in net.getEdge(e).getShape()])
    route = topo[SPINES["nb"]["car"]]
    ends = [round(axis.metres(*net.getEdge(route[i]).getShape()[i][:2])) for i in (0, -1)]
    return topo, net, axis, ends


def stop_lines(net, topo: dict, axis: Axis, direction: str, user: str) -> list[dict]:
    """Every stop line that cars or busway buses meet, with the signal links of the way ahead."""
    nine = {t["tls_id"]: f"S{i:02d}" for i, t in enumerate(topo["corridor_tls"], 1)}
    edges = topo[SPINES[direction][user]]
    found = []
    for edge, following in zip(edges, edges[1:]):
        ahead = [c for c in net.getEdge(edge).getOutgoing().get(net.getEdge(following), []) if c.getTLSID()]
        if not ahead:
            continue
        tls, links = ahead[0].getTLSID(), sorted(c.getTLLinkIndex() for c in ahead)
        at = axis.metres(*net.getEdge(edge).getShape()[-1][:2])
        # Joined junctions have pockets a few metres long. Keep the line that drivers meet first.
        if any(f["tls"] == tls and abs(f["at"] - at) < 60.0 for f in found):
            continue
        found.append({"tls": tls, "links": links, "id": nine.get(tls, tls), "for": user, "edge": edge, "at": at})
    return found


def signal_programs(raw: Path, plan: str) -> dict[str, ET.Element]:
    """The program of every signal in a run: the plan's own, or the one in the road network."""
    files = NET_FILE, run_dir(raw, plan) / "tls.add.xml"
    return {e.get("id"): e for f in files for e in ET.parse(f).getroot().iter("tlLogic")}


def red_in_cycle(program: ET.Element, links: list[int]) -> tuple[float, list[float]]:
    """Length of the cycle, and [start, end) of its red counted from 07:00: no link is green or yellow."""
    ends = list(accumulate((float(p.get("duration")) for p in program), initial=float(program.get("offset"))))
    cycle = ends[-1] - ends[0]
    reds = []
    for phase, start, end in zip(program, ends, ends[1:]):
        if not all(phase.get("state")[k] in "rR" for k in links):
            continue
        if reds and abs(reds[-1][1] - start) < 1e-6:
            reds[-1][1] = end
        else:
            reds.append([start, end])
    if len(reds) == 2 and abs(reds[1][1] - reds[0][0] - cycle) < 1e-6:  # One red across the end of the cycle
        reds = [[reds[1][0], reds[1][1] + reds[0][1] - reds[0][0]]]
    if len(reds) != 1:
        raise ValueError(f"{program.get('id')} has {len(reds)} reds in one cycle and the page draws one")
    start = (reds[0][0] - MEASURE_START_S) % cycle
    return round(cycle, 1), [round(start, 1), round(start + reds[0][1] - reds[0][0], 1)]


def read_signal(stop_line: dict, programs: dict[str, dict[str, ET.Element]]) -> dict:
    cycles, reds = zip(*(red_in_cycle(programs[p][stop_line["tls"]], stop_line["links"]) for p in PLANS))
    if len(set(cycles)) > 1:
        raise ValueError(f"{stop_line['id']} has cycles of {cycles} s and the page moves reds within one length")
    return {
        "id": stop_line["id"], "for": stop_line["for"], "edge": stop_line["edge"], "at_m": round(stop_line["at"]),
        "cycle_s": cycles[0], "red_s": dict(zip(PLANS, reds)),
    }


# --- Vehicles -------------------------------------------------------------------------------------

def kind(vehicle: str) -> str:
    name = vehicle.removeprefix("wu_")
    for prefix, k in (("trolley_", "trunk"), ("bus_", "bus"), ("cross_", "side")):
        if name.startswith(prefix):
            return k
    return "turn" if "_turn_" in name else "car"


def counts(vehicle: str) -> bool:
    """Trips along the avenue that start from 07:00 to 08:00."""
    return not vehicle.startswith("wu_") and kind(vehicle) != "side"


def read_lines(raw: Path, plan: str, topo: dict, axis: Axis) -> dict[str, dict[str, dict]]:
    """Every vehicle's time, place and state, second by second, while it is on the avenue."""
    road = {e: d for d, users in SPINES.items() for name in users.values() for e in topo[name]}
    boarding = defaultdict(list)
    for s in ET.parse(run_dir(raw, plan) / "stations.xml").getroot().iter("stopinfo"):
        boarding[s.get("id")].append((float(s.get("started")), float(s.get("ended"))))

    stretches: dict[str, list[dict]] = defaultdict(list)  # Each one is spent on one side of the avenue
    current: dict[str, dict] = {}
    with (run_dir(raw, plan) / "positions.csv").open(encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter=";"):
            vid, lane = row["vehicle_id"], row["vehicle_lane"]
            if not lane:  # An empty step, or a person on foot
                continue
            here = current.get(vid)
            if lane.startswith(":"):  # Inside a junction a vehicle still belongs to the road it came from
                if here is None:
                    continue
            else:
                direction = road.get(lane.rsplit("_", 1)[0])
                if here is None or here["direction"] != direction:
                    current.pop(vid, None)
                    if direction is None:
                        continue
                    here = current[vid] = {"direction": direction, "t": [], "y": [], "state": [], "at": None}
                    stretches[vid].append(here)
                here["on_road"] = len(here["t"]) + 1
            t, speed = float(row["timestep_time"]), float(row["vehicle_speed"])
            at = (float(row["vehicle_x"]), float(row["vehicle_y"]))
            y = here["y"][-1] if at == here["at"] else axis.metres(*at, near=here["y"][-1] if here["y"] else None)
            here["at"] = at
            here["t"].append(int(t) - MEASURE_START_S)
            here["y"].append(y)
            here["state"].append(
                BOARDING if any(a <= t < b for a, b in boarding.get(vid, ())) else STANDING if speed < STANDING_MS else MOVING)

    lines: dict[str, dict[str, dict]] = {d: {} for d in SPINES}
    for vid, parts in stretches.items():
        for part in parts:
            n = part["on_road"]  # Without the last junction, where it turned off
            furthest = max if part["direction"] == "nb" else min
            y = list(accumulate(part["y"][:n], furthest))
            if n < 3 or abs(y[-1] - y[0]) < SHORTEST_LINE_M:
                continue
            if vid in lines[part["direction"]]:
                raise ValueError(f"{vid} drives the same side of the avenue twice")
            lines[part["direction"]][vid] = {"t": part["t"][:n], "y": y, "state": part["state"][:n]}
    return lines


def places_stood(line: dict) -> int:
    """In how many places along the avenue a vehicle stands still."""
    count, last = 0, None
    for y, state in zip(line["y"], line["state"]):
        if state == STANDING:
            count += last is None or abs(y - last) >= SAME_PLACE_M
            last = y
    return count


def simplify(points: list[tuple[int, float]]) -> list[tuple[int, float]]:
    """Ramer-Douglas-Peucker, with the distance measured in metres at the same second."""
    (t0, y0), (t1, y1) = points[0], points[-1]
    off = [abs(y - (y0 + (y1 - y0) * (t - t0) / max(t1 - t0, 1))) for t, y in points]
    k = max(range(len(points)), key=off.__getitem__)
    if off[k] <= TOLERANCE_M:
        return [points[0], points[-1]]
    return simplify(points[:k + 1])[:-1] + simplify(points[k:])


def digits(number: int) -> str:
    if number < 0:
        raise ValueError("Lines only go forward")
    out = ""
    while number > 31:
        out += DIGITS[number & 31 | 32]
        number >>= 5
    return out + DIGITS[number]


def write_line(line: dict | None, axis_m: list[int]) -> str:
    """The text of one line, inside the drawing and from 07:00 on. "*" if nothing is left of it."""
    points = [
        (t, y, s) for t, y, s in zip(line["t"], line["y"], line["state"])
        if 0 <= t <= LAST_S and axis_m[0] - 1 <= y <= axis_m[1] + 1
    ] if line else []
    if len(points) < 2:
        return "*"
    t, y = points[0][0], round(points[0][1])
    text = digits(t) + digits(y)
    begin = 0
    for state, same in groupby(points, key=lambda p: p[2]):
        end = begin + len(list(same))
        stretch = [p[:2] for p in points[begin:end + 1]]  # Up to the first point of the next state
        begin = end
        if len(stretch) < 2:
            break
        for to_t, to_y in simplify(stretch)[1:] if state == MOVING else stretch[-1:]:
            mark = {MOVING: "", STANDING: ".", BOARDING: ","}[state]
            text += mark + digits(to_t - t) + digits(abs(round(to_y) - y))
            t, y = to_t, round(to_y)
    return text


# --- What the page needs --------------------------------------------------------------------------

def followed_car(cars: dict[str, dict], change: dict[str, float]) -> str | None:
    """
    The car that drives the whole avenue, enters from 07:20 to 07:30 and whose trip time changes by
    the amount closest to the median change of all cars. The first one if several are as close.
    """
    middle = statistics.median(change.values())
    ordinary = [
        (abs(change[vid] - middle), vid) for vid, line in cars.items()
        if vid in change and FOLLOW_FROM_S <= line["t"][0] < FOLLOW_TO_S
    ]
    return min(ordinary)[1] if ordinary else None


def build_directions(raw: Path) -> dict:
    """The "directions" of the file, from the raw output of both runs."""
    topo, net, axis, axis_m = read_avenue()
    lines = {p: read_lines(raw, p, topo, axis) for p in PLANS}
    summary = {
        p: {t.get("id"): t for t in ET.parse(run_dir(raw, p) / "tripinfo.xml").getroot().iter("tripinfo")}
        for p in PLANS
    }
    programs = {p: signal_programs(raw, p) for p in PLANS}
    last_s = max(line["t"][-1] for p in PLANS for d in SPINES for v, line in lines[p][d].items() if counts(v))
    moments = ceil(last_s / STANDING_STEP_S) + 1
    out = {}
    for direction in SPINES:
        signals = [
            read_signal(s, programs) for user in ("car", "bus") for s in stop_lines(net, topo, axis, direction, user)
        ]
        standing = {p: [0] * moments for p in PLANS}
        for p in PLANS:
            for line in lines[p][direction].values():
                for t, state in zip(line["t"], line["state"]):
                    if state == STANDING and t % STANDING_STEP_S == 0 and 0 <= t < moments * STANDING_STEP_S:
                        standing[p][t // STANDING_STEP_S] += 1

        here = {p: lines[p][direction] for p in PLANS}
        order = sorted(here["together"].keys() | here["wave"].keys(), key=lambda v: (
            min(here[p][v]["t"][0] for p in PLANS if v in here[p]), v))
        counted = {
            v: {
                "trip": {p: float(summary[p][v].get("duration")) for p in PLANS},
                "still": {p: float(summary[p][v].get("waitingTime")) for p in PLANS},
            }
            for v in order if counts(v) and all(v in here[p] for p in PLANS)
        }
        vehicles = {k: [] for k in ("car", "turn", "side", "trunk", "bus")}
        for v in order:
            drawn = [write_line(here[p].get(v), axis_m) for p in PLANS]
            if drawn == ["*", "*"]:
                continue
            facts = [round(x) for f in counted[v].values() for x in f.values()] if v in counted else []
            vehicles[kind(v)].append(" ".join(map(str, [v, *drawn, *facts])))

        trips, change = {}, {v: f["trip"]["wave"] - f["trip"]["together"] for v, f in counted.items()}
        for group, kinds in COUNTED.items():
            ids = [v for v in counted if kind(v) in kinds]
            trips[group] = {
                "count": len(ids),
                "sooner": sum(change[v] < 0 for v in ids),
                "later": sum(change[v] > 0 for v in ids),
                "same": sum(change[v] == 0 for v in ids),
                "median_trip_s": {p: statistics.median(counted[v]["trip"][p] for v in ids) for p in PLANS},
                "median_standing_s": {p: statistics.median(counted[v]["still"][p] for v in ids) for p in PLANS},
                "more_places": sum(places_stood(here["wave"][v]) > places_stood(here["together"][v]) for v in ids),
            }
        out[direction] = {
            "follow": followed_car(
                {v: here["together"][v] for v in counted if kind(v) == "car"},
                {v: c for v, c in change.items() if kind(v) in COUNTED["car"]}),
            "trips": trips,
            "signals": signals,
            "standing": standing,
            "vehicles": vehicles,
        }
    return out


def compare_all_runs() -> dict:
    """The same comparison for every published seed, to show how ordinary the drawn run is."""
    rows = published_runs()
    seeds = sorted(s for e, s in rows if e == PLANS["wave"])

    def change(field: str) -> list[float]:
        return [round(float(rows[PLANS["wave"], s][field]) - float(rows[PLANS["together"], s][field]), 1) for s in seeds]

    return {
        "seeds": seeds,
        "change_s": {d: {"car": change(f"car_{d}_mean_delay_s"), "bus": change(f"trolley_{d}_mean_delay_s")} for d in SPINES},
    }


def web_payload(raw: Path) -> str:
    data = {
        "seed": SEED,
        "plans": PLANS,
        "axis_m": read_avenue()[3],
        "standing_step_s": STANDING_STEP_S,
        "all_runs": compare_all_runs(),
        "directions": build_directions(raw),
    }
    text = json.dumps(data, indent=0, separators=(",", ":"), ensure_ascii=False)
    text = re.sub(r"\[[^][\"]*\]", lambda numbers: numbers[0].replace("\n", ""), text)  # One line per list of numbers
    return (
        "// Auto-generated by scripts/export_trajectories.py, which says what each field is\n"
        f"window.LINES_DATA = {text};\n"
    )


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp)
        with ProcessPoolExecutor(max_workers=2) as pool:
            for plan, metrics in zip(PLANS, pool.map(simulate, PLANS, [raw] * len(PLANS))):
                print(f"{PLANS[plan]} seed {SEED}: {check_published(plan, metrics)} values equal results/runs.csv")
        payload = web_payload(raw)
    WEB_DATA_JS.write_text(payload, encoding="utf-8")
    print(f"Exported {WEB_DATA_JS.relative_to(ROOT)} ({WEB_DATA_JS.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
