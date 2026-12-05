"""Pure helper logic for the page: traffic light, trends, age (no web or database imports)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta

from app import config


@dataclass(frozen=True)
class RowingStatus:
    key: str  # "ok", "caution" or "stop"; used as CSS class
    label: str  # short German label for the page
    detail: str  # one sentence explanation

    def as_dict(self) -> dict:
        return asdict(self)


def classify_level(level_cm: float) -> RowingStatus:
    """Map a water level to a traffic light status for rowers."""
    low, high, margin = config.LEVEL_LOW_CM, config.LEVEL_HIGH_CM, config.WARN_MARGIN_CM
    if level_cm < low:
        return RowingStatus("stop", "Zu wenig Wasser", "Der Steg liegt voraussichtlich trocken.")
    if level_cm > high:
        return RowingStatus("stop", "Zu viel Wasser", "Die Strömung ist voraussichtlich zu stark.")
    if level_cm < low + margin:
        return RowingStatus("caution", "Grenzwertig niedrig", "Nahe an der Untergrenze, bitte vor Ort prüfen.")
    if level_cm > high - margin:
        return RowingStatus("caution", "Grenzwertig hoch", "Nahe an der Obergrenze, bitte vor Ort prüfen.")
    return RowingStatus("ok", "Rudern möglich", "Der Wasserstand liegt im üblichen Bereich.")


def trend(series: list[tuple[datetime, float]], hours: float = config.TREND_HOURS,
          tolerance: float = config.TREND_TOLERANCE_CM) -> dict | None:
    """Measured change from ``hours`` before the newest value until the newest value.

    ``series`` is a list of (time, value) sorted by time. The earlier value is
    the one closest to ``newest - hours``, at most 45 minutes away. Returns
    None if there is no such value (gap in the data).
    """
    if not series:
        return None
    latest_time, latest = series[-1]
    target = latest_time - timedelta(hours=hours)
    candidates = [(abs(t - target), v) for t, v in series if abs(t - target) <= timedelta(minutes=45)]
    if not candidates:
        return None
    earlier = min(candidates, key=lambda c: c[0])[1]
    change = latest - earlier
    if change > tolerance:
        arrow, text = "↗", "steigend"
    elif change < -tolerance:
        arrow, text = "↘", "fallend"
    else:
        arrow, text = "→", "stabil"
    return {"arrow": arrow, "text": text, "change": round(change, 1), "hours": hours}


def age_minutes(then: datetime, now: datetime) -> int:
    return max(0, int((now - then).total_seconds() // 60))
