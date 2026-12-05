# DS500_Neckpred

Repository for the group Data Science Project DS500 (University of Tübingen, winter term 2026/27). Topic: forecast the water level of the Neckar in Tübingen-Lustnau for the next 72 hours and present the forecast to rowers in an interactive dashboard.

## Repository layout

| Path | Content |
|---|---|
| `code/` | Training and evaluation pipeline (feature engineering, models, cross validation, conformal intervals) |
| `run_project.py`, `*.bat` | Entry points for the training pipeline, see `START_HIER.md` |
| `app/` | Dash web dashboard (layout, callbacks, data interface) |
| `tests/` | `test_smoke.py` for the pipeline (synthetic data), `test_dashboard.py` for the dashboard |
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
forecast job (hourly, later)  --writes-->  PostgreSQL (later)
                                               |
                                               v
                      app/data_provider.py  get_provider().get_latest()
                                               |  ForecastBundle (UTC)
                                               v
                               app/main.py  Dash layout + callback
```

* `app/data_provider.py` defines the only interface between the dashboard and the pipeline. It returns a `ForecastBundle` with recent observations, the forecast and an uncertainty band. All timestamps are UTC, levels are in cm. To connect the real pipeline, add a new provider class (e.g. reading from the database) and select it with `NECKAR_DATA_PROVIDER`. The dashboard itself does not change.
* The dashboard does not compute forecasts. It reloads the newest forecast every 60 seconds and warns if it is older than 45 minutes.
* `app/status.py` contains the traffic light logic for rowers. It has no Dash dependency and is unit tested.
* `app/config.py` holds all settings. Each can be overridden with an environment variable.

| Variable | Default | Meaning |
|---|---|---|
| `NECKAR_DATA_PROVIDER` | `dummy` | Data source for the dashboard: `database` or `dummy` |
| `NECKAR_LEVEL_LOW_CM` | `90` | Below: jetty dry (placeholder value) |
| `NECKAR_LEVEL_HIGH_CM` | `180` | Above: current too strong (placeholder value) |
| `NECKAR_WARN_MARGIN_CM` | `10` | Distance to a threshold that triggers "caution" |
| `NECKAR_STALE_AFTER_MIN` | `45` | Age after which a forecast counts as outdated |
| `NECKAR_REFRESH_SECONDS` | `60` | Browser refresh interval |

The thresholds are placeholders and still have to be agreed with the rowing club.

### Run locally

```bash
python3 -m venv .venv-dashboard
source .venv-dashboard/bin/activate
pip install -r requirements-dev.txt
python -m app.main
```

Then open http://127.0.0.1:8050. Run the dashboard tests with `pytest`.

### Run with Docker (as on the server)

The whole stack (database, pipeline, dashboard) starts with Docker Compose, see `docs/betrieb.md`.

```bash
cp .env.example .env    # fill in passwords
docker compose up -d --build
```

The dashboard container serves the app with gunicorn on port 8050 and exposes `/health` for health checks.

## Architecture

Database schema, migrations, scheduler, live data ingestion with validation, Docker Compose setup and CI exist (see `docs/betrieb.md`). The goal is that the whole project runs on any Linux machine with Docker: PostgreSQL as the only data store, scheduled jobs for data ingestion and forecasting, the dashboard reading finished forecasts from the database, and Caddy for HTTPS. The server is an Oracle Cloud VM (Ampere A1). The next steps are listed below.

1. Feature computation for the current time, sharing code with the training pipeline
2. Forecast job for the trained model (72 h with conformal intervals), replacing the transitional persistence model
3. Feedback form in the dashboard
4. Live sensor at the jetty

## Working with Git

Please do not upload folders through the GitHub web interface. It adds cache files and nested repositories and can silently delete files. Use a branch, push it and open a pull request.
