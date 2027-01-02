# How full should a bus be before it gets the next green light?

> **Status:** Uncalibrated `v0.6` simulation study (observed OpenStreetMap roads and ARTESP GTFS bus schedules; assumed car volumes, pedestrian volumes, and bus passenger occupancies pending Santo André DET e-SIC `#12001820269`). Every run preserves all CONTRAN Vol. V pedestrian minimums, ITE all-red clearance, the `8.0 s` maximum shift, `150 s` granted-action cooldown, and `0.85` downstream occupancy guard.

![Bus priority break-even curve and trade-offs](figures/bus-priority-breakeven.svg)

## Short answer

- **At normal `1.0×` rush, unconditional bus priority (`EXP-04`) has no statistically reliable passenger break-even.** Counting only buses against delayed side-street cars and pedestrians (`1.3` pax/car), `EXP-04` imposes `+28.6 ± 5.4` person-minutes while saving `+1.72 ± 3.65` bus-minutes across the corridor. The point break-even is **`16.6` passengers/bus** (`13.9` at `1.0` pax/car; `19.3` at `1.6` pax/car), but its 95% confidence interval never excludes zero through `200` passengers/bus. Even under the all-users lens, `1.0×` `EXP-04` has no sustained significance (only briefly excluding zero around `17–26` pax at `1.3` pax/car and `18–37` pax at `1.6` pax/car before bus-delay variance re-crosses zero).
- **At `1.25×` heavy rush, unconditional priority shows positive bus savings, though the exact threshold has noticeable 20-seed variance.** On our 20 baseline seeds (`42–61`), `EXP-04` saves `8.08 ± 4.60` bus-minutes (primarily southbound and mixed-traffic route `196`) against `+37.9 ± 6.8` conflicting person-minutes: point break-even **`4.7` pax/bus**, reaching sustained 95% significance at **`12` pax/bus** (`10` at `1.0` pax/car; `14` at `1.6` pax/car). However, 20 seeds are modest for heavy-rush bus variance: in an independent 20-seed replication (`62–81`) by `@PAMF2`, heavy-rush savings overlapped at `+4.41 ± 6.41` bus-min (including zero on its own) and pooled across all 40 seeds to `+6.25 ± 3.81` bus-min (point break-even `~6.1` pax, clear from `~16` pax).
- **At an individual signal, green extensions and early cross-trims have completely different break-evens — and `93.2%` of `1.0×` `EXP-04` extensions are overlap phantoms.** Across `3,710` measured-hour `EXP-04` triggers (`1,863` at `1.0×`, `1,847` at `1.25×`), `123/132` (`93.2%` at `1.0×`) and `111/137` (`81.0%` at `1.25×`) of extensions fired at `S07`/`S08`/`S09` for buses whose own signal link remained green into a following `main_overlap` stage (`0 s` saved while repayment trimmed cross/pedestrian green). Genuine red-avoiding extensions (`9` at `1.0×`, `25` at `1.25×`) break even at **`0.20–2.29` pax** (median `0.87` at `1.0×`; `0.19–2.58`, median `1.00` at `1.25×`). Early cross-trims (`1730/1731` eligible at `1.0×`; `1709/1710` at `1.25×`) save up to `8 s` (accounting for the `6–25 s` post-stage intergreen before Phase 0), breaking even at **`0.18` pax** median, **`4.80` pax** at p90, and up to **`26.8` pax** (`1.0×`) / **`43.9` pax** (`1.25×`) when live green-phase upstream cross cars (`1.7%` / `2.6%` of trims) or walking-graph approaching pedestrians (`55` / `32` trims) are visibly cut off.
- **Selective live person-weighted priority (`P-TSP`) slashes low-load side-street and pedestrian harm — and turns statistically significantly positive at `1.25×` `L = 10`–`20` — yet fails significantly under asymmetric `70/15` peak crowding.** At `1.0×` `L = 3`, `P-TSP` denies `8.0` calls/h, cutting cross-street delay `71%` (`+0.257 → +0.075 ± 0.037 h`) and mean pedestrian wait `58%` (`+2.13 → +0.89 ± 0.37 s`) while keeping northbound ABD delay (`+0.024 ± 0.040 h`) and `p95` pedestrian wait (`+0.47 ± 0.78 s`) statistically flat. At `1.25×` heavy rush, `P-TSP` achieves statistically significant bus-vs-conflict savings already at `L = 10` (`-53.8 ± 46.2` p-min) and `L = 20` (`-132.3 ± 95.7` p-min). Under asymmetric `70 NB / 15 SB` morning peak, however, local `P-TSP` loses a statistically significant **`+247.0 ± 220.5` p-min**.

Open [`web/bus-priority.html`](../web/bus-priority.html) in a browser to explore demand (`1.0×` / `1.25×`), accounting lens, assumed bus load, and car occupancy interactively.

---

## Method

1. **Three policies on identical trips (`20` seeds `42–61`, `420` SUMO runs total):**
   - **No Priority (`EXP-02`):** `40 km/h` northbound green wave on the `150 s` cycle, zero TSP calls (`1.0×` and `1.25×`).
   - **Always-On Priority (`EXP-04` / `EXP-08`):** identical to `src/run_experiments.py`, granting up to `8.0 s` green extension or early cross-phase trim whenever an active bus is within `160 m` and downstream occupancy is `< 0.85`.
   - **Person-Weighted Priority (`P-TSP`):** before executing a candidate extension or early return, evaluates live person-seconds at that junction:
     - **Bus eligibility:** scans `traci.vehicle.getNextTLS()` (with a `+40 m` buffer for internal junction lengths) skipping non-corridor minor nodes (such as node `6814331738` before `S08`) and stopping at any intervening active corridor signal (`S06` before `S07`), using the same `1.0 m/s` waiting-bus speed threshold as `EXP-04`. For `extend`, checks whether the bus's exact `tlsIndex` remains green past Stage 0 transition/flush phases into the next operational stage (`>= 5 s`) and uses kinematic ETA (`a = 1.05 m/s²`, `v_max = 11.0 m/s`) for accelerating departures. For `early`, adds the post-`last_cross` intergreen (`6–25 s` of pedestrian clearance, yellow, and all-red) to Phase 0 start time so approaching buses receive their true arrival savings.
     - **Conflicting vehicles & pedestrians:** excludes all corridor spine and busway lanes; evaluates each `last_cross` side-street approach separately (preserving per-approach lane counts at multi-approach junctions `S01` and `S05`, attributing arrival rates strictly to `(in_edge, out_edge)` movements green in `last_cross`, and checking `traci.vehicle.getNextTLS()` so only vehicles whose own link is green in `last_cross` are counted as cut off — excluding already-red cross phases on shared lanes at `S07` and `S01`) plus zero-double-counting expected arrivals beyond detector reach. For pedestrians, builds exact pre-crosswalk walking-graph approach paths from `pereira_barreto.net.xml` for each route's verified crossing (excluding exit sidewalks/walkingareas) and computes exact spawn-to-curb unobserved arrivals from SUMO's `departPos = 0.0`. For `extend`, verifies conflicting vehicles actually face red at `tid` and charges both waiting delay and expected cross-vehicle and cross-pedestrian repayment cut-offs.
     - **Cooldown & safety parity:** only granted calls consume the `150 s` cooldown; denied calls never suppress a later full bus in the same cycle.
2. **Exact accounting:** All person-minute changes are computed from unrounded per-run `tripinfo` `timeLoss` seconds (`loss_sec_*` and `loss_sec_ped`) paired seed-by-seed against `EXP-02`, with exact Student-`t` 95% confidence intervals (`df = 19`, `t = 2.093024`). Two accounting lenses are reported side by side:
   - **Bus vs. delayed approaches (primary):** bus passengers (`NB ABD`, `SB ABD`, mixed route `196`) plus conflicting side-street cars and crossing pedestrians.
   - **All road users (sensitivity):** adds main-avenue cars on Av. Pereira Barreto (`NB` + `SB`) that piggyback on extra Stage-0 green.

---

## Corridor-wide break-even (`EXP-04` vs. `EXP-02`, 20 seeds)

| Demand & car occupancy | Conflicting delay (cross + peds) | Total bus-min saved | Point break-even (`L*`) | Smallest statistically significant load (95% CI < 0) |
| --- | ---: | ---: | ---: | ---: |
| `1.0× normal rush` (`1.0` pax/car) | `+24.0 ± 4.3` p-min | `1.72 ± 3.65` min | `13.9` pax/bus | None (`CI` crosses zero through `200` pax) |
| `1.0× normal rush` (`1.3` pax/car) | `+28.6 ± 5.4` p-min | `1.72 ± 3.65` min | `16.6` pax/bus | None (`CI` crosses zero through `200` pax) |
| `1.0× normal rush` (`1.6` pax/car) | `+33.2 ± 6.5` p-min | `1.72 ± 3.65` min | `19.3` pax/bus | None (`CI` crosses zero through `200` pax) |
| `1.25× heavy rush` (`1.0` pax/car) | `+30.7 ± 5.3` p-min | `8.08 ± 4.60` min | `3.8` pax/bus | **`10` pax/bus** |
| `1.25× heavy rush` (`1.3` pax/car) | `+37.9 ± 6.8` p-min | `8.08 ± 4.60` min | `4.7` pax/bus | **`12` pax/bus** |
| `1.25× heavy rush` (`1.6` pax/car) | `+45.1 ± 8.3` p-min | `8.08 ± 4.60` min | `5.6` pax/bus | **`14` pax/bus** |

---

## Full 20-seed policy comparison (`1.3` pax/car, paired Δ vs. `EXP-02`)

Grants and denials are counted strictly inside the 1-hour measured rush window `[900, 4500 s]`. Bold cells indicate a 95% confidence interval that excludes zero.

| Scenario (vs. matched `EXP-02`) | Grants / Denied (1h) | Bus vs. conflict (p-min) | All users (p-min) | Cross delay (h) | NB ABD bus (h) | Max cross Q (`veh`) | Ped mean / `p95` (`s`) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `1.0× EXP-04` (at `L = 15`) | `93.2 / 0.0` | `+2.7 ± 55.5` | `-124.3 ± 125.3` | **`+0.257 ± 0.066`** | **`+0.061 ± 0.047`** | **`+0.55 ± 0.39`** (`34.9`) | **`+2.13 ± 0.45`** / `+0.93 ± 0.95` |
| `1.0× P-TSP` (`L = 0`) | `0.0 / 127.9` | `+0.0 ± 0.0` | `+0.0 ± 0.0` | `+0.000 ± 0.000` | `+0.000 ± 0.000` | `+0.00 ± 0.00` (`34.4`) | `+0.00 ± 0.00` / `+0.00 ± 0.00` |
| `1.0× P-TSP` (`L = 2`) | `88.8 / 8.4` | `+6.0 ± 8.4` | **`-118.5 ± 92.0`** | **`+0.089 ± 0.042`** | `+0.045 ± 0.045` | **`+0.40 ± 0.32`** (`34.8`) | **`+0.95 ± 0.37`** / `+0.47 ± 0.77` |
| `1.0× P-TSP` (`L = 3`) | `90.1 / 8.0` | `-1.2 ± 8.8` | **`-100.4 ± 95.7`** | **`+0.075 ± 0.037`** | `+0.024 ± 0.040` | **`+0.30 ± 0.27`** (`34.7`) | **`+0.89 ± 0.37`** / `+0.47 ± 0.78` |
| `1.0× P-TSP` (`L = 5`) | `90.1 / 7.2` | `+11.0 ± 16.4` | **`-101.3 ± 89.6`** | **`+0.205 ± 0.050`** | **`+0.076 ± 0.044`** | **`+0.45 ± 0.36`** (`34.8`) | **`+0.89 ± 0.37`** / `+0.36 ± 0.79` |
| `1.0× P-TSP` (`L = 10`) | `90.4 / 6.4` | `+11.3 ± 29.1` | `-82.1 ± 137.7` | **`+0.207 ± 0.051`** | **`+0.080 ± 0.048`** | **`+0.45 ± 0.36`** (`34.8`) | **`+1.30 ± 0.41`** / `+0.28 ± 0.63` |
| `1.0× P-TSP` (`L = 20`) | `91.3 / 5.3` | `-14.2 ± 63.3` | **`-171.3 ± 133.6`** | **`+0.222 ± 0.050`** | **`+0.061 ± 0.045`** | `+0.30 ± 0.31` (`34.7`) | **`+2.05 ± 0.38`** / `+0.28 ± 0.63` |
| `1.0× P-TSP` (`L = 30`) | `91.5 / 4.6` | `-49.8 ± 111.5` | **`-256.1 ± 139.4`** | **`+0.250 ± 0.057`** | **`+0.059 ± 0.051`** | **`+0.45 ± 0.36`** (`34.8`) | **`+2.14 ± 0.41`** / `+0.38 ± 0.65` |
| `1.0× P-TSP` (`L = 50`) | `91.5 / 4.6` | `-101.7 ± 185.5` | **`-308.0 ± 200.5`** | **`+0.250 ± 0.057`** | **`+0.059 ± 0.051`** | **`+0.45 ± 0.36`** (`34.8`) | **`+2.14 ± 0.41`** / `+0.38 ± 0.65` |
| `1.0× P-TSP` (`L = 90`) | `91.5 / 4.6` | `-216.2 ± 333.7` | **`-420.6 ± 338.0`** | **`+0.250 ± 0.056`** | **`+0.059 ± 0.051`** | **`+0.45 ± 0.36`** (`34.8`) | **`+2.14 ± 0.41`** / `+0.38 ± 0.65` |
| `1.0× EXP-04` (`70 NB / 15 SB`) | `93.2 / 0.0` | `+190.3 ± 200.1` | `+63.3 ± 199.1` | **`+0.257 ± 0.066`** | **`+0.061 ± 0.047`** | **`+0.55 ± 0.39`** (`34.9`) | **`+2.13 ± 0.45`** / `+0.93 ± 0.95` |
| `1.0× P-TSP` (`70 NB / 15 SB`) | `91.0 / 5.1` | **`+247.0 ± 220.5`** | `+73.6 ± 233.6` | **`+0.241 ± 0.055`** | **`+0.079 ± 0.053`** | **`+0.45 ± 0.39`** (`34.8`) | **`+1.36 ± 0.43`** / `+0.43 ± 0.63` |
| `1.25× EXP-04` (at `L = 40`) | `92.4 / 0.0` | **`-285.5 ± 185.8`** | **`-367.8 ± 258.3`** | **`+0.398 ± 0.086`** | `+0.009 ± 0.041` | `+0.35 ± 0.65` (`44.3`) | **`+1.71 ± 0.42`** / `+0.11 ± 1.70` |
| `1.25× P-TSP` (`L = 0`) | `0.0 / 127.8` | `+0.0 ± 0.0` | `+0.0 ± 0.0` | `+0.000 ± 0.000` | `+0.000 ± 0.000` | `+0.00 ± 0.00` (`43.9`) | `+0.00 ± 0.00` / `+0.00 ± 0.00` |
| `1.25× P-TSP` (`L = 3`) | `88.7 / 8.1` | `-8.6 ± 17.8` | `-131.6 ± 218.2` | **`+0.164 ± 0.097`** | `+0.010 ± 0.044` | `+0.55 ± 0.89` (`44.5`) | **`+0.70 ± 0.33`** / `+0.42 ± 1.91` |
| `1.25× P-TSP` (`L = 5`) | `88.4 / 7.9` | `-8.5 ± 25.1` | `-132.0 ± 216.3` | **`+0.199 ± 0.116`** | `+0.007 ± 0.039` | `+0.50 ± 0.70` (`44.4`) | **`+0.69 ± 0.32`** / `+0.18 ± 1.96` |
| `1.25× P-TSP` (`L = 10`) | `89.1 / 6.7` | **`-53.8 ± 46.2`** | **`-237.8 ± 195.3`** | **`+0.269 ± 0.066`** | `+0.002 ± 0.033` | `+0.30 ± 0.34` (`44.2`) | **`+0.97 ± 0.43`** / `+0.22 ± 1.94` |
| `1.25× P-TSP` (`L = 20`) | `89.8 / 5.2` | **`-132.3 ± 95.7`** | **`-267.2 ± 169.8`** | **`+0.293 ± 0.069`** | `+0.007 ± 0.038` | `+0.35 ± 0.35` (`44.3`) | **`+1.51 ± 0.49`** / `+0.52 ± 2.01` |
| `1.25× P-TSP` (`L = 40`) | `90.5 / 4.6` | `-169.8 ± 237.7` | **`-304.5 ± 255.8`** | **`+0.372 ± 0.072`** | `-0.002 ± 0.038` | `+0.40 ± 0.47` (`44.3`) | **`+1.52 ± 0.48`** / `+0.58 ± 2.01` |
| `1.25× P-TSP` (`L = 70`) | `90.5 / 4.7` | `-348.1 ± 424.0` | **`-470.4 ± 412.5`** | **`+0.379 ± 0.072`** | `-0.008 ± 0.039` | `+0.40 ± 0.47` (`44.3`) | **`+1.52 ± 0.48`** / `+0.58 ± 2.01` |

### Per-junction vs. corridor-sum max side-street queues (`1.0×`)

Individual junction peaks do **not** blow up under `EXP-04`: `S03` remains the worst junction at `14.75` vehicles in both `EXP-02` and `EXP-04` (`S09` `6.80 → 6.85`, `S07` `5.70 → 5.80`, `S06` `6.45 → 6.45`, `S05` `6.25 → 6.25`, `S02` `4.00 → 4.00`, `S01` `2.65 → 2.60`, `S08` `0.00` cross demand). The `+0.55 ± 0.39` vehicle increase in the simultaneous corridor-sum peak (`34.4 → 34.9`) reflects greater temporal overlap across junctions rather than local spillback.

---

## Four cases where an occupancy threshold fails

1. **Local break-even (median `0.18` to p90 `4.8` pax) sits far below the `1.0×` corridor break-even (`16.6` pax, noisy):** At `L = 3`, `P-TSP` trims cross delay `71%` (`+0.075 h`) and pedestrian wait `58%` (`+0.89 s`) while keeping northbound ABD flat (`+0.024 ± 0.040 h`). Once uniform load reaches `L >= 5`, 1–2 waiting buses outweigh expected local side-street arrivals (`90.1–91.5` grants/h), bringing cross delay back (`+0.205` to `+0.250 h`) and breaking the northbound green wave downstream (`+0.059` to `+0.080 h`, statistically significant at every load `L >= 5`: `L = 5, 10, 20, 30, 50, 90`). At `1.25×` heavy rush, `L = 3` similarly cuts cross delay `59%` and pedestrian wait `59%`, while `L = 10`–`20` reach statistically significant bus-vs-conflict savings (`-53.8 ± 46.2` and `-132.3 ± 95.7` p-min).
2. **Asymmetric morning-peak crowding (`70` NB / `15` SB / `25` mixed) turns local `P-TSP` statistically significantly net-negative:** `69.1%` of measured `1.0×` triggers involve southbound buses (`36.1%` SB-only, `33.0%` both directions, `24.3%` NB-only, plus `6.7%` zero-eligible triggers). Because `15` southbound riders easily clear the local threshold (`91.0` grants/h), `P-TSP` shifts signal clocks for light counter-peak buses and stalls crowded `70`-pax northbound green-wave buses (`+0.079 ± 0.053 h`), losing a statistically significant **`+247.0 ± 220.5` p-min** (`EXP-04`: `+190.3 ± 200.1` p-min). On a one-way green-wave corridor, occupancy priority must be **direction- and progression-aware**, not strictly intersection-local.
3. **Main-avenue car piggybacking hides empty-bus waste (`L = 0`):** Under the all-users lens, `EXP-04` points net-negative even with `0` passengers aboard (`-98.5 ± 120.0` p-min at `1.3` pax/car) because main-avenue cars ride the extra Stage-0 green (`-127.0` p-min) while side streets and pedestrians pay (`+28.6` p-min). Local `P-TSP` at `L = 0` blocks all `127.9` empty-bus requests/h and matches `EXP-02` bit-for-bit.
4. **High bus loads (`L >= 20`) override live single-pedestrian protection:** Walking-graph detection catches `55` early trims with approaching pedestrians (`3.2%` at `1.0×`; `32` at `1.25×`), holding mean pedestrian wait to `+0.89`..`+1.30 s` through `L = 10`. At `L >= 20`, a single bus (`20 × 8 s = 160` p-s) outweighs one cut-off pedestrian (`~130` p-s), so mean pedestrian wait jumps from `+1.30 s` to `+2.05 s` (though `p95` pedestrian wait remains statistically indistinguishable from `EXP-02` across every `P-TSP` load tested).

---

## Safety, parity & limits

- **Safety & parity:** Across all `420` SUMO runs (`21` scenarios × `20` seeds `42–61`), there were **`0` collisions** and **`0` unfinished/uninserted trips**. All **`240/240` normal `1.0×` rush runs** finished with **`0` teleports**. Across the `180` heavy-rush (`1.25×`) stress runs, there were **`2` single-vehicle teleports** (`1` in pre-existing `1.25×` `EXP-08` seed 47 and `1` in `1.25×` `P-TSP` `L = 3` seed 49; `418/420` runs teleport-free). All `60` baseline runs (`1.0× EXP-02`, `1.0× EXP-04`, `1.25× EXP-04`) reproduce `results/runs.csv` bit-for-bit, and all `40` `L = 0` runs reproduce `EXP-02` bit-for-bit.
- **Limits:** Car volumes, pedestrian volumes (`240/h` across `8` signals), and bus passenger loads are uncalibrated assumptions pending DET field counts (`#12001820269`). Break-even loads also depend strongly on the **share of main-avenue versus side-street cars**: bus savings grow when main-avenue traffic is heavy (especially mixed-traffic route `196`), whereas heavier side-street demand raises conflicting delay without speeding up buses. Real APC/smartcard passenger counts vary bus-by-bus rather than uniformly; corridor-wide break-evens will shift once real directional counts, avenue/side-street splits, and APC loads are plugged in.

## Reproduce

```bash
uv run python scripts/bus_priority_threshold.py            # run all 420 SUMO runs (or resume)
uv run python scripts/bus_priority_threshold.py --summary  # rebuild summary JSON, SVG & web JS
uv run pytest -q tests/test_bus_priority_threshold.py
```
