# Via Appia Web Hub

A static, manifest-driven web hub uniting Via Appia's corridor simulations and empirical road studies on one interactive map with street-level Before vs. After overlays.

## Architecture (Zero Duplicated Outputs)

No simulation artifacts, SVG charts, or font binaries are duplicated in `web/`. Instead, `web/build.py` reads directly from the repository's canonical source directories (`simulations/`, `studies/`, and `assets/`) and writes a self-contained static bundle to `web/dist/`:

- `web/studies.json` — JSON file listing each traffic corridor simulation and highway study shown in the browser.
- `web/build.py` — pure Python 3 standard-library static builder that extracts real WGS84 street geometries and SUMO metrics into `web/dist/data/streets.json` and copies each study's existing viewer/chart outputs into `web/dist/`.
- `web/index.html`, `web/style.css`, `web/app.js` — responsive desktop and mobile Leaflet map shell with Street and Satellite basemaps, Brazil and World overview switches, English and Portuguese UI toggle, search, category filters, street-level Before vs. After scenario dock, embedded corridor and crossing viewers, and native Belo Horizonte, BR-116, and road-closure explorers.

## Build and Run Locally

Requires Python 3.10+ (standard library only, no third-party packages):

```bash
python3 web/build.py
python3 -m http.server -d web/dist 8080
```

Then open `http://127.0.0.1:8080/`.

## Run Tests

```bash
python3 -m unittest discover -s web/tests -v
```

## Adding a New Corridor or Study

1. Add your simulation or study under `simulations/<slug>/` or `studies/<slug>/` with its own reproducible scripts and `README.md`.
2. Add one entry to `web/studies.json` pointing to `repoPath` and either an embedded `iframe` viewer or a native panel, plus an optional street geometry extractor in `web/build.py`.
3. Re-run `python3 web/build.py` and `python3 -m unittest discover -s web/tests -v`.

## Epistemic Labeling

Every card and detail view separates observed inputs (OpenStreetMap road geometry, ARTESP GTFS schedules, PRF crash records, DNIT traffic estimates) from assumed or uncalibrated demand volumes so readers never mistake an uncalibrated simulation for observed field measurements.
