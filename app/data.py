"""Everything the page shows, collected into one JSON-ready dictionary.

``snapshot()`` is the only function the web API calls. ``NECKAR_DATA_PROVIDER``
selects where the numbers come from: ``database`` (PostgreSQL, written by the
pipeline) or ``dummy`` (synthetic values for layout work without a database).

Conventions
* All times are ISO 8601 strings in UTC. The browser converts them to local time.
* Water levels in cm, discharge in m³/s, wind in km/h, rain in mm.
* A missing part (no weather yet, a gauge without values) is ``None``, the page
  then shows a dash instead of failing.

Shape of the result::

    {
      "generated_at", "source", "is_placeholder",
      "thresholds": {"low_cm", "high_cm", "margin_cm", "provisional"},
      "current": {"time", "level_cm", "discharge_m3s", "status", "trend", "age_min", "stale"},
      "history": [{"time", "level_cm"}, ...],                      # last 72 h, measured
      "forecast": {"issued_at", "model", "note", "stale",
                   "points": [{"time", "level_cm", "lower_cm", "upper_cm"}, ...],
                   "leads": [{"hours", "time", "level_cm", "lower_cm", "upper_cm", "status"}, ...]},
      "warnings": [{"kind": "official", "level", "onset", "expires", "event", "headline",
                    "description", "instruction"} ...,          # texts as {"de", "en"}
                   {"kind": "fog" | "thunderstorm" | "gusts", "level", "time", ...}],
      "weather": {"issued_at", "temperature_c", "rain_3h_mm", "rain_probability_pct",
                  "wind_kmh", "wind_direction_deg", "gusts_kmh"},
      "upstream": [{"station_id", "name", "kind", "time", "level_cm", "discharge_m3s", "trend"}, ...]
    }
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone

from app import config
from app.status import age_minutes, classify_level, trend

MODEL_NOTES = {
    "persistence": (
        "Übergangsmodell: Der letzte Messwert wird 3 Stunden fortgeschrieben. "
        "Das Band zeigt, wie stark sich der Pegel im letzten Jahr innerhalb dieser Zeit üblicherweise verändert hat. "
        "Das trainierte Modell folgt."
    ),
}


def _iso(t: datetime | None) -> str | None:
    return t.astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if t else None


def _round(x: float | None, digits: int = 1) -> float | None:
    return None if x is None else round(float(x), digits)


def _thresholds() -> dict:
    return {
        "low_cm": config.LEVEL_LOW_CM,
        "high_cm": config.LEVEL_HIGH_CM,
        "margin_cm": config.WARN_MARGIN_CM,
        "provisional": True,  # not yet agreed with the rowing club
    }


def _current(series: list[tuple[datetime, float]], discharge: float | None, now: datetime) -> dict | None:
    if not series:
        return None
    time, level = series[-1]
    age = age_minutes(time, now)
    return {
        "time": _iso(time),
        "level_cm": _round(level),
        "discharge_m3s": _round(discharge, 2),
        "status": classify_level(level).as_dict(),
        "trend": trend(series),
        "age_min": age,
        "stale": age > config.OBS_STALE_AFTER_MIN,
    }


def _forecast(model: str, issued_at: datetime, rows: list[tuple], now: datetime) -> dict:
    points = [
        {"time": _iso(t), "level_cm": _round(v), "lower_cm": _round(lo), "upper_cm": _round(hi)}
        for t, v, lo, hi in rows
    ]
    leads = []
    for hours in config.SUMMARY_HORIZONS_H:
        target = issued_at + timedelta(hours=hours)
        match = [r for r in rows if abs(r[0] - target) <= timedelta(minutes=config.FORECAST_INTERVAL_MIN / 2)]
        if match:
            t, v, lo, hi = match[0]
            leads.append({"hours": hours, "time": _iso(t), "level_cm": _round(v), "lower_cm": _round(lo),
                          "upper_cm": _round(hi), "status": classify_level(v).key})
    return {
        "issued_at": _iso(issued_at),
        "model": model,
        "note": MODEL_NOTES.get(model),
        "stale": now - issued_at > timedelta(minutes=config.STALE_AFTER_MIN),
        "points": points,
        "leads": leads,
    }


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

def _observations(cur, station_ids: list[str], variable: str, since: datetime) -> dict[str, list[tuple[datetime, float]]]:
    cur.execute(
        """
        SELECT station_id, time, value FROM core.observation
         WHERE station_id = ANY(%s) AND variable = %s AND time >= %s
         ORDER BY station_id, time
        """,
        (station_ids, variable, since),
    )
    out: dict[str, list[tuple[datetime, float]]] = {s: [] for s in station_ids}
    for station_id, time, value in cur.fetchall():
        out[station_id].append((time, float(value)))
    return out


def _weather(cur, now: datetime) -> dict | None:
    cur.execute(
        """
        SELECT max(issued_at) FROM raw.weather_forecast
         WHERE location_id = %s AND variable = 'temperature_air' AND source = 'open_meteo'
        """,
        (config.WEATHER_LOCATION,),
    )
    issued_at = cur.fetchone()[0]
    if issued_at is None:
        return None
    hour = now.replace(minute=0, second=0, microsecond=0)
    cur.execute(
        """
        SELECT variable, valid_time, value FROM raw.weather_forecast
         WHERE location_id = %s AND issued_at = %s AND valid_time BETWEEN %s AND %s
        """,
        (config.WEATHER_LOCATION, issued_at, hour, hour + timedelta(hours=3)),
    )
    now_values: dict[str, float] = {}
    rain, probability = [], []
    ahead: dict[str, list[tuple[datetime, float]]] = {}  # hour .. hour+3, for warnings
    for variable, valid_time, value in cur.fetchall():
        ahead.setdefault(variable, []).append((valid_time, value))
        if valid_time == hour:
            now_values[variable] = value
        else:  # precipitation of the hour ending at valid_time, so the next 3 hours are hour+1 .. hour+3
            if variable == "precipitation":
                rain.append(value)
            elif variable == "precipitation_probability":
                probability.append(value)
    return {
        "issued_at": _iso(issued_at),
        "temperature_c": _round(now_values.get("temperature_air")),
        "rain_3h_mm": _round(sum(rain)) if rain else None,
        "rain_probability_pct": _round(max(probability), 0) if probability else None,
        "wind_kmh": _round(now_values.get("wind_speed"), 0),
        "wind_direction_deg": _round(now_values.get("wind_direction"), 0),
        "gusts_kmh": _round(now_values.get("wind_gusts"), 0),
        "visibility_m": _round(now_values.get("visibility"), -1),
        "_ahead": ahead,  # removed before the answer is sent, see weather_warnings()
    }


# --------------------------------------------------------------------------
# Warnings
# --------------------------------------------------------------------------

SEVERITY_RANK = {"extreme": 4, "severe": 3, "moderate": 2, "minor": 1}


def weather_warnings(weather: dict | None) -> list[dict]:
    """Hints from the Open-Meteo forecast for the next 3 hours: fog, thunderstorm, gusts.

    Thresholds are set in app/config.py. The page words them in German or English.
    """
    if not weather:
        return []
    ahead = weather.pop("_ahead", {}) or {}
    out: list[dict] = []
    vis = sorted(ahead.get("visibility", []), key=lambda tv: tv[1])
    if vis and vis[0][1] < config.FOG_VISIBILITY_M:
        t, v = vis[0]
        level = "severe" if v < config.DENSE_FOG_VISIBILITY_M else "moderate"
        out.append({"kind": "fog", "level": level, "time": _iso(t), "visibility_m": _round(v, -1)})
    storm = sorted(t for t, code in ahead.get("weather_code", []) if 95 <= code <= 99)
    if storm:
        out.append({"kind": "thunderstorm", "level": "severe", "time": _iso(storm[0])})
    gusts = sorted(ahead.get("wind_gusts", []), key=lambda tv: -tv[1])
    if gusts and gusts[0][1] >= config.GUST_WARN_KMH:
        t, v = gusts[0]
        level = "severe" if v >= config.GUST_SEVERE_KMH else "moderate"
        out.append({"kind": "gusts", "level": level, "time": _iso(t), "gusts_kmh": _round(v, 0)})
    return out


def _official_alerts(cur, now: datetime) -> list[dict]:
    """Official DWD warnings that apply now or start within the next 12 hours."""
    cur.execute(
        """
        SELECT DISTINCT ON (alert_id) alert_id, severity, event_code, onset, expires, response_type,
               event_de, event_en, headline_de, headline_en, description_de, description_en,
               instruction_de, instruction_en
          FROM raw.weather_alert
         WHERE (expires IS NULL OR expires > %s) AND (onset IS NULL OR onset < %s)
         ORDER BY alert_id
        """,
        (now, now + timedelta(hours=12)),
    )
    out = []
    for row in cur.fetchall():
        (alert_id, severity, code, onset, expires, response, ev_de, ev_en, hl_de, hl_en,
         ds_de, ds_en, in_de, in_en) = row
        out.append({
            "kind": "official", "source": "DWD", "id": alert_id,
            "level": severity or "minor", "event_code": code, "response": response,
            "onset": _iso(onset), "expires": _iso(expires),
            "event": {"de": ev_de, "en": ev_en or ev_de},
            "headline": {"de": hl_de, "en": hl_en or hl_de},
            "description": {"de": ds_de, "en": ds_en or ds_de},
            "instruction": {"de": in_de, "en": in_en or in_de},
        })
    out.sort(key=lambda a: (-SEVERITY_RANK.get(a["level"], 0), a["onset"] or ""))
    return out


def _database_snapshot(now: datetime) -> dict:
    import psycopg  # only needed for this provider

    target = config.TARGET_STATION
    upstream_ids = [s for s, _, _ in config.UPSTREAM]
    with psycopg.connect(**config.db_conninfo()) as conn, conn.cursor() as cur:
        since = now - timedelta(hours=config.HISTORY_HOURS)
        levels = _observations(cur, [target], "water_level", since)
        recent = now - timedelta(hours=config.TREND_HOURS + 3)
        up_levels = _observations(cur, upstream_ids, "water_level", recent)
        discharge = _observations(cur, [target, *upstream_ids], "discharge", recent)

        cur.execute(
            """
            SELECT m.model_id, m.name, max(f.issued_at)
              FROM ml.model m JOIN ml.forecast f USING (model_id)
             WHERE m.is_active AND m.target_station = %s
             GROUP BY m.model_id, m.name
            """,
            (target,),
        )
        row = cur.fetchone()
        forecast = None
        if row is not None:
            model_id, model_name, issued_at = row
            cur.execute(
                """
                SELECT target_time, level_cm, lower_cm, upper_cm FROM ml.forecast
                 WHERE model_id = %s AND issued_at = %s ORDER BY target_time
                """,
                (model_id, issued_at),
            )
            forecast = _forecast(model_name, issued_at, cur.fetchall(), now)
        weather = _weather(cur, now)
        official = _official_alerts(cur, now)

    def last(series):
        return series[-1][1] if series else None

    upstream = []
    for station_id, name, kind in config.UPSTREAM:
        series = up_levels[station_id]
        q = discharge[station_id]
        newest = max([s[-1][0] for s in (series, q) if s], default=None)
        upstream.append({
            "station_id": station_id,
            "name": name,
            "kind": kind,
            "time": _iso(newest),
            "level_cm": _round(last(series)),
            "discharge_m3s": _round(last(q), 2),
            "trend": trend(series),
        })
    history = [{"time": _iso(t), "level_cm": _round(v)} for t, v in levels[target]]
    return {
        "generated_at": _iso(now),
        "source": "database",
        "is_placeholder": False,
        "thresholds": _thresholds(),
        "current": _current(levels[target], last(discharge[target]), now),
        "history": history,
        "forecast": forecast,
        "warnings": official + weather_warnings(weather),
        "weather": weather,
        "upstream": upstream,
    }


# --------------------------------------------------------------------------
# Dummy data for layout work
# --------------------------------------------------------------------------

def _wave(t: datetime, base: float) -> float:
    h = t.timestamp() / 3600
    return base + 25 * math.sin(2 * math.pi * h / 120) + 3 * math.sin(2 * math.pi * h / 24)


def _dummy_snapshot(now: datetime) -> dict:
    step = timedelta(minutes=config.FORECAST_INTERVAL_MIN)
    issued_at = now.replace(minute=now.minute - now.minute % config.FORECAST_INTERVAL_MIN, second=0, microsecond=0)
    n = config.HISTORY_HOURS * 4
    series = [(issued_at - i * step, round(_wave(issued_at - i * step, 120), 1)) for i in range(n, -1, -1)]
    level = series[-1][1]
    rows = []
    for i in range(1, 13):
        spread = 2 + 1.5 * i / 4
        rows.append((issued_at + i * step, level, level - spread, level + spread))
    upstream = []
    for station_id, name, kind in config.UPSTREAM:
        base = {"lubw:rottweil": 50, "lubw:oberndorf": 100, "lubw:horb": 40}.get(station_id, 30)
        s = [(t, round(_wave(t, base), 1)) for t, _ in series[-28:]]
        upstream.append({
            "station_id": station_id, "name": name, "kind": kind, "time": _iso(s[-1][0]),
            "level_cm": s[-1][1], "discharge_m3s": round(base / 30, 2), "trend": trend(s),
        })
    return {
        "generated_at": _iso(now),
        "source": "dummy",
        "is_placeholder": True,
        "thresholds": _thresholds(),
        "current": _current(series, 7.6, now),
        "history": [{"time": _iso(t), "level_cm": v} for t, v in series],
        "forecast": _forecast("persistence", issued_at, rows, now),
        "weather": {"issued_at": _iso(now.replace(minute=0, second=0, microsecond=0)), "temperature_c": 4.5,
                    "rain_3h_mm": 0.4, "rain_probability_pct": 30, "wind_kmh": 12, "wind_direction_deg": 225,
                    "gusts_kmh": 28, "visibility_m": 8000},
        "warnings": [],
        "upstream": upstream,
    }


_PROVIDERS = {"database": _database_snapshot, "dummy": _dummy_snapshot}


def snapshot(now: datetime | None = None) -> dict:
    """Collect everything for the page. Raises if the database cannot be reached."""
    now = now or datetime.now(timezone.utc)
    try:
        provider = _PROVIDERS[config.DATA_PROVIDER]
    except KeyError as exc:
        known = ", ".join(sorted(_PROVIDERS))
        raise ValueError(f"Unknown data provider {config.DATA_PROVIDER!r}. Known providers: {known}") from exc
    return provider(now)
