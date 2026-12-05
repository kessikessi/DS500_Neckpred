"""Tests of the web server: page, JSON API and feedback route, plus the database snapshot."""

from __future__ import annotations

import re

from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient

from app import api, config, data
from test_feedback import _use_dashboard_user
from test_pipeline import database, needs_db  # noqa: F401  (fixture)


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(config, "DATA_PROVIDER", "dummy")
    api._cache.update(at=0.0, value=None)
    return TestClient(api.app)


def test_page_and_static_files(client):
    page = client.get("/")
    assert page.status_code == 200 and "Kann man heute rudern?" in page.text
    for path in ("/static/app.js", "/static/style.css", "/static/rivers.json", "/static/favicon.svg"):
        assert client.get(path).status_code == 200, path
    assert client.get("/health").json() == {"status": "ok"}


def test_river_map_data_matches_the_gauges(client):
    geo = client.get("/static/rivers.json").json()
    assert set(geo["gauges"]) == {s for s, _, _ in config.UPSTREAM} | {config.TARGET_STATION}
    assert {"Neckar", "Steinlach", "Ammer"} <= set(geo["rivers"]) and "OpenStreetMap" in geo["attribution"]
    for lat, lon in geo["gauges"].values():
        assert 48.1 < lat < 48.6 and 8.5 < lon < 9.2


def test_dashboard_json(client):
    body = client.get("/api/dashboard").json()
    assert body["source"] == "dummy" and body["refresh_seconds"] == config.REFRESH_SECONDS
    assert {"current", "history", "forecast", "weather", "upstream", "thresholds"} <= set(body)


def test_dashboard_error_is_friendly(client, monkeypatch):
    monkeypatch.setattr(config, "DATA_PROVIDER", "database")
    monkeypatch.setenv("NECKAR_DB_HOST", "unreachable.invalid")
    res = client.get("/api/dashboard")
    assert res.status_code == 503 and "nicht geladen" in res.json()["error"]


def test_feedback_route(client, monkeypatch):
    monkeypatch.setenv("NECKAR_DB_HOST", "unreachable.invalid")
    spam = client.post("/api/feedback", json={"category": "other", "comment": "Kaufen", "website": "http://spam"})
    assert spam.status_code == 200 and spam.json()["ok"]  # honeypot: no database call
    invalid = client.post("/api/feedback", json={"category": "nonsense", "comment": "x"})
    assert invalid.status_code == 400 and not invalid.json()["ok"]
    assert client.post("/api/feedback", json={"comment": "x" * 5000}).status_code == 422


@needs_db
def test_database_snapshot(database, monkeypatch):
    now = datetime(2026, 12, 5, 15, 7, tzinfo=timezone.utc)
    t_last = datetime(2026, 12, 5, 15, 0, tzinfo=timezone.utc)
    hour = datetime(2026, 12, 5, 15, tzinfo=timezone.utc)
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        rows = [("lubw:kirchentellinsfurt", "water_level", t_last - timedelta(minutes=15 * i), 110 + (4 if i == 0 else 0), "test")
                for i in range(20)]
        rows += [("lubw:kirchentellinsfurt", "discharge", t_last, 7.6, "test"),
                 ("lubw:horb", "water_level", t_last, 37, "test"),
                 ("lubw:horb", "water_level", t_last - timedelta(hours=3), 45, "test"),
                 ("lubw:tuebingen-steinlach", "discharge", t_last, 0.3, "test")]
        with conn.cursor() as cur:
            cur.executemany("INSERT INTO raw.observation (station_id, variable, time, value, source) VALUES (%s,%s,%s,%s,%s)", rows)
            cur.execute("INSERT INTO ml.model (name, version, target_station, trained_at, artifact_path, is_active) VALUES ('persistence', '1', 'lubw:kirchentellinsfurt', now(), '-', true) RETURNING model_id")
            model_id = cur.fetchone()[0]
            cur.executemany(
                "INSERT INTO ml.forecast (model_id, issued_at, target_time, level_cm, lower_cm, upper_cm) VALUES (%s,%s,%s,114,%s,%s)",
                [(model_id, t_last, t_last + timedelta(minutes=15 * k), 114 - k, 114 + k) for k in range(1, 13)],
            )
            weather = [("temperature_air", hour, 4.5), ("wind_speed", hour, 12), ("wind_direction", hour, 225),
                       ("wind_gusts", hour, 30), ("precipitation", hour, 9.9)]
            weather += [("precipitation", hour + timedelta(hours=k), 0.2) for k in (1, 2, 3)]
            weather += [("precipitation_probability", hour + timedelta(hours=k), p) for k, p in ((1, 10), (2, 40), (3, 20))]
            weather += [("visibility", hour, 8000), ("visibility", hour + timedelta(hours=2), 150),
                        ("weather_code", hour + timedelta(hours=1), 95), ("wind_gusts", hour + timedelta(hours=3), 55)]
            cur.executemany(
                "INSERT INTO raw.weather_forecast (location_id, variable, issued_at, valid_time, value, source) VALUES ('om:tuebingen', %s, %s, %s, %s, 'open_meteo')",
                [(v, hour, t, x) for v, t, x in weather],
            )
            cur.execute(
                """INSERT INTO raw.weather_alert (alert_id, warn_cell_id, fetched_at, status, severity, event_code,
                       onset, expires, headline_de, headline_en)
                   VALUES ('a1', 808416041, now(), 'actual', 'moderate', 59, %s, %s, 'Amtliche WARNUNG vor NEBEL', NULL),
                          ('a1', 808416022, now(), 'actual', 'moderate', 59, %s, %s, 'Amtliche WARNUNG vor NEBEL', NULL),
                          ('old', 808416041, now(), 'actual', 'severe', 31, %s, %s, 'Abgelaufen', 'Expired')""",
                (hour, hour + timedelta(hours=10), hour, hour + timedelta(hours=10), hour - timedelta(hours=5), hour - timedelta(hours=1)),
            )
        conn.commit()

    _use_dashboard_user(monkeypatch, database)
    monkeypatch.setattr(config, "DATA_PROVIDER", "database")
    snap = data.snapshot(now)

    assert snap["current"]["level_cm"] == 114 and snap["current"]["discharge_m3s"] == 7.6
    assert snap["current"]["trend"]["text"] == "steigend" and snap["current"]["age_min"] == 7
    assert [lead["hours"] for lead in snap["forecast"]["leads"]] == [1, 3]
    assert snap["forecast"]["leads"][1]["lower_cm"] == 102
    assert snap["forecast"]["note"]
    w = snap["weather"]
    assert (w["temperature_c"], w["wind_kmh"], w["wind_direction_deg"], w["gusts_kmh"]) == (4.5, 12, 225, 30)
    assert w["rain_3h_mm"] == 0.6 and w["rain_probability_pct"] == 40  # the hour before now is not counted
    assert w["visibility_m"] == 8000 and "_ahead" not in w
    kinds = [x["kind"] for x in snap["warnings"]]
    assert kinds == ["official", "fog", "thunderstorm", "gusts"]
    official = snap["warnings"][0]
    assert official["headline"] == {"de": "Amtliche WARNUNG vor NEBEL", "en": "Amtliche WARNUNG vor NEBEL"}
    assert snap["warnings"][1]["level"] == "severe" and snap["warnings"][1]["visibility_m"] == 150
    assert snap["warnings"][3]["level"] == "moderate"
    horb = next(s for s in snap["upstream"] if s["station_id"] == "lubw:horb")
    assert horb["level_cm"] == 37 and horb["trend"]["text"] == "fallend"
    steinlach = next(s for s in snap["upstream"] if s["station_id"] == "lubw:tuebingen-steinlach")
    assert steinlach["discharge_m3s"] == 0.3 and steinlach["level_cm"] is None
    rottweil = next(s for s in snap["upstream"] if s["station_id"] == "lubw:rottweil")
    assert rottweil["time"] is None and rottweil["trend"] is None


def test_every_text_has_an_english_translation():
    """Each key of the German dictionary in i18n.js also exists in the English one."""
    from pathlib import Path

    src = (Path(api.STATIC) / "i18n.js").read_text(encoding="utf-8")
    de_block = src[src.index("const de = {"):src.index("const en = {")]
    en_block = src[src.index("const en = {"):src.index("const dicts")]
    keys = lambda block: set(re.findall(r'^    "([\w.]+)":', block, flags=re.M))
    missing = keys(de_block) - keys(en_block)
    assert not missing, f"missing English texts: {sorted(missing)}"
    html = (Path(api.STATIC) / "index.html").read_text(encoding="utf-8")
    used = set(re.findall(r'data-i18n(?:-html)?="([\w.]+)"', html)) | {
        k for pair in re.findall(r'data-i18n-attr="([^"]+)"', html) for k in re.findall(r":([\w.]+)", pair)}
    assert used <= keys(de_block), f"keys used in index.html but not defined: {sorted(used - keys(de_block))}"
