# Traffic signal simulation for Pereira Barreto Avenue in Santo André (`v0.6`)

[![Santo André Traffic Lab interactive viewer](docs/figures/web-desktop.png)](https://patrickpassosb.github.io/santo-andre-traffic/web/?lang=en)

Can we cut rush-hour traffic on Av. Pereira Barreto without building a single new lane — and without pushing jams onto neighboring streets or slowing down Corredor ABD trolleybuses?

This repository is an open Eclipse SUMO simulation of the real **2.4 km corridor** from Av. Ramiro Colleoni / Rua Caminho do Pilar to Av. Lauro Gomes in **Santo André, SP, Brazil**, built for [Tokens4Humanity Discussion #2](https://github.com/orgs/Tokens4Humanity/discussions/2) and hardened through three independent read-only adversarial reviews.

- [Open interactive viewer (English)](https://patrickpassosb.github.io/santo-andre-traffic/web/?lang=en)
- [Open interactive viewer (Portuguese)](https://patrickpassosb.github.io/santo-andre-traffic/web/?lang=pt)

The viewer still shows the `v0.5` results. The numbers below are from `v0.6`.

---

## Important scope note (methodology demo, not field timings yet)

Every percentage below compares against a **hypothetical baseline where all nine signals start together** (`150s` cycle, `0s` offset) using **assumed car and pedestrian volumes**. Official public-records request **LAI / e-SIC `#12001820269`** (filed `2026-12-26`, response due `2027-01-26`) requests Santo André's 51 PlanMob count stations, enforcement sensor data, and live signal plans so this model can be calibrated to field reality.

- **Real observed inputs:** OpenStreetMap road geometry (`2,638` edges, `9` active signals `S01..S09` + uncontrolled end node `S10`, one continuous Corredor ABD busway lane each way) and strictly filtered **ARTESP GTFS** weekday `07:00–08:00` bus schedules (`6` routes stopping directly on the corridor: trunk `285, 286, 287, 287PIR, 287UBUS` + mixed `196`, `93` departures/hour, real stations Pilar, Estela, Gilda, and Paraíso).
- **Known network & baseline caveats:** The busway has a single lane each way, so a trunk bus cannot pass another one at a station. Southbound buses join it at the `S01` exit. Also, `S05`'s 6-stage `150s` cycle spends ~69s on yellow and ITE red clearance, placing the reference close to capacity and amplifying percentage drops.
- **Unverified assumptions (awaiting DET):** Car volumes (`1,940/h`, including `760/h` cross-street cars and `16.7%` side-street turns), pedestrian volumes (`240/h` across all `8` pedestrian-signalized junctions, `0` unsignalized crossings), live timings, and occupancy weights (tested across 3 sensitivity tiers: `40/25`, `70/40`, and `110/60` passengers NB/SB, always alongside unweighted vehicle-hours).

---

## What changed in `v0.6`

**Southbound trunk buses now have their own lane.** Up to `v0.5` they ran among the cars, which the study listed as a known gap and put down to OpenStreetMap. The map does not mark that busway as one-way. North of `S08` it leaves out the `oneway` tag, gives most of the median two lanes, and has bus routes using it in both directions. SUMO's import settings treat a busway without that tag as one-way, so the network got only northbound lanes there. `net/import/` corrects this. [SOURCES.md](docs/SOURCES.md) lists the map data.

The number of trips, their departures, the seeds and the cycle length are the same as in `v0.5`. The signal plans are not: `S01`, `S02`, `S05`, `S06`, `S07` and `S09` have new ones. The stage rule changed in two ways. Southbound busway links now count as main road, as the northbound ones already did, and the two busway lanes may share a green at `S05`. Offsets are the same except in `EXP-03`, which computes them from the signal plans.

| Mean of 20 seeds | `v0.5` | `v0.6` |
|---|---:|---:|
| `EXP-00` vehicle-hours / person-hours lost | `131.5` / `564` | `99.8` / `467` |
| `EXP-00` trunk bus speed, northbound / southbound | `19.5` / `13.8 km/h` | `18.2` / `17.9 km/h` |
| Green wave (`EXP-02`), vehicle-hours / person-hours | `-24.6%` / `-26.7%` | `-36.3%` / `-17.9%` |
| More avenue green (`EXP-01`), vehicle-hours / person-hours | `-27.7%` / `-24.7%` | `-20.5%` / `-22.7%` |
| Wave + priority + stagger (`EXP-06`), vehicle-hours / person-hours | `-51.6%` / `-39.5%` | `-43.9%` / `-20.4%` |

The two southbound speeds are not directly comparable. The `v0.6` route is `3,205 m` instead of `2,773 m`, and the extra 433 m come after `S09`, the last signal. Up to `S09` the baseline goes from `12.4` to `15.2 km/h` and the green wave from `15.5` to `14.7 km/h` (10 seeds). Time lost is also counted against a lower speed on the busway, 40 km/h instead of 50. At mid occupancy that alone takes about 17 person-hours off every `v0.6` scenario.

The published `v0.5` results are kept in [`results/v0.5/`](results/v0.5/runs.csv).

---

## What holds and what depends on the import

Three choices in `v0.6` were made by hand, and they shape the signal plans:

- **A shared green at `S05`.** SUMO lists the two busway lanes as conflicting at `S05` only. They do not cross there and their centre lines stay 3.2 m apart, as at the other junctions, so the signal builder lets them share a green.
- **30 removed turns.** `netconvert` guesses 30 turns between the southbound bus lane and other lanes. No route in the study uses them, and with all of them the `S05` plan does not fit in `150s`.
- **Busway as main road.** Southbound busway links count as main road when the green is shared out. The northbound ones already did.

`scripts/import_sensitivity.py` undoes these choices and repeats five scenarios with 10 seeds (`42..51`). The four other cases are: no shared green at `S05`, only the 7 turns at `S05` removed, both of these together, and the busway not counted as main road. `Published import` means `v0.6` with all three choices. Person-hours are at mid occupancy.

| Seeds `42..51` | Published import | Four other cases | Same in every case? |
|---|---:|---:|---|
| All signals together (`EXP-00`), vehicle-hours lost | `102.2` | `92.4` to `251.8` | No |
| More avenue green (`EXP-01`) against it, person-hours | `-22.4%` | `-5.1%` to `-19.0%` | Yes, but the size changes |
| Combined plan (`EXP-06`) against it, person-hours | `-20.7%` | `-3.2%` to `-24.0%` | Yes, but the size changes |
| Combined plan against it, vehicle-hours | `-45.0%` | `-10.8%` to `-45.2%` | Yes, but the size changes |
| Green wave (`EXP-02`) against it, vehicle-hours | `-35.9%` | `-0.7%` to `-25.9%` | No: 1% to 3% without the shared green |
| Green wave against it, person-hours | `-17.8%` | `+0.2%` to `-7.0%` | No: no saving with only the `S05` turns removed |
| `EXP-01` minus `EXP-02`, person-hours | `-21.9 ± 9.1` | `-65.1 ± 10.1` to `+14.3 ± 11.0` | No: the wave is ahead with both changes together |
| `EXP-06` minus `EXP-01`, person-hours | `+8.3 ± 12.2` | `-76.8 ± 12.0` to `+34.7 ± 5.3` | No: ahead, level or behind |
| Bus priority on top of the wave (`EXP-04` minus `EXP-02`), person-hours | `+0.2 ± 4.6` | `-45.8 ± 10.3` to `-3.0 ± 13.5` | No: it saves some in two of the four |

**These hold in every case:** the cause of the missing lane, and that `v0.5` had no southbound lane north of `S08`. More avenue green and the combined plan lose less time than starting all signals together.

**These depend on the choices:** the size of every saving, whether the green wave saves time at all, and which plan loses the fewest person-hours. In the terms of the [charter](RESEARCH_CHARTER.md), that ranking is **Disputed**.

**What the bus lane itself does.** A fifth case keeps the published network and signals but leaves the southbound buses in the car lanes. The new network and signals alone cut `25.9 ± 4.0` vehicle-hours from the `v0.5` baseline, and the lane cuts another `6.8 ± 1.9`. In person-hours the lane changes the order of two plans. Without it the green wave is ahead of more avenue green by `25.5 ± 12.1`; with it the wave is behind by `21.9 ± 9.1`.

The full tables are in the [registry](experiments/registry.md#import-sensitivity-and-attribution). `EXP-03`, `EXP-05`, the `1.25×` scenarios and the random-offset test were run only with the published choices.

---

## What the simulation shows (`v0.6` · 20 seeds · 180 runs)

These numbers belong to the published import. [Their size depends on it](#what-holds-and-what-depends-on-the-import). Every experiment `EXP-00..06` keeps the exact same road network and the exact same **2,273 rush-hour trips** (`1,940` cars, `93` buses, `240` pedestrians). `EXP-08` is measured against its matched `1.25×` demand control (`EXP-07`).

1. **Syncing the 9 existing lights cuts delay in this network (`EXP-02`).** A 40 km/h northbound green wave with fair green splits cuts total vehicle-hours lost by **36.3%** (`99.8 → 63.6 h`) and person-hours by **17.9%**. Northbound Corredor ABD trolleybuses gain **+7.3%** (`18.2 → 19.5 km/h`), but southbound ones lose **2.6%** (`17.9 → 17.4 km/h`). Side-street max queues fall **4.8%** (only against the all-start-together plan; see [the offset test](#does-the-result-depend-on-the-starting-offsets)) and pedestrian wait stays at `65.1s`. Without the shared green at `S05` the vehicle-hour saving is only 1% to 3%.
2. **Stealing green from cross-streets moves the jam (`EXP-01`), but bus passengers gain.** Giving the main avenue `+15s` at the expense of side streets cuts vehicle-hours by `20.5%`, less than `EXP-02`. Side-street queues grow (**+7.1%**) and so do pedestrian waits (**+8.2%**, `+5.3s`). Buses in both directions run faster, so it loses fewer person-hours than `EXP-02` at mid occupancy (`361` vs `383 h`, paired `−22.4 ± 4.9`). At low occupancy the two plans tie. It also loses fewer than the combined plan (`361` vs `371 h`, paired `−10.7 ± 6.5`); at low occupancy and in vehicle-hours the combined plan is ahead. In `v0.5` `EXP-01` was behind both. Neither order holds in every import case.
3. **Syncing lights beats partial staggering alone, and combining both cuts vehicle delay the most (`EXP-02` vs `EXP-05` vs `EXP-06`).** Shifting ~1 in 10 corridor cars by ±15 minutes (`15%` of the 30-minute core peak, mean `115.5` cars; real-world adoption not modeled) alone cuts vehicle-hours **−9.0%** and person-hours **−3.3%**. Combining Green Wave + Bus Priority + partial staggering (`EXP-06`) reaches **−43.9% vehicle-hours** and **−20.4% person-hours**, with northbound Corredor ABD at `19.4 km/h` (`+6.6%`) and side-street queues no different from the baseline (`−1.0 ± 1.3` vehicles), at a `+2.3s` pedestrian cost.
4. **Honest negative result: active bus priority saved no person-hours we could measure (`EXP-04` vs `EXP-02`).** Across 20 paired seeds, CONTRAN-safe queue-guarded bus priority changed vehicle-hours by `−1.4 ± 1.5` and person-hours by `−0.8 ± 3.7`, both compatible with zero. On the 20 fresh holdout seeds the same differences were `−1.8 ± 0.8` and `+0.9 ± 3.6`. Trunk bus speed changed by `−0.17 ± 0.13 km/h` northbound and `+0.14 ± 0.08 km/h` southbound, and pedestrians waited `+2.1 ± 0.4s` longer. With two of the four other import cases it does save person-hours.
5. **Hard volume ceiling (`EXP-07` vs `EXP-08`).** Adding `+25%` car demand overwhelms every controller: Wave + TSP still cuts delay **−25.3%** vs. its all-start-together `1.25×` control, yet total delay remains **+40% worse** than `EXP-00`.

### Summary table (`20` committed seeds `42..61`, paired 95% CIs)

| Experiment | Trips | Vehicle-Hours Lost (`mean ± 95% CI`) | Person-Hours Lost (`Low / Mid / High`) | ABD Speed (`NB / SB busway`) | Car Trip (`NB / SB`) | Cross Max Queue | Ped Wait (`8` sigs) | `Tele / Coll` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| **EXP-00** All Signals Start Together (`150s`, `offset=0s`) | 2,273 | `99.8 ± 2.6` | `335 / 467 / 642` | `18.2 / 17.9 km/h` | `504s / 309s` | `36.1` | `65.1s` | `0.00 / 0.00` |
| **EXP-01** Steal Green (`+15s` main / `−15s` cross) | 2,273 | `79.4 ± 1.8` (`-20.5%`) | **`261 / 361 / 494` (`-22.7%`)** | **`20.4 / 18.8 km/h`** | `398s / 304s` | **`38.6` (`+7.1%`)** | **`70.4s` (`+8.2%`)** | `0.00 / 0.00` |
| **EXP-02** NB Green Wave (`40 km/h`, fair splits) | 2,273 | `63.6 ± 2.8` (`-36.3%`) | `264 / 383 / 542` (`-17.9%`) | `19.5 / 17.4 km/h` | `310s / 300s` | **`34.4` (`-4.8%`)** | `65.1s` (`+0.1%`) | `0.00 / 0.00` |
| **EXP-03** Bidirectional Wave (`38 km/h`) | 2,273 | `77.5 ± 2.9` (`-22.3%`) | `308 / 445 / 626` (`-4.8%`) | `18.0 / 17.5 km/h` | `418s / 256s` | `34.9` (`-3.5%`) | `65.1s` (`+0.1%`) | `0.00 / 0.00` |
| **EXP-04** NB Wave + Queue-Guarded Bus TSP | 2,273 | `62.2 ± 2.6` (`-37.7%`) | `263 / 382 / 542` (`-18.1%`) | `19.3 / 17.6 km/h` | `307s / 292s` | `34.9` (`-3.3%`) | `67.2s` (`+3.4%`) | `0.00 / 0.00` |
| **EXP-05** Partial Stagger Alone (`~9.8%` corridor) | 2,273 | `90.8 ± 0.6` (`-9.0%`) | `320 / 452 / 626` (`-3.3%`) | `18.2 / 17.9 km/h` | `457s / 305s` | `36.2` (`+0.3%`) | `64.8s` (`-0.3%`) | `0.00 / 0.00` |
| **EXP-06** Combined Wave + TSP + Partial Stagger | 2,273 | **`56.0 ± 0.6` (`-43.9%`)** | `252 / 371 / 530` (`-20.4%`) | `19.4 / 17.6 km/h` | **`273s / 291s`** | `35.1` (`-2.8%`) | `67.4s` (`+3.5%`) | `0.00 / 0.00` |
| **EXP-07** Stress Control (`1.25×`, All Start Together) | 2,758 | `187.4 ± 5.1` | `461 / 594 / 770` | `18.1 / 17.8 km/h` | `741s / 323s` | `44.3` | `65.2s` | `0.00 / 0.00` |
| **EXP-08** Stress Intervention (`1.25×` Wave + TSP) | 2,758 | `139.9 ± 4.8` (`-25.3%`) | `373 / 493 / 652` (`-17.0%`) | `19.4 / 17.5 km/h` | `549s / 297s` | `44.2` (`-0.1%`) | `66.8s` (`+2.5%`) | `0.05 / 0.00` |

---

## What does the green wave change for each vehicle?

Open [`web/lines.html`](web/lines.html) in a browser to see one simulated rush hour (seed `42`) drawn twice, with all signals starting together (`EXP-00`) and with the green wave (`EXP-02`). Each car and each bus is a line. A flat line is a vehicle standing still, and you can follow any of them in both runs.

| Trips with the green wave, seed `42` | Sooner | Later | Unchanged | Change in mean time lost per trip | Same change over the 20 seeds: mean (lowest to highest) |
|---|---:|---:|---:|---:|---:|
| Toward Centro, 640 cars | 610 | 27 | 3 | `-193 s` | `-194 s` (`-238` to `-176`) |
| Toward Centro, 46 buses | 28 | 18 | 0 | `-35 s` | `-45 s` (`-59` to `-32`) |
| Toward São Bernardo, 540 cars | 350 | 181 | 9 | `-7 s` | `-9 s` (`-15` to `-4`) |
| Toward São Bernardo, 47 buses | 14 | 25 | 8 | `+24 s` | `+17 s` (`+9` to `+32`) |

- **Busway buses toward São Bernardo lose more time with the wave in all 20 seeds.** The other three groups lose less time in all 20.
- **This run is ordinary for cars and a bad one for buses.** Busway buses did better than here in 16 of the other 19 seeds toward Centro and in 17 toward São Bernardo.
- **How to read the columns:** the counts compare trip times and include route `196`. The time lost is for busway buses only. The size of these changes [depends on the import](#what-holds-and-what-depends-on-the-import) too.

---

## Does the result depend on the starting offsets?

`EXP-00` starts all nine signals at the same instant. That is one particular plan, so we also compared the green wave with **40 random offset plans** (5 seeds each, 200 runs). Green splits, the cycle and the trips stayed the same.

![Dot plots of 40 random offset plans. The green wave loses fewer person-hours than 38 of them. Its side-street queue is close to their average.](docs/figures/offset-sensitivity.svg)

| Mean over seeds `42..46` | `EXP-00` | Random plans: mean (min–max) | `EXP-02` | `EXP-02` vs random mean |
|---|---:|---:|---:|---:|
| Vehicle-hours lost | `100.6` | `103.8` (`82.8–129.2`) | `61.7` | `−40.5%` |
| Person-hours lost (mid) | `466.7` | `463.2` (`379.2–556.9`) | `381.3` | `−17.7%` |
| Cross max queue (vehicles) | `36.2` | `33.0` (`30.0–39.0`) | `34.0` | `+2.9%` |

- **The vehicle time saving holds.** The green wave lost fewer vehicle-hours than all 40 random plans, by `25%` to `52%`.
- **The person-hour saving mostly holds.** It lost fewer person-hours than 38 of the 40 plans and about the same as the other two (`379.2` and `381.1`). In `v0.5` it was ahead of all 40.
- **The shorter side-street queue does not.** `EXP-00` has a longer queue than 36 of the 40 plans. Paired by seed, the wave differs from the random mean by `+1.0 ± 2.2` vehicles.
- **Limits:** random offsets are not Santo André's real offsets. This test uses 5 seeds instead of 20 and covers only `EXP-02` with the published import. None of the 200 runs had a teleport or a collision, and every trip finished.

---

## Safety & simulation audit disclosure

Every signal plan is statically verified against SUMO's junction foe matrix (`0` conflicting greens, `100%` link coverage) and enforces **CONTRAN Vol. V** pedestrian walk/clearance times, standard **ITE `(W + 4.5) / 11.0`** all-red clearance (without subtracting yellow), `10s` minimum vehicle greens, and `3s` internal-pocket clearance at `S08`, running with `--collision.check-junctions true`:

- **Committed runs (`seeds 42..61`):** `140/140` normal runs (`EXP-00..06`) finished with `0` teleports and `0` collisions (`0` unfinished trips across all `180/180`).
- **Fresh holdout runs (`seeds 62..81`, `140` normal runs):** `139/140` were clean. In `EXP-01 s74` a northbound car entered `S05` on green, got stuck behind a queue inside the junction and touched a pedestrian at `12.6 km/h` after the walk signal began. The `8s` all-red assumes the car keeps moving.
- **Oversaturated stress (`EXP-07/08`, `40` runs):** `0` collisions and `1` teleport (`EXP-08 s47`). SUMO telemetry is not a real-world traffic safety certification.
- **In `v0.5`:** `138/140` holdout runs were clean and the stress runs had `4` collisions.

---

## What if people walk more slowly?

The crossings above are timed for `1.1 m/s`. In a [2010 São Paulo survey of 1,191 people aged 60 or over](https://doi.org/10.1093/geroni/igx004.3170), `95.7%` walked more slowly than that, and `69.7%` more slowly than `0.9 m/s`. We looked at every crossing and ran `EXP-00` and `EXP-02` again with crossings timed for `0.9 m/s` (20 seeds).

- **The pedestrian signal runs out first. Cross traffic comes later.** At `0.68 m/s` or faster, even someone who steps off at the last moment is across before cross traffic gets green. "Across" means one crossing in the simulated network, and the avenue is split into several.
- **The slower plan needs a longer cycle.** At `0.9 m/s`, `S05` needs at least 154 s. All signals share one cycle, so every signal runs at `155 s` instead of `150 s`. That cycle does not fit `0.85 m/s`. We also ran `1.1 m/s` with `155 s`, to separate the longer cycle from the longer crossing times.
- **Giving more time costs each car about 8 s per trip:** `7.8 ± 5.2 s` when all signals start together and `7.5 ± 4.0 s` on the green wave. In the first case the longer cycle takes `11.7 ± 3.1 s` off and the longer crossing times add `19.5 ± 4.0 s`. The mean wait on foot rises by `3.3 ± 1.7 s` and `2.2 ± 2.0 s`.
- **The bus figure is much higher on the green wave.** Each bus passenger loses `10.1 ± 2.5 s` more when all signals start together and `43.0 ± 2.7 s` on the green wave, where `35.9 ± 2.7 s` comes from the longer cycle. The two totals fall to `-2.1 ± 2.9 s` (no clear change) and `30.8 ± 1.8 s` when one crossing at `S09`, drawn at a slant in the network, is timed for `14.2 m` instead of `32.4 m`. The intervals do not cover how the bus timetable lines up with the cycle.

Read the [method, sources and limits](docs/WALKING_SPEED.md), or open [`web/crossing.html`](web/crossing.html) in a browser to pick a pace and a signal.

---

## Could a shorter walk to the bus stop make more people miss the bus?

At **Parada Metropolitana Paraíso** (Parque Central / Hospital Estadual Mário Covas and Rua Airó), we matched all `42` northbound and `44` southbound weekday `07:00–08:00` Corredor ABD departures against the legal walking routes from both sides of Av. Pereira Barreto across four walking speeds (`0.75` to `1.20 m/s`), fifteen arrival times spanning one full `150 s` cycle, and five bus-lateness offsets (`−30` to `+120 s`), over 20 seeds (`160` SUMO runs, `0` collisions, `0` teleports).

- **Yes: across the street is shorter in meters and slower in minutes.** On the green wave (`EXP-02`), the West curb at Rua Airó (`45.7 m` legal walk, crossing `S03` plus the uncoordinated `90 s` median busway signal `6848385285`) misses **`43.9%`** of northbound buses (`5.37 min` same line, `3.19 min` any ABD bus), compared with **`30.6%`** (`4.47 min` same line, `2.53 min` any ABD bus) from the East sidewalk directly opposite the shelter (`74.2 m` legal walk via `S04`, `28.5 m` longer). Sweeping `6848385285`'s arbitrary offset across `0–80 s` keeps West worse at every offset (`36.2–44.6%` in `EXP-02`, `41.7–51.3%` in `EXP-00`). In `EXP-02`, this West-curb penalty holds while `6848385285` stays on SUMO's default `90 s` cycle (`5 s` walk); if synced (`S03` only), West still misses more in `EXP-00` (`30.4%` vs `23.4%`) but drops below East opposite in `EXP-02` (`22.9%` vs `30.6%`).
- **Shifting one pedestrian phase earlier exposes a two-way trade-off.** Keeping `S04`'s exact `46.6 s` walk and `6.0 s` flashing-red clearance, shifting `S04` earlier by `45 s` in `EXP-00` halves northbound East-curb misses (`14.0%` to `7.0%`, `−7.1 ± 0.3 pp`; on-time `20.2%` to `5.9%`) at `+17.3 ± 10.0 s` per northbound car, **but worsens southbound East-curb misses by `+4.0 ± 0.2 pp`** (`+6.0 ± 0.3 pp` if the median light is synced). On `EXP-02`, cutting northbound East-curb misses from `16.7%` to `9.8%` (`29.0%` to `4.9%` on-time) with southbound near-flat (`−0.3 ± 0.2 pp`) requires shifting `S04` `75 s` earlier, which breaks the northbound car green wave (`+105.1 ± 6.5 s` per northbound car, `+18.84 ± 1.17` vehicle-hours). These exact shift sizes (`−45 s`, `−75 s`) were tested at the model's assumed `16–28 s` bus dwell (`22 s` median) and move with real bus dwell at Paraíso and the three upstream stations (independent short/long dwell checks keep both the shorter-walk penalty and the two-way trade-off, while flipping `EXP-00 −45 s` at long dwell and `EXP-02 −75 s` at short dwell).

Read the [method, timing diagram, sources and limits](docs/BUS_STOP_CROSSING.md), or open [`web/bus-stop.html`](web/bus-stop.html) in a browser to test speeds, bus lateness, and signal shifts.

---

## Reproduce from scratch

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/) (`eclipse-sumo` installs as a PyPI wheel, no `sudo`):

```bash
uv sync
uv run python scripts/fetch_real_data.py     # Download OSM XML & strict ARTESP GTFS
uv run python scripts/build_network.py       # Export network, foes, ped routes & GTFS stops
uv run python -m src.run_experiments         # Run EXP-00..08 across 20 seeds (180 runs)
uv run python scripts/export_trajectories.py # Export every vehicle of seed 42 for web/lines.html (2 runs)
uv run python scripts/offset_sensitivity.py       # Compare EXP-02 with 40 random offset plans (200 runs)
uv run python scripts/plot_offset_sensitivity.py  # Redraw the offset figure
uv run python scripts/import_sensitivity.py       # Undo the import choices one by one (250 runs)
uv run python scripts/export_web_data.py     # Refresh web/data.js
uv run python scripts/walking_speed.py       # Time the crossings for 0.9 m/s (240 runs)
uv run python scripts/bus_stop_crossing.py   # Parada Paraiso crossing vs bus timing (160 runs)
uv run pytest -q && uv run python scripts/verify_experiments.py
```

Code and documentation: [Apache-2.0](../../LICENSE). Upstream datasets remain under their respective licenses (see [NOTICE](NOTICE)).
