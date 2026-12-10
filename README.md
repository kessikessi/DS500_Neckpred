# DS500_Neckpred

Repository for the group Data Science Project DS500 (University of Tübingen, winter term 2026/27). Topic: forecast the water level of the Neckar in Tübingen-Lustnau for the next 72 hours and present the forecast to rowers in an interactive dashboard.

## Repository layout

| Path | Content |
|---|---|
| `code/` | Training and evaluation pipeline (feature engineering, models, cross validation, conformal intervals) |
| `run_project.py`, `*.bat` | Entry points for the training pipeline, see `START_HIER.md` |
| `app/` | Web dashboard: FastAPI server (`api.py`, `data.py`) and the page in `static/` |
| `tests/` | `test_smoke.py` for the pipeline (synthetic data), `test_dashboard.py` and `test_api.py` for the dashboard |
| `data/` | Raw input data of the training pipeline (gauges, discharge, DWD, Open-Meteo) |
| `original_laurens/` | Original notebooks and modules, kept for reference only |
| `src/neckar/` | Server pipeline: database access, migrations, scheduler, jobs (`neckar` command) |
| `db/migrations/` | SQL migrations of the database schema |
| `docker/` | Dockerfiles of both images and the job schedule |
| `compose*.yaml`, `.env.example` | Docker Compose setup, see `docs/betrieb.md` |
| `.github/workflows/` | Tests and image builds |

## Training pipeline

The model comparison and the final model are produced offline. Instructions, data splits and outputs are described in `START_HIER.md`. The short version is shown below.

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements-moe.txt
python run_project.py smoke     # synthetic tests
python run_project.py check     # data split and features
python run_project.py prepare   # build the augmented dataset
python run_project.py cv        # model selection
python run_project.py final     # only after the winner is fixed
```

The canonical 72 h parquet file (`data/final/pegel_weather_6_hourly_lags12_days_weather_lags_forecast_72h.parquet`) is not tracked in Git and has to be placed there before `check` and `prepare` can run.

Training needs a lot of memory (32 GB recommended). It therefore runs on a team member's machine, not on the server. Only the finished model is deployed.

## Dashboard

With `NECKAR_DATA_PROVIDER=database` the dashboard shows the measured water level at Kirchentellinsfurt and the newest forecast of the active model from PostgreSQL. Until the trained model is connected, a persistence model forecasts 3 hours ahead and a note on the page says so. `NECKAR_DATA_PROVIDER=dummy` shows synthetic data for layout work.

### Design

```
neckar ingest / predict  --writes-->  PostgreSQL (core.observation, ml.forecast, raw.weather_forecast)
                                               |
                                               v
                             app/data.py  snapshot()  one JSON-ready dict (UTC)
                                               |
                                               v
                  app/api.py  FastAPI: GET /api/dashboard, POST /api/feedback, static page
                                               |
                                               v
           app/static/  index.html, style.css, app.js (plain JavaScript, no build step)
```

* `app/data.py` is the only interface between the page and the pipeline. It collects the current level with its measured 3 h trend, 72 h of history, the newest forecast of the active model, the weather in Tübingen (Open-Meteo) and the upstream gauges. All times are UTC, levels in cm. The shape of the result is documented at the top of the file.
* `app/api.py` serves that dictionary as JSON and the static page. Database answers are reused for 20 seconds, so many open pages cost one query.
* `app/static/app.js` loads `/api/dashboard` every 60 seconds and draws everything, including the chart (plain SVG, no chart library). The chart shows the rowing limits as coloured zones and the distance from the current level to both limits. Desktop follows design draft A, phones below 720 px follow draft B (`style.css`).
* The page uses the system font (SF on Apple devices, Segoe UI on Windows, Roboto on Android) and loads nothing from third parties. It follows the light or dark appearance of the device.
* The page is available in German and English (button in the top bar, the choice is remembered). All texts live in `app/static/i18n.js`; a test checks that every German text has an English counterpart.
* Weather warnings at the top of the page: official DWD warnings for Tuebingen and Kirchentellinsfurt (`raw.weather_alert`, both languages from the DWD) and hints from the Open-Meteo forecast for the next 3 hours (fog below 1000 m visibility, thunderstorm, gusts from 50 km/h). Thresholds in `app/config.py`.
* `app/status.py` contains the traffic light and trend logic. It is unit tested.
* `app/config.py` holds all settings. Each can be overridden with an environment variable.

| Variable | Default | Meaning |
|---|---|---|
| `NECKAR_DATA_PROVIDER` | `dummy` | Data source for the dashboard: `database` or `dummy` |
| `NECKAR_LEVEL_LOW_CM` | `90` | Below: jetty dry (placeholder value) |
| `NECKAR_LEVEL_HIGH_CM` | `180` | Above: current too strong (placeholder value) |
| `NECKAR_WARN_MARGIN_CM` | `10` | Distance to a threshold that triggers "caution" |
| `NECKAR_STALE_AFTER_MIN` | `45` | Age after which a forecast counts as outdated |
| `NECKAR_OBS_STALE_AFTER_MIN` | `120` | Age after which the newest measurement counts as outdated |
| `NECKAR_REFRESH_SECONDS` | `60` | Browser refresh interval |

The thresholds are placeholders and still have to be agreed with the rowing club.

### Run locally

```bash
python3 -m venv .venv-dashboard
source .venv-dashboard/bin/activate
pip install -r requirements-dev.txt
NECKAR_DATA_PROVIDER=dummy uvicorn app.api:app --port 8050 --reload
```

Then open http://127.0.0.1:8050. Changes to `app/static` show up after a browser reload. Run the tests with `pytest`.

### Run with Docker (as on the server)

The whole stack (database, pipeline, dashboard) starts with Docker Compose, see `docs/betrieb.md`.

```bash
cp .env.example .env    # fill in passwords
docker compose up -d --build
```

The dashboard container serves the app with uvicorn on port 8050 and exposes `/health` for health checks.

## Architecture

Database schema, migrations, scheduler, live data ingestion with validation, Docker Compose setup and CI exist (see `docs/betrieb.md`). The goal is that the whole project runs on any Linux machine with Docker: PostgreSQL as the only data store, scheduled jobs for data ingestion and forecasting, the dashboard reading finished forecasts from the database, and Caddy for HTTPS. The server is an Oracle Cloud VM (Ampere A1). The next steps are listed below.

1. Feature computation for the current time, sharing code with the training pipeline
2. Forecast job for the trained model (72 h with conformal intervals), replacing the transitional persistence model
3. Live sensor at the jetty: values are received and stored (service `sensor`, see `docs/betrieb.md`). Still open are the mounting height for the conversion into a water level and using the values in the dashboard and the model

## Working with Git

Please do not upload folders through the GitHub web interface. It adds cache files and nested repositories and can silently delete files. Use a branch, push it and open a pull request.
