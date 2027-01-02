# Timing the crossings for slower walkers

The published plans (`EXP-00..08`) work out the flashing red of every crossing for someone who walks at `1.1 m/s`.
Many older people walk more slowly.
This test asks what a slower pace means at each signal, and what it costs the avenue to give more time.

Open [`web/crossing.html`](../web/crossing.html) in a browser to pick a pace and a signal.
The numbers are in [`results/walking_speed_summary.json`](../results/walking_speed_summary.json) and the runs are in [`results/walking_speed_runs.csv`](../results/walking_speed_runs.csv).

## What we found

**1. The pedestrian signal runs out first. Cross traffic comes later.**
After the flashing red, the plan keeps everyone waiting for the yellow and the all-red.
On foot, this is a steady red, and it is 6 to 13 s long wherever cross traffic follows directly.
Because of it, someone who steps off at the very end of the walk signal is across before cross traffic gets green at `0.68 m/s` or faster, at each of the 34 crossings.
The [survey we use](#where-the-walking-speeds-come-from) does not say, in its abstract, how many older people walk more slowly than `0.68 m/s`.

The tightest crossing is `S07`.
At `0.75 m/s` there, that person still has `3.9 m` to go when the flashing red ends, and finishes `1.9 s` before cross traffic gets green.
At the same pace, someone who steps off when the walk signal starts is across before the flashing red ends, at every crossing.

The margin comes from the yellow and the all-red in the study's plans.
The national manual asks for at least 1 s of all-red, so a plan on the street can leave less.
We do not have the timings on the avenue.

**A crossing here is not the whole avenue.**
The simulated network splits the avenue into separate crossings, and "across" means the end of one of them.
At `S01`, `S05`, `S06` and `S09` those parts get their walk signals at different times, so the whole way over takes more than one.
At `S03` the same is true of one side of the avenue and the access road next to it.
The gaps between them can be narrow: `0.3 m` at `S01` and no gap at `S03`.
At `S07` the network covers one side of the avenue and the busway in both directions, `13.6 m`.
The [marked crossing on OpenStreetMap](https://www.openstreetmap.org/way/738985916) goes on over the other side of the avenue.

**2. The slower plan needs a longer cycle, and costs each car about 8 s per trip.**
We timed every crossing for `0.9 m/s` instead of `1.1 m/s`.
`S05` then needs a cycle of at least `154 s`, which does not fit in the study's `150 s`.
All signals share one cycle, so the slower plan runs every signal at `155 s`, the shortest cycle in steps of 5 s that fits.

To see what the longer cycle does on its own, we ran the same hour with three plans and the same 20 seeds:

| Plan | Crossings timed for | Cycle |
|---|---:|---:|
| Published | `1.1 m/s` | `150 s` |
| Longer cycle only | `1.1 m/s` | `155 s` |
| Slower pace | `0.9 m/s` | `155 s` |

The total is the slower plan minus the published one.
It has two parts: what the longer cycle changes, and what the longer crossing times change once the cycle is `155 s`.

| Extra time with crossings timed for `0.9 m/s` | `EXP-00`, all signals start together | `EXP-02`, green wave |
|---|---:|---:|
| **Each car, time lost per trip** | **`+7.8 ± 5.2 s`** | **`+7.5 ± 4.0 s`** |
| - from the longer cycle | `-11.7 ± 3.1 s` | `-1.9 ± 3.7 s` |
| - from the longer crossing times | `+19.5 ± 4.0 s` | `+9.4 ± 4.0 s` |
| **Each bus passenger, time lost per trip** | **`+10.1 ± 2.5 s`** | **`+43.0 ± 2.7 s`** |
| - from the longer cycle | `-0.9 ± 2.7 s` | `+35.9 ± 2.7 s` |
| - from the longer crossing times | `+11.1 ± 1.8 s` | `+7.1 ± 2.6 s` |
| **Each person on foot, mean wait** | **`+3.3 ± 1.7 s`** | **`+2.2 ± 2.0 s`** |
| - from the longer cycle | `+2.5 ± 1.8 s` | `+1.5 ± 1.8 s` |
| - from the longer crossing times | `+0.8 ± 0.6 s` | `+0.7 ± 0.6 s` |

These are means of the seed-by-seed difference with 95% Student-t intervals.
A change smaller than its interval is too small to tell from zero.
The parts can miss the total by `0.1 s` because of rounding.

- **The longer crossing times cost time in every row.**
  When all signals start together, each car pays more than each bus passenger, `19.5 s` and `11.1 s`.
  On the green wave the two are too close to tell apart.
  People on foot wait less than 1 s longer on average.
- **The longer cycle helps cars when all signals start together.**
  At `S05`, changing from one movement to the next takes `69 s` of every cycle, whatever its length.
  Other movements keep their green during 43 of them.
  The 5 s more all go to the green phases, which get `86 s` instead of `81 s`.
  That is probably why each car loses `11.7 s` less.
  So `150 s` was not the best cycle for cars there, and the total would be higher against a published plan of `155 s`.
- **Most of the bus cost on the green wave comes from the longer cycle.**
  It is `35.9 s` of the `43.0 s`.
  Read this figure with care.
  The buses follow one timetable in all 20 seeds, and 42 of the 86 trunk buses are on routes that leave every 300, 600 or 1,200 s.
  Those are exact multiples of `150 s` but not of `155 s`.
  In the published plan, each of these routes departs at the same moment of the cycle every time.
  With another cycle it does not, and the intervals do not cover that.

A plan for `0.9 m/s` still does not cover most people in the survey: `69.7%` walked more slowly than that.
At `S07` it makes the flashing red 16 s instead of 13 s.
The person at `0.75 m/s` who steps off at the last moment then has `1.6 m` to go when it ends, instead of `3.9 m`.

The bus figure also depends on one crossing at `S09`.
The network draws it at a slant, `32.4 m` long.
Its line on [OpenStreetMap](https://www.openstreetmap.org/way/754423611) is `14.2 m` long.
That line runs from the middle of one branch of Av. Lauro Gomes to the middle of the other, with an island between them.
From kerb to kerb the walk is longer.
With half a branch more at each end, at the network's 3.2 m per lane, it would be about `21 m`.
We repeated the runs with that crossing timed for `14.2 m`, so the two sets of runs are a low and a high case:

| Extra time, with the `S09` crossing timed for `14.2 m` | `EXP-00` | `EXP-02` |
|---|---:|---:|
| **Each car, time lost per trip** | **`+7.1 ± 3.3 s`** | **`+9.1 ± 3.6 s`** |
| - from the longer cycle | `-12.1 ± 3.6 s` | `+0.1 ± 3.2 s` |
| - from the longer crossing times | `+19.2 ± 3.3 s` | `+9.0 ± 2.4 s` |
| **Each bus passenger, time lost per trip** | **`-2.1 ± 2.9 s`** | **`+30.8 ± 1.8 s`** |
| - from the longer cycle | `-17.1 ± 2.3 s` | `+20.1 ± 1.6 s` |
| - from the longer crossing times | `+15.0 ± 3.0 s` | `+10.6 ± 1.6 s` |
| **Each person on foot, mean wait** | **`+3.0 ± 1.5 s`** | **`+2.1 ± 1.9 s`** |
| - from the longer cycle | `+2.7 ± 1.7 s` | `+1.6 ± 1.7 s` |
| - from the longer crossing times | `+0.3 ± 0.5 s` | `+0.4 ± 0.5 s` |

The car totals barely move.
The bus total falls to no clear change in `EXP-00` and to `+30.8 s` in `EXP-02`.
The part from the longer crossing times is steadier: `7` to `15 s` for each bus passenger in all four cases.
With `14.2 m`, it is not clear in either plan that cars pay more of it than bus passengers.

In all 240 runs every trip finished and no run had a teleport.
One run had a collision: the slower plan in `EXP-00` with the `S09` crossing timed for `14.2 m`, seed 53.
A person on foot walked into a car standing still on a crossing at `S08`.

**3. `150 s` has room for `1.0 m/s`, and `155 s` has room for `0.9 m/s`.**
The table shows the shortest cycle, in seconds, that keeps every minimum green, clearance, yellow and all-red.
Bold cycles do not fit in 150 s.

| Signal | `1.2 m/s` | `1.1 m/s` | `1.0 m/s` | `0.9 m/s` | `0.8 m/s` | `0.7 m/s` |
|---|---:|---:|---:|---:|---:|---:|
| `S01` | `86` | `89` | `93` | `97` | `100` | `108` |
| `S02` | `49` | `49` | `49` | `49` | `49` | `49` |
| `S03` | `74` | `74` | `76` | `78` | `78` | `83` |
| `S04` | `34` | `34` | `35` | `36` | `36` | `38` |
| `S05` | `144` | `147` | `150` | **`154`** | **`157`** | **`165`** |
| `S06` | `52` | `52` | `54` | `56` | `56` | `60` |
| `S07` | `74` | `75` | `76` | `78` | `79` | `82` |
| `S08` | `63` | `64` | `66` | `69` | `70` | `75` |
| `S09` | `118` | `121` | `128` | `135` | `140` | **`154`** |

`S05` is the limit.
At `1.0 m/s` it needs all of the 150 s.
At `0.9 m/s` it needs `154 s`, and at `0.85 m/s` it needs `157 s`, which does not fit in 155 s either.
`S02` has no crossing on the map.
The slanted crossing inflates `S09`.
Timed for `14.2 m`, it needs `104 s` at `1.1 m/s`, `115 s` at `0.9 m/s` and `128 s` at `0.7 m/s`.

## Where the walking speeds come from

- **Older people in São Paulo.**
  In a probability sample of 1,191 people aged 60 or over, measured in 2010, `95.7%` walked more slowly than `1.1 m/s` and `69.7%` more slowly than `0.9 m/s`.
  Source: Duim, Lebrão, Duarte and Antunes, [*Innovation in Aging*, 2017](https://doi.org/10.1093/geroni/igx004.3170) (abstract, free to read at [Europe PMC](https://europepmc.org/article/PMC/PMC6184423)).
  The full paper, in the [*Journal of Transport & Health*](https://doi.org/10.1016/j.jth.2017.02.001), is not open access and we have not read it.
  The average of `0.75 m/s` (`2.7 km/h`) comes from a [report by the research agency FAPESP](https://agencia.fapesp.br/in-sao-paulo-978-of-the-elderly-cant-cross-streets-in-time-for-traffic-lights/25343).
- **The national manual.**
  [CONTRAN's signal manual, Volume V, 2022](https://www.gov.br/transportes/pt-br/assuntos/transito/arquivos-senatran/docs/copy_of___05___MBST_Vol._V___Sinalizacao_Semaforica.pdf), page 78, sets the flashing red as a reaction time plus the crossing length divided by the walking speed.
  It says the usual values are `1.0 s` and `1.2 m/s`.
  Where people with reduced mobility cross often, or people are seen to walk more slowly, it asks for values measured on site.
- **The traffic code.**
  [Article 70](https://www.planalto.gov.br/ccivil_03/leis/l9503compilado.htm) gives people who have not finished crossing the right of way, even after the signal changes.

## Limits

- Car and pedestrian volumes, signal timings and bus occupancy are assumptions, as in the rest of this study.
  Bus passengers are weighted at 70 per northbound trunk bus, 40 southbound and 35 on other buses.
  The summary also has the low and high tiers.
- Only the signal times change.
  The people simulated on foot keep SUMO's usual pace, so the simulation measures the cost of the plan and says nothing about crashes.
- Crossing lengths come from the simulated network, which counts lanes of 3.2 m.
  Nobody has measured them on the street.
- The slanted crossing at `S09` is still walked at its full 32.4 m in the simulation.
  The `S09` table above changes only its signal time.
- The study adds no reaction time to the flashing red.
  With the manual's usual 1 s, the `0.68 m/s` above becomes `0.72 m/s`.
- We tried one longer cycle, the shortest that fits, and did not look for the best one.
- We have not separated the effect of the bus timetable from the effect of the longer cycle.
- The 150 s cycle is the study's own choice.
  Page 79 of the manual says a cycle should usually stay within 120 s, and at `S05` even `1.2 m/s` does not fit in that.
- Every number belongs to this version of the road network.
  If the network or the signal plans change, run the script again.

## Reproduce

```bash
uv run python scripts/walking_speed.py             # 240 runs, then the summary and the page data
uv run python scripts/walking_speed.py --summary   # Only the summary and the page data
uv run pytest -q tests/test_walking_speed.py
```

On the network as drawn, the 40 runs of the published plan repeat the published runs of `EXP-00` and `EXP-02`.
The test checks that they are equal, so a change to the network or the plans shows up there.
