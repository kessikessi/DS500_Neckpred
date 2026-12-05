"""Tests of the forecast job and the dashboard's DatabaseProvider (need a database)."""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from neckar import store
from neckar.jobs import predict
from neckar.sources.base import Observation
from test_pipeline import database, needs_db  # noqa: F401  (fixture)

UTC = timezone.utc
NOW = datetime(2026, 12, 5, 12, 7, tzinfo=UTC)
K = "lubw:kirchentellinsfurt"


def _history(conn, end: datetime) -> None:
    """A year of hourly levels with a daily wave, plus a 15-minute value at ``end``."""
    rows = []
    t = end - timedelta(days=365)
    while t < end:
        hours = (t - datetime(2026, 1, 1, tzinfo=UTC)).total_seconds() / 3600
        rows.append(Observation(K, "water_level", t, 130 + 10 * math.sin(2 * math.pi * hours / 24), "test"))
        t += timedelta(hours=1)
    rows.append(Observation(K, "water_level", end, 128.0, "test"))
    store.write_observations(conn, rows)


@needs_db
def test_persistence_forecast(database):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        _history(conn, NOW - timedelta(minutes=12))
        assert predict.run(conn, now=NOW) == 12
        assert predict.run(conn, now=NOW) == 12  # same issue time again: updated, not duplicated
        rows = conn.execute(
            "SELECT issued_at, target_time, horizon_h, level_cm, lower_cm, upper_cm FROM ml.forecast ORDER BY target_time"
        ).fetchall()
        active = conn.execute("SELECT name FROM ml.model WHERE is_active").fetchall()
    assert active == [("persistence",)]
    assert len(rows) == 12
    issued = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
    assert {r[0] for r in rows} == {issued}
    assert rows[0][1] == issued + timedelta(minutes=15) and rows[-1][1] == issued + timedelta(hours=3)
    assert all(r[3] == 128.0 and r[4] <= 128.0 <= r[5] for r in rows)
    width = [r[5] - r[4] for r in rows]
    assert width[-1] > width[0]  # band widens with the lead time


@needs_db
def test_predict_refuses_stale_data(database):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        _history(conn, NOW - timedelta(hours=5))
        with pytest.raises(RuntimeError, match="old"):
            predict.run(conn, now=NOW)
        status = conn.execute("SELECT status FROM ops.job_run WHERE job = 'predict'").fetchone()[0]
        n = conn.execute("SELECT count(*) FROM ml.forecast").fetchone()[0]
    assert (status, n) == ("failed", 0)


@needs_db
def test_dashboard_reads_forecast_from_database(database, monkeypatch):
    """The page data (app/data.py) reads what ``neckar predict`` wrote, as the dashboard user."""
    from app import config, data

    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        _history(conn, NOW - timedelta(minutes=12))
        predict.run(conn, now=NOW)

    target = database["dashboard"]
    for key, value in {"HOST": target.host, "PORT": str(target.port), "NAME": target.dbname,
                       "USER": target.user, "PASSWORD": target.password}.items():
        monkeypatch.setenv(f"NECKAR_DB_{key}", value)
    monkeypatch.setattr(config, "DATA_PROVIDER", "database")
    snap = data.snapshot(NOW)
    forecast = snap["forecast"]
    assert forecast["issued_at"] == "2026-12-05T12:00:00Z"
    assert len(forecast["points"]) == 12 and [lead["hours"] for lead in forecast["leads"]] == [1, 3]
    assert snap["history"][-1]["time"] == (NOW - timedelta(minutes=12)).isoformat().replace("+00:00", "Z")
    assert snap["is_placeholder"] is False and "Übergangsmodell" in forecast["note"]
    assert snap["weather"] is None  # no weather fetched in this test
