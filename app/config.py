"""Central configuration for the dashboard.

All values can be overridden with environment variables so that the same
container image runs locally and on the server without code changes.
"""

from __future__ import annotations

import os


def _env_float(name: str, default: float) -> float:
    """Read a float from the environment, falling back to ``default``."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Environment variable {name} must be a number, got {raw!r}") from exc


# Location of the forecast point (Tübingen-Lustnau, between the two weirs).
SITE_NAME = "Neckar Tübingen-Lustnau"
SITE_LAT = 48.522883
SITE_LON = 9.083089

# Timezone used for display only. All data is stored and passed around in UTC.
DISPLAY_TZ = "Europe/Berlin"

# Which data provider to use. "dummy" produces synthetic placeholder data,
# "database" reads measurements and forecasts from PostgreSQL.
DATA_PROVIDER = os.getenv("NECKAR_DATA_PROVIDER", "dummy")

# Gauge whose measurements and forecasts are shown (station_id in core.station).
TARGET_STATION = os.getenv("NECKAR_TARGET_STATION", "lubw:kirchentellinsfurt")
TARGET_LABEL = "Pegel Kirchentellinsfurt (LUBW)"


def db_conninfo() -> dict:
    """Connection settings of the dashboard's database user (read at call time)."""
    return {
        "host": os.getenv("NECKAR_DB_HOST", "localhost"),
        "port": int(os.getenv("NECKAR_DB_PORT", "5432")),
        "dbname": os.getenv("NECKAR_DB_NAME", "neckar"),
        "user": os.getenv("NECKAR_DB_USER", "neckar_dashboard"),
        "password": os.getenv("NECKAR_DB_PASSWORD", ""),
        "connect_timeout": 5,
        "options": "-c TimeZone=UTC",
        "application_name": "neckar-dashboard",
    }

# Rowing thresholds in cm. PLACEHOLDERS: to be agreed with the rowing club
# (see docs/05-offene-punkte.md). Below LOW the jetty is dry, above HIGH the
# current is too strong. Within WARN_MARGIN of a threshold we show "caution".
LEVEL_LOW_CM = _env_float("NECKAR_LEVEL_LOW_CM", 90.0)
LEVEL_HIGH_CM = _env_float("NECKAR_LEVEL_HIGH_CM", 180.0)
WARN_MARGIN_CM = _env_float("NECKAR_WARN_MARGIN_CM", 10.0)

# The forecast job is expected to run every 15 minutes. If the newest forecast
# is older than this, the dashboard shows a staleness warning.
FORECAST_INTERVAL_MIN = 15
STALE_AFTER_MIN = _env_float("NECKAR_STALE_AFTER_MIN", 45.0)

# LUBW publishes new values roughly every 15 to 60 minutes. If the newest
# measurement is older than this, the page says the value is outdated.
OBS_STALE_AFTER_MIN = _env_float("NECKAR_OBS_STALE_AFTER_MIN", 120.0)

# How often the browser asks the server for fresh data (seconds), and how long
# the server reuses one database answer.
REFRESH_SECONDS = int(_env_float("NECKAR_REFRESH_SECONDS", 60.0))
CACHE_SECONDS = _env_float("NECKAR_CACHE_SECONDS", 20.0)

# Lead times shown as tiles (hours ahead of the forecast issue time). Only the
# ones the active model covers are shown.
SUMMARY_HORIZONS_H = (1, 3, 6, 12, 24)

# Measured history sent to the page. The page lets the user pick 6 h, 24 h or 3 days.
HISTORY_HOURS = 72

# The measured trend compares the newest value with the value this many hours earlier.
TREND_HOURS = 3
TREND_TOLERANCE_CM = 2.0

# Gauges upstream of the target, in flow order. "tributary" gauges sit on side
# rivers and are shown with their discharge.
UPSTREAM = (
    ("lubw:rottweil", "Rottweil", "neckar"),
    ("lubw:oberndorf", "Oberndorf", "neckar"),
    ("lubw:horb", "Horb", "neckar"),
    ("lubw:tuebingen-steinlach", "Steinlach", "tributary"),
    ("lubw:pfaeffingen", "Ammer", "tributary"),
)

# Weather hints from the Open-Meteo forecast for the next 3 hours.
FOG_VISIBILITY_M = _env_float("NECKAR_FOG_VISIBILITY_M", 1000.0)        # below: fog
DENSE_FOG_VISIBILITY_M = _env_float("NECKAR_DENSE_FOG_VISIBILITY_M", 200.0)  # below: dense fog
GUST_WARN_KMH = _env_float("NECKAR_GUST_WARN_KMH", 50.0)
GUST_SEVERE_KMH = _env_float("NECKAR_GUST_SEVERE_KMH", 75.0)

# Weather forecast grid point (core.station) shown on the page.
WEATHER_LOCATION = "om:tuebingen"
