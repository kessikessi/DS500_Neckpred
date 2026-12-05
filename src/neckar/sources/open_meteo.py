"""Weather forecasts from Open-Meteo (https://open-meteo.com, free, no key).

One grid point near Tuebingen, hourly temperature, precipitation and
precipitation probability (the same variables as ``data/moe_raw/open_meteo.csv``)
plus wind speed, direction and gusts in km/h, visibility in m and the WMO
weather code for the dashboard (fog and thunderstorm hints).
Each call also returns the last two days, which the model uses as a
weather history. Times are requested in UTC.

Open-Meteo does not say when the underlying weather model ran. The issue time
stored is therefore the full hour at which the forecast was fetched.
"""

from __future__ import annotations

from datetime import datetime, timezone

from neckar.sources.base import ForecastValue, SourceResult, http_get

API_URL = "https://api.open-meteo.com/v1/forecast"
SOURCE = "open_meteo"
VARIABLES = {
    "temperature_2m": "temperature_air",
    "precipitation": "precipitation",
    "precipitation_probability": "precipitation_probability",
    "wind_speed_10m": "wind_speed",
    "wind_direction_10m": "wind_direction",
    "wind_gusts_10m": "wind_gusts",
    "visibility": "visibility",
    "weather_code": "weather_code",
}


def forecasts_from_response(data: dict, location_id: str, issued_at: datetime) -> list[ForecastValue]:
    if data.get("utc_offset_seconds", 0) != 0:
        raise ValueError("Open-Meteo answered in local time, expected UTC (timezone=GMT)")
    hourly = data["hourly"]
    times = [datetime.fromisoformat(t).replace(tzinfo=timezone.utc) for t in hourly["time"]]
    out = []
    for api_name, variable in VARIABLES.items():
        for valid_time, value in zip(times, hourly.get(api_name, []), strict=False):
            if value is not None:
                out.append(ForecastValue(location_id, variable, issued_at, valid_time, float(value), SOURCE))
    return out


def fetch(location_id: str, lat: float, lon: float, *, now: datetime | None = None) -> SourceResult:
    now = now or datetime.now(timezone.utc)
    params = {
        "latitude": lat,
        "longitude": lon,
        "hourly": ",".join(VARIABLES),
        "past_days": 2,
        "forecast_days": 4,
        "timezone": "GMT",
    }
    data = http_get(API_URL, params=params).json()
    issued_at = now.replace(minute=0, second=0, microsecond=0)
    return SourceResult(forecasts=forecasts_from_response(data, location_id, issued_at))
