"""Record types and helpers shared by all adapters."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import requests

from neckar import __version__

logger = logging.getLogger(__name__)

# German official gauges report in MEZ (UTC+1) all year, without daylight saving.
MEZ = timezone(timedelta(hours=1), "MEZ")

USER_AGENT = f"neckar-forecast/{__version__} (DS500 student project, University of Tuebingen)"


@dataclass(frozen=True)
class Observation:
    """One measured value. ``time`` is timezone-aware (UTC)."""

    station_id: str
    variable: str
    time: datetime
    value: float
    source: str


@dataclass(frozen=True)
class ForecastValue:
    """One value of a forecast issued at ``issued_at`` for ``valid_time`` (both UTC)."""

    location_id: str
    variable: str
    issued_at: datetime
    valid_time: datetime
    value: float
    source: str


@dataclass
class SourceResult:
    observations: list[Observation] = field(default_factory=list)
    forecasts: list[ForecastValue] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # e.g. stations without a current value
    alerts: list = field(default_factory=list)  # weather warnings (sources/dwd_alerts.py)
    alert_cells: tuple = ()  # warn cells the alerts were requested for; their old rows are replaced


def http_get(url: str, *, params: dict | None = None, attempts: int = 3, timeout: float = 30.0) -> requests.Response:
    """GET with a clear user agent and a few retries with growing pauses."""
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            response = requests.get(url, params=params, timeout=timeout, headers={"User-Agent": USER_AGENT})
            response.raise_for_status()
            return response
        except requests.RequestException as exc:
            last = exc
            logger.warning("GET %s failed (attempt %d/%d): %s", url, attempt, attempts, exc)
            if attempt < attempts:
                time.sleep(5 * attempt)
    raise RuntimeError(f"Could not download {url}") from last


def to_float(text: str | float | int | None) -> float | None:
    """Parse German or English decimal text. Missing markers give None."""
    if text is None:
        return None
    if isinstance(text, (int, float)):
        return float(text)
    cleaned = text.strip().replace(",", ".")
    if cleaned in {"", "-", "--", "---"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None
