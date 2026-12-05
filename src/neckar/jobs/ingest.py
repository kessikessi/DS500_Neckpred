"""Job ``neckar ingest``: fetch new values from every source, then validate.

Each source runs as its own job (``ingest_lubw``, ``ingest_dwd``,
``ingest_open_meteo``) with its own entry in ``ops.job_run``. A failing source
does not stop the others. The command exits with an error if any source
failed, so the scheduler log shows it too.

``dwd_alerts`` replaces the stored official DWD weather warnings for the warn
cells around the jetty (``raw.weather_alert``) with the current set.

``dwd_recent`` (the DWD hourly product, about 500 days back) is not part of the
15-minute run. It runs once a day via ``neckar ingest --only dwd_recent``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import psycopg

from neckar import store
from neckar.jobs.runs import job_run
from neckar.sources import dwd, dwd_alerts, lubw, open_meteo
from neckar.sources.base import SourceResult
from neckar.validation import run_checks

logger = logging.getLogger(__name__)

SOURCES = ("lubw", "dwd", "open_meteo", "dwd_alerts")
DAILY_SOURCES = ("dwd_recent",)
OPEN_METEO_LOCATION = "om:tuebingen"


def _fetch(conn: psycopg.Connection, name: str) -> SourceResult:
    if name == "lubw":
        return lubw.fetch(store.stations_by_meta(conn, "lubw", "hvz_id"))
    if name == "dwd":
        return dwd.fetch(store.stations_by_meta(conn, "dwd", "dwd_id"))
    if name == "dwd_recent":
        return dwd.fetch_recent_hourly(store.stations_by_meta(conn, "dwd", "dwd_id"))
    if name == "dwd_alerts":
        return dwd_alerts.fetch()
    if name == "open_meteo":
        lat, lon = store.station_location(conn, OPEN_METEO_LOCATION)
        return open_meteo.fetch(OPEN_METEO_LOCATION, lat, lon)
    raise ValueError(f"Unknown source {name!r}, expected one of {', '.join(SOURCES + DAILY_SOURCES)}")


def ingest_source(conn: psycopg.Connection, name: str, fetcher=_fetch) -> int:
    with job_run(conn, f"ingest_{name}") as run:
        result = fetcher(conn, name)
        written = store.write_observations(conn, result.observations)
        written += store.write_forecasts(conn, result.forecasts)
        if result.alert_cells:
            written += store.replace_alerts(conn, result.alert_cells, result.alerts)
        run.rows_written = written
        run.details = {
            "observations": len(result.observations),
            "forecasts": len(result.forecasts),
            "alerts": len(result.alerts),
            "notes": result.notes,
        }
        run.message = f"{len(result.observations)} observations, {len(result.forecasts)} forecast values received"
        if result.notes:
            run.message += f", {len(result.notes)} note(s)"
    return written


def validate(conn: psycopg.Connection, since: datetime) -> dict[str, int]:
    with job_run(conn, "validate") as run:
        counts = run_checks(conn, since)
        run.rows_written = sum(counts.values())
        run.details = counts
    return counts


def run(conn: psycopg.Connection, only: list[str] | None = None, fetcher=_fetch) -> bool:
    """Ingest all (or the given) sources. Returns True if every source succeeded."""
    ok = True
    for name in only or SOURCES:
        try:
            ingest_source(conn, name, fetcher)
        except Exception:  # recorded in ops.job_run by job_run
            ok = False
    validate(conn, datetime.now(timezone.utc) - timedelta(days=3))
    return ok
