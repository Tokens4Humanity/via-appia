# Could a shorter walk to the bus stop make more people miss the bus?

The stop across the street can be closer in meters and farther away in minutes when the crossing signal closes just as a bus arrives.
This study tests that question at the Paraíso busway station (**Parada Metropolitana Paraíso**) in Santo André, where boarding passengers cross the avenue either from the western neighborhood sidewalk near Rua Airó or from the eastern park and state hospital side.

Open [`web/bus-stop.html`](../web/bus-stop.html) in a browser to vary walking pace, bus lateness, and crossing phase shift.
The summary lives in [`results/bus_stop_crossing_summary.json`](../results/bus_stop_crossing_summary.json), the 160 SUMO runs in [`results/bus_stop_crossing_runs.csv`](../results/bus_stop_crossing_runs.csv), and all 13,760 simulated bus stop timestamps in [`results/bus_stop_crossing_stops.csv`](../results/bus_stop_crossing_stops.csv).

![150-second cycle timing diagram at Parada Metropolitana Paraíso comparing northbound bus arrival waves, current East S04 timing, S04 shifted 75 s earlier, and the West S03 plus busway crossing.](figures/paraiso-timing.svg)

## Headline findings (Demonstrated, uncalibrated simulation)

Across 20 seeds (`42–61`, `160` SUMO runs, `0` collisions, `0` teleports, `0` unfinished trips), 4 walking paces (`0.75–1.20 m/s`), 15 curb-arrival lead times spanning one full 150 s cycle (`60–200 s`), and 5 bus lateness shifts (`-30` to `+120 s`; `222,000` northbound boarding trials per route and shift):

1. **A 28.5 m shorter legal walk misses far more buses.** Under the northbound green wave (`EXP-02`), a northbound rider on the **West curb** (`45.7 m`, crossing `S03` plus the median busway signal `6848385285`) misses **`43.9 ± 0.3%`** of scheduled departures and takes **`5.37 ± 0.04 min`** to board the same line (`3.19 ± 0.02 min` for any ABD bus). A rider standing on the **East sidewalk directly opposite the northbound shelter** must detour to `S04` (`74.2 m` legal walk vs `27.1 m` crow-flies), yet misses **`30.6 ± 0.1%`** and boards in **`4.47 ± 0.01 min`** (`2.53 ± 0.01 min` any ABD bus). The shorter West walk misses **`+13.3 ± 0.3 pp`** more buses and adds **`+53.9 ± 2.2 s`** (`+0.90 ± 0.04 min`) to board the same line (`+0.66 ± 0.01 min` any ABD bus). Under the unsynced baseline (`EXP-00`), the gap widens to **`41.7%` vs `23.4%`** (**`+18.3 ± 0.3 pp`**, **`+71.1 ± 2.0 s`**). In `EXP-02`, this West-curb disadvantage depends on the median busway light `6848385285` keeping SUMO's default `90 s` cycle (`5 s` walk): if that median light is synced or yield-controlled (`S03` only), West still misses more than East opposite in `EXP-00` (`30.4%` vs `23.4%`) but drops below it in `EXP-02` (`22.9%` vs `30.6%`).
2. **Even on the easier East curb, a 91 s red wall cuts off both northbound bus waves.** In `EXP-02`, northbound ABD buses arrive in two waves relative to `S04`'s cycle start: **Wave 1** (`51.7%`, `40–60 s`) and **Wave 2** (`40.4%`, `70–100 s`), with a `22.0 s` median dwell (`22.4 s` mean, `16–28 s` range). `S04`'s Walk phase opens at `91.4 s` (`46.6 s` steady green + `6.0 s` flashing red): Wave 1 has already departed, and although `47.4%` of buses depart after `91.4 s`, Wave 2 pulls away before a `38 s` walk (`41.3 m` at `1.1 m/s`) can finish at `129 s`. Overall East-curb misses average **`16.7%`** (`29.0%` when buses run on time; `32.5%` when `30 s` early).
3. **No single-side shift of `S04` is a free lunch: you either hurt southbound riders or break the northbound green wave.** Every shift keeps `S04`'s exact `46.6 s` walk, `6.0 s` flashing red, `3.0 s` yellow, and `3.0 s` all-red inside the 150 s cycle:
   - In **`EXP-00`** (all lights start together), shifting `S04` **`-45 s`** cuts northbound East-curb misses from `14.0%` to **`7.0%`** (**`-7.1 ± 0.3 pp`**, `-21.1 ± 1.6 s` same-line wait; on-time misses drop `20.2% → 5.9%`), costing **`+17.3 ± 10.0 s`** per northbound car (`+3.10 ± 1.80 veh-h`, person-hours `+3.84 ± 3.88 h` crossing zero). **However, southbound East-curb misses worsen by `+4.0 ± 0.2 pp`** (`37.9% → 41.9%`, or **`+6.0 ± 0.3 pp`** if the median busway signal is synced), because pulling `S04` earlier for northbound arrivals pushes it out of phase with southbound arrivals (44 buses/h).
   - In **`EXP-02`** (northbound green wave), shifting `S04` **`-30 s`** uses free vehicle slack (`-0.18 ± 1.26 veh-h`, `-0.9 ± 7.0 s` NB car) but misses the waves (`+1.2 ± 0.2 pp` NB East, **`+4.5 ± 0.1 pp` SB East**). Shifting `S04` **`-75 s`** puts the `46.6 s` Walk window at `16.4–63.0 s` before both northbound waves — slashing NB East misses **`16.7% → 9.8%`** (**`-6.8 ± 0.3 pp`**, on-time **`29.0% → 4.9%`**, saving `96 s` on time) while leaving SB East nearly flat (`-0.3 ± 0.2 pp`; `+1.3 ± 0.2 pp` S04-only) — **but breaks the northbound green wave**, adding **`+18.84 ± 1.17 veh-h`**, **`+105.1 ± 6.5 s` per northbound car**, and **`+31.07 ± 3.32` mid-occupancy person-hours**. Mixed-lane bus delay (route 196) rises `0.30 → 0.46 h`, while segregated ABD bus delay stays nearly flat (`2.36 → 2.39 h`).
   - **Dwell-time sensitivity on shift size:** These exact shift amounts (`−45 s` in `EXP-00`, `−75 s` in `EXP-02`) reflect the model's assumed `16–28 s` stop dwell (`22 s` median). In an independent 240-run dwell check by `@PAMF2` (`−8 s` short dwell `8–20 s` and `+15 s` long dwell `31–43 s`), both Finding 1 (shorter West walk misses more) and Finding 3 (no free lunch) hold across every dwell, while the best shift size moves (`EXP-00 −45 s` flips from `−7.1` to `+3.2 pp` at long dwell; `EXP-02 −75 s` flips from `−6.8` to `+1.3 pp` at short dwell) because upstream station dwell shifts when buses reach Paraíso inside the `150 s` cycle.

## Observed geometry vs. assumed timings

| Route to Parada Paraíso | Legal walk | Crossings & signals | `EXP-02` missed | `EXP-02` same line | `EXP-02` any ABD | Mean signal wait |
| --- | ---: | --- | ---: | ---: | ---: | ---: |
| NB East curb (Parque Central / Hospital) | `41.3 m` | `1` (`S04`: `46.6 s` walk / `150 s`) | `16.7 ± 0.1%` | `3.48 ± 0.01 min` | `1.98 ± 0.01 min` | `35.5 s` |
| NB East sidewalk opposite shelter (`27.1 m` straight across) | `74.2 m` | `1` (`S04`, `32.9 m` sidewalk approach + crossing) | `30.6 ± 0.1%` | `4.47 ± 0.01 min` | `2.53 ± 0.01 min` | `35.7 s` |
| NB West curb (Rua Airó, published SUMO net) | `45.7 m` | `2` (`S03` `14.9 s` + busway `6848385285` `5.0 s / 90 s`) | `43.9 ± 0.3%` | `5.37 ± 0.04 min` | `3.19 ± 0.02 min` | `110.3 s` |
| NB West curb sensitivity (busway light synced/yield, `S03` only) | `45.7 m` | `1` (`S03`: `14.9 s` walk / `150 s`) | `22.9 ± 0.2%` | `3.89 ± 0.02 min` | `2.35 ± 0.01 min` | `60.8 s` |
| SB West curb (Rua Airó, direct south path) | `36.4 m` | `1` (`S03`: `14.9 s` walk / `150 s`) | `20.5 ± 0.2%` | `3.76 ± 0.01 min` | `2.26 ± 0.01 min` | `61.1 s` |
| SB East curb (Parque Central, published SUMO net) | `65.2 m` | `2` (`S04` `46.6 s` + busway `6848385285` `5.0 s / 90 s`) | `39.1 ± 0.1%` | `5.06 ± 0.01 min` | `2.99 ± 0.00 min` | `79.8 s` |
| SB East curb sensitivity (busway light synced/yield, `S04` only) | `65.2 m` | `1` (`S04`: `46.6 s` walk / `150 s`) | `21.7 ± 0.1%` | `3.84 ± 0.01 min` | `2.31 ± 0.01 min` | `35.6 s` |

**Important model disclosure on signal `6848385285`:** The published `v0.6` SUMO network leaves the median Corredor ABD crossing at Parada Paraíso (node `6848385285`) on SUMO's default `90 s` cycle (`5.0 s` walk, `5.0 s` all-red pedestrian clearance, `offset=0`). Because `gcd(150, 90) = 30 s`, the two cycles phase-lock every three 150 s cycles. Sweeping `6848385285`'s arbitrary offset across `0–80 s` (in `10 s` steps) moves NB West misses across **`36.2%–44.6%`** (`92.5–112.9 s` signal wait) in `EXP-02` and **`41.7%–51.3%`** (`91.2–112.8 s`) in `EXP-00` — higher than the `74.2 m` East opposite walk (`30.6%` / `23.4%`) at **every** offset. Even if the median crossing is synced or yield-controlled (`S03` only), West (`45.7 m`) still misses more than the `74.2 m` East opposite walk in `EXP-00` (`30.4%` vs `23.4%`, `+7.0 ± 0.3 pp`) while dropping below it in `EXP-02` (`22.9%` vs `30.6%`, `-7.7 ± 0.3 pp`). Checking whether that median busway light runs on its own timer is step 3 of the resident field check below.

## Who gained and who waited when `S04` shifted earlier

All numbers are paired 20-seed differences (`shifted − current`, seeds `42–61`) with 95% Student-t intervals (`df = 19`, `t = 2.093`).

| Plan & `S04` shift | NB East missed | NB East same-line | SB East missed | NB car delay | All veh-hours | Person-hours (mid) | Ped mean wait |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `EXP-00` (`−30 s`) | `-6.0 ± 0.3 pp` | `-20.3 ± 1.5 s` | `+1.8 ± 0.1 pp` | `+11.0 ± 8.0 s` | `+1.95 ± 1.45 h` | `+1.79 ± 3.37 h` | `-0.2 ± 0.5 s` |
| `EXP-00` (`−45 s`) | `-7.1 ± 0.3 pp` | `-21.1 ± 1.6 s` | `+4.0 ± 0.2 pp` | `+17.3 ± 10.0 s` | `+3.10 ± 1.80 h` | `+3.84 ± 3.88 h` | `-0.1 ± 0.6 s` |
| `EXP-00` (`−75 s`) | `-1.5 ± 0.3 pp` | `+1.8 ± 1.4 s` | `+8.0 ± 0.2 pp` | `+8.9 ± 7.8 s` | `+1.55 ± 1.42 h` | `+1.58 ± 3.33 h` | `-0.4 ± 0.5 s` |
| `EXP-02` (`−30 s`) | `+1.2 ± 0.2 pp` | `+7.7 ± 0.9 s` | `+4.5 ± 0.1 pp` | `-0.9 ± 7.0 s` | `-0.18 ± 1.26 h` | `+0.07 ± 3.76 h` | `-0.0 ± 0.5 s` |
| `EXP-02` (`−45 s`) | `-0.3 ± 0.3 pp` | `+2.0 ± 1.2 s` | `+2.3 ± 0.2 pp` | `+29.2 ± 5.4 s` | `+5.26 ± 0.96 h` | `+9.22 ± 3.26 h` | `-0.1 ± 0.6 s` |
| `EXP-02` (`−75 s`) | `-6.8 ± 0.3 pp` | `-25.2 ± 1.2 s` | `-0.3 ± 0.2 pp` | `+105.1 ± 6.5 s` | `+18.84 ± 1.17 h` | `+31.07 ± 3.32 h` | `-0.1 ± 0.5 s` |

If the median busway signal is synced (`S04` only), southbound East-curb misses rise even more sharply under the small shifts: `+5.0 ± 0.1 pp` (`EXP-00 −30 s`), `+6.0 ± 0.3 pp` (`EXP-00 −45 s`), `+4.7 ± 0.1 pp` (`EXP-02 −30 s`), `+5.8 ± 0.2 pp` (`EXP-02 −45 s`), and `+1.3 ± 0.2 pp` (`EXP-02 −75 s`).

## Walking pace and bus lateness

### Walking pace (`EXP-02`, current `S04`, averaged across bus lateness)

| Walking speed | East curb (`41.3 m`) | East opposite (`74.2 m`) | West curb (`45.7 m`) |
| --- | ---: | ---: | ---: |
| `0.75 m/s` (older-adult avg) | `20.2%` (`3.72 min`) | `40.3%` (`5.14 min`) | `49.5%` (`5.76 min`) |
| `0.90 m/s` (older-adult design) | `17.2%` (`3.53 min`) | `32.6%` (`4.61 min`) | `45.6%` (`5.49 min`) |
| `1.10 m/s` (corridor default) | `14.8%` (`3.36 min`) | `25.5%` (`4.14 min`) | `41.0%` (`5.17 min`) |
| `1.20 m/s` (CONTRAN manual) | `14.4%` (`3.32 min`) | `23.9%` (`4.01 min`) | `39.5%` (`5.06 min`) |

Slower walkers (`0.75 m/s`) pay a steeper penalty on the longer East opposite detour (`+16.4 pp` vs `1.20 m/s`), yet even at `0.75 m/s` the shorter West curb still averages `9.2 pp` more missed buses than the `74.2 m` East opposite path.

### Bus lateness (`EXP-02`, East curb `41.3 m`, averaged across walking paces)

| Bus lateness vs schedule | Current `S04` (`0 s`) | `S04` shifted `−45 s` | `S04` shifted `−75 s` |
| --- | ---: | ---: | ---: |
| `−30 s` early | `32.5%` (`3.44 min`) | `53.0%` (`4.95 min`) | `42.4%` (`4.35 min`) |
| `0 s` on time | `29.0%` (`3.77 min`) | `26.3%` (`3.74 min`) | `4.9%` (`2.17 min`) |
| `+30 s` late | `16.7%` (`3.47 min`) | `2.8%` (`2.50 min`) | `1.1%` (`2.32 min`) |
| `+60 s` late | `5.2%` (`3.13 min`) | `0.0%` (`2.72 min`) | `0.8%` (`2.80 min`) |
| `+120 s` late | `0.0%` (`3.60 min`) | `0.0%` (`3.67 min`) | `0.0%` (`3.66 min`) |

A shift tuned for on-time and late buses does not help every arrival equally: in `EXP-02`, `S04 −75 s` cuts on-time misses from `29.0%` to `4.9%` (`−96 s`), but **worsens early (`−30 s`) buses from `32.5%` to `42.4%`** because an early Wave 1 bus slips ahead of `S04`'s `16.4 s` opening. Switching from corridor-wide lateness to single-bus lateness leaves missed-bus rates identical, same-line boarding times within `0.02–0.09 min`, and any-bus boarding times within `0.02–0.33 min`.

## How a resident can verify this in 10 minutes

Stand on the **Parque Central / Hospital Estadual Mário Covas** sidewalk at the Av. Pereira Barreto signalized crosswalk (`S04`) between **07:00 and 08:00** on a weekday. No video of faces or license plates is needed — only a phone stopwatch and a notepad:

1. **Measure `S04` (5 cycles):** Start a lap timer when the pedestrian Walk light turns steady green. Note total cycle length (green-to-green), steady Walk duration, and flashing-red duration.
2. **Time northbound ABD buses and door dwell against Walk-green:** Reset a lap each time `S04` Walk turns green. Log the second each northbound trolleybus/bus (`285`, `286`, `287`) opens and closes its doors (door-open to door-close dwell at Paraíso — and, if possible, at the three upstream ABD stations before it, since upstream dwell shifts which phase window buses arrive in), plus how long it takes you to walk from the East curb to the platform (`~35–55 s`).
3. **Check the Rua Airó side and median busway light (5 cycles):** Cross to the West curb. Note `S03`'s Walk duration and whether the median busway crosswalk switches together with `S03`/`S04` or runs on a separate timer.

If you log those 10 minutes and post them on Issue #9 (or once Santo André DET answers e-SIC protocol `#12001820269`), we can replace the assumed timings in `src/signals.py` and re-run this script immediately.

## Method, safety and limits

- **Observed vs. assumed:** Road and crosswalk geometry (`data/raw/pereira_barreto.osm`), platform coordinates, and weekday 07:00–08:00 bus schedules (`data/processed/artesp_corridor_buses.json`) are **observed**. Signal timings, bus stop dwell (`16–28 s`, median `22 s`), car volumes (`1,940/h`), pedestrian volumes (`240/h`), and bus occupancies are **uncalibrated assumptions** pending DET e-SIC `#12001820269`.
- **SUMO vs. GTFS/OSM platform offset:** In the published `v0.6` SUMO network (`data/processed/corridor_topology.json`), the northbound Parada Paraíso stop is snapped to lane `722001118#3_1` (`endPos = 491.3 m`), which sits `31.3 m` south (upstream) of node `6848385285` — roughly `50 m` upstream of the observed GTFS stop `336` / OSM shelter `6848385286` north of the crossing. Pedestrian walking lengths are measured to the observed GTFS/OSM shelters; bus dwell timestamps come from the published `v0.6` SUMO stop without altering `net/pereira_barreto.net.xml`.
- **Legal crossing & boarding rules:** Riders may start crossing only during steady green Walk (never during flashing red, per CONTRAN Vol. V). A rider misses their target scheduled bus if platform arrival exceeds its last stopped second in SUMO (`dep_s + lateness`), and boards the earliest eligible bus (same route or any ABD trunk route) departing at or after platform arrival.
- **Schedule anchoring & RNG sensitivity:** Curb departure `t_start = sched_dep − lead` is anchored symmetrically to each run's own simulated bus departure (`anchor_mode="self"`) so SUMO's single global RNG stream does not inject cross-cycle jitter into unchanged crossings (such as West curb) when `S04` shifts. Re-anchoring shifted runs to `shift=0` departures (`anchor_mode="base"`, recorded in `bus_stop_crossing_summary.json`) raises shifted `EXP-02` NB East misses by `+1.1` to `+1.6 pp` (`9.8%` vs `11.5%` at `−75 s`) and `EXP-00` by `+0.2` pp, leaving every qualitative conclusion unchanged.
- **Safety:** Every one of the 160 runs finished with `0` collisions (`--collision.check-junctions true`), `0` teleports, `0` unfinished trips, and `0` uninserted vehicles. All 40 unshifted runs (`EXP-00` and `EXP-02` at `shift=0`) repeat `results/runs.csv` bit-for-bit (`tests/test_bus_stop_crossing.py`).
- **Limits:** Does not model mid-block jaywalking, passenger queues delaying bus doors, or dynamic bus-to-signal priority at `S04` (only static phase-offset shifts). Walking speed is held constant per trial rather than drawn from a population mix.

## Reproduce

```bash
cd simulations/santo-andre-pereira-barreto
uv run python scripts/bus_stop_crossing.py --summary   # rebuild JSON, SVG and web data (~35 s)
uv run python scripts/bus_stop_crossing.py             # re-run all 160 SUMO simulations + summary
uv run pytest -q tests/test_bus_stop_crossing.py
```
