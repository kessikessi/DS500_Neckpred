"""Data interface between the dashboard and the forecasting pipeline.

The dashboard never talks to a database, an API or a model directly. It only
calls ``get_provider().get_latest()`` and renders the returned
``ForecastBundle``. ``NECKAR_DATA_PROVIDER`` selects the implementation:
``dummy`` (synthetic data) or ``database`` (PostgreSQL, written by the
pipeline).

Conventions
-----------
* All timestamps are timezone-aware and in UTC.
* Water levels are in cm.
* ``observed`` has columns ``time, level_cm``.
* ``forecast`` has columns ``time, level_cm, lower_cm, upper_cm`` where
  ``lower_cm``/``upper_cm`` describe an uncertainty band (e.g. 10 % / 90 %).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np
import pandas as pd

from app import config


@dataclass(frozen=True)
class ForecastBundle:
    """Everything the dashboard needs for one render."""

    issued_at: pd.Timestamp  # when the forecast was produced (UTC)
    observed: pd.DataFrame  # recent measurements
    forecast: pd.DataFrame  # predicted levels with uncertainty band
    source: str  # human readable description of the data source
    is_placeholder: bool  # True while no real model is connected
    note: str | None = None  # optional hint shown above the page, e.g. about a transitional model


class ForecastProvider(Protocol):
    """Anything that can deliver the latest forecast."""

    def get_latest(self) -> ForecastBundle: ...


class DummyProvider:
    """Synthetic data so the dashboard can be developed without a model.

    The curve is deterministic for a given 15 minute slot, so every reload
    within the same slot shows the same numbers, and a new "forecast" appears
    every 15 minutes just like the real job will produce it.
    """

    base_level_cm = 130.0

    def get_latest(self) -> ForecastBundle:
        now = pd.Timestamp.now(tz="UTC")
        issued_at = now.floor(f"{config.FORECAST_INTERVAL_MIN}min")

        step = pd.Timedelta(minutes=config.FORECAST_INTERVAL_MIN)
        hist_times = pd.date_range(
            end=issued_at, periods=config.HISTORY_HOURS * 4 + 1, freq=step, tz="UTC"
        )
        fc_hours = max(config.CHART_HORIZONS_H)
        fc_times = pd.date_range(
            start=issued_at + step, periods=fc_hours * 4, freq=step, tz="UTC"
        )

        observed = pd.DataFrame(
            {"time": hist_times, "level_cm": self._curve(hist_times, noise_seed=int(issued_at.timestamp()))}
        )

        level = self._curve(fc_times, noise_seed=None)
        lead_h = (fc_times - issued_at).total_seconds().to_numpy() / 3600.0
        spread = 3.0 + 0.6 * lead_h  # uncertainty grows with lead time
        forecast = pd.DataFrame(
            {
                "time": fc_times,
                "level_cm": level,
                "lower_cm": level - spread,
                "upper_cm": level + spread,
            }
        )

        return ForecastBundle(
            issued_at=issued_at,
            observed=observed,
            forecast=forecast,
            source="Platzhalterdaten (synthetisch)",
            is_placeholder=True,
        )

    def _curve(self, times: pd.DatetimeIndex, noise_seed: int | None) -> np.ndarray:
        """Slow wave plus a daily cycle, roughly resembling a river level."""
        t_h = times.asi8 / 3.6e12  # hours since epoch
        level = (
            self.base_level_cm
            + 35.0 * np.sin(2 * np.pi * t_h / 120.0)
            + 4.0 * np.sin(2 * np.pi * t_h / 24.0)
        )
        if noise_seed is not None:
            rng = np.random.default_rng(noise_seed)
            level = level + rng.normal(0.0, 1.0, size=len(times))
        return np.round(level, 1)


MODEL_NOTES = {
    "persistence": (
        "Übergangsmodell: Die Vorhersage schreibt den zuletzt gemessenen Wasserstand für 3 Stunden fort. "
        "Das Band zeigt, wie stark sich der Pegel im letzten Jahr innerhalb dieser Zeit üblicherweise verändert hat. "
        "Das trainierte Modell folgt."
    ),
}


class DatabaseProvider:
    """Measurements and the newest forecast of the active model from PostgreSQL.

    Reads ``core.observation`` (validated measurements) and ``ml.forecast``
    joined with ``ml.model``. The forecast job (``neckar predict``) writes
    them, the dashboard only reads. Uses the database user ``neckar_dashboard``.
    """

    def get_latest(self) -> ForecastBundle:
        import psycopg  # only needed for this provider

        with psycopg.connect(**config.db_conninfo()) as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT m.model_id, m.name, max(f.issued_at)
                  FROM ml.model m JOIN ml.forecast f USING (model_id)
                 WHERE m.is_active AND m.target_station = %s
                 GROUP BY m.model_id, m.name
                """,
                (config.TARGET_STATION,),
            )
            row = cur.fetchone()
            if row is None:
                raise LookupError(f"No forecast of an active model for {config.TARGET_STATION}")
            model_id, model_name, issued_at = row
            cur.execute(
                """
                SELECT target_time, level_cm, lower_cm, upper_cm FROM ml.forecast
                 WHERE model_id = %s AND issued_at = %s ORDER BY target_time
                """,
                (model_id, issued_at),
            )
            forecast = pd.DataFrame(cur.fetchall(), columns=["time", "level_cm", "lower_cm", "upper_cm"])
            cur.execute(
                """
                SELECT time, value FROM core.observation
                 WHERE station_id = %s AND variable = 'water_level'
                   AND time >= %s::timestamptz - make_interval(hours => %s)
                 ORDER BY time
                """,
                (config.TARGET_STATION, issued_at, max(config.CHART_HORIZONS_H)),
            )
            observed = pd.DataFrame(cur.fetchall(), columns=["time", "level_cm"])

        for frame in (forecast, observed):
            frame["time"] = pd.to_datetime(frame["time"], utc=True)
        for column in ("level_cm", "lower_cm", "upper_cm"):
            forecast[column] = forecast[column].astype(float)
        observed["level_cm"] = observed["level_cm"].astype(float)
        return ForecastBundle(
            issued_at=pd.Timestamp(issued_at).tz_convert("UTC"),
            observed=observed,
            forecast=forecast,
            source=f"{config.TARGET_LABEL}, Modell {model_name}",
            is_placeholder=False,
            note=MODEL_NOTES.get(model_name),
        )


_PROVIDERS: dict[str, type] = {
    "dummy": DummyProvider,
    "database": DatabaseProvider,
}


def get_provider() -> ForecastProvider:
    """Return the provider selected via ``NECKAR_DATA_PROVIDER``."""
    try:
        return _PROVIDERS[config.DATA_PROVIDER]()
    except KeyError as exc:
        known = ", ".join(sorted(_PROVIDERS))
        raise ValueError(
            f"Unknown data provider {config.DATA_PROVIDER!r}. Known providers: {known}"
        ) from exc
