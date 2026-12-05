"""Job ``neckar predict``: write the current forecast into ``ml.forecast``.

Transitional model until the trained model from ``code/`` is connected:
**persistence**. The newest measured water level at Kirchentellinsfurt is
carried forward unchanged for the next 3 hours, in 15-minute steps.

The uncertainty band is empirical: for each lead time (rounded up to full
hours) the 5 % and 95 % quantiles of the real water level changes over that
many hours in the last 365 days. It answers "how much did the level usually
move within h hours?" and widens with the lead time. It is not calibrated like
the conformal intervals of the real model.

Persistence is also the benchmark the trained model has to beat (see
``START_HIER.md``), so keeping it running later costs nothing.
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone

import psycopg

from neckar.jobs.runs import job_run

TARGET_STATION = "lubw:kirchentellinsfurt"
MODEL_NAME = "persistence"
MODEL_VERSION = "1"
HORIZON = timedelta(hours=3)
STEP = timedelta(minutes=15)
MAX_OBSERVATION_AGE = timedelta(hours=2)
BAND_QUANTILES = (0.05, 0.95)

def _band_sql(hours: int) -> str:
    """One pass over the hourly series: the change over k hours via lag(k), k = 1..hours.

    A pair only counts if the two hours are exactly k hours apart (no gap).
    """
    lags = ",\n           ".join(
        f"v - lag(v, {k}) OVER w AS d{k}, t - lag(t, {k}) OVER w AS g{k}" for k in range(1, hours + 1)
    )
    stats = ",\n       ".join(
        f"percentile_cont(%(lo)s) WITHIN GROUP (ORDER BY d{k}) FILTER (WHERE g{k} = interval '{k} hours'), "
        f"percentile_cont(%(hi)s) WITHIN GROUP (ORDER BY d{k}) FILTER (WHERE g{k} = interval '{k} hours'), "
        f"count(*) FILTER (WHERE g{k} = interval '{k} hours')"
        for k in range(1, hours + 1)
    )
    return f"""
WITH hourly AS (
    SELECT date_trunc('hour', time) AS t, avg(value) AS v
      FROM core.observation
     WHERE station_id = %(station)s AND variable = 'water_level'
       AND time >= %(now)s::timestamptz - interval '365 days'
     GROUP BY 1
), diffs AS (
    SELECT {lags}
      FROM hourly
    WINDOW w AS (ORDER BY t)
)
SELECT {stats}
  FROM diffs
"""


def ensure_model(conn: psycopg.Connection) -> int:
    """Register the persistence model and make it the active one for its target."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO ml.model (name, version, target_station, trained_at, metrics, artifact_path)
            VALUES (%s, %s, %s, now(), %s, 'builtin:persistence')
            ON CONFLICT (name, version) DO UPDATE SET name = EXCLUDED.name
            RETURNING model_id, is_active
            """,
            (MODEL_NAME, MODEL_VERSION, TARGET_STATION, json.dumps({
                "description": "Letzter Messwert wird 3 Stunden fortgeschrieben (Uebergangsmodell)",
                "band": "5 bis 95 Prozent der Wasserstandsaenderungen der letzten 365 Tage",
            })),
        )
        model_id, is_active = cur.fetchone()
        if not is_active:
            # Only take over if no other model is active for this target.
            cur.execute("SELECT 1 FROM ml.model WHERE target_station = %s AND is_active", (TARGET_STATION,))
            if cur.fetchone() is None:
                cur.execute("UPDATE ml.model SET is_active = true WHERE model_id = %s", (model_id,))
    return model_id


def latest_level(conn: psycopg.Connection) -> tuple[datetime, float]:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT time, value FROM core.observation
             WHERE station_id = %s AND variable = 'water_level'
             ORDER BY time DESC LIMIT 1
            """,
            (TARGET_STATION,),
        )
        row = cur.fetchone()
    if row is None:
        raise RuntimeError(f"No water level for {TARGET_STATION} in core.observation")
    return row


def change_band(conn: psycopg.Connection, now: datetime, hours: int) -> dict[int, tuple[float, float]]:
    """Quantiles of the level change over 1..hours hours, keyed by hours."""
    with conn.cursor() as cur:
        cur.execute(_band_sql(hours), {"station": TARGET_STATION, "now": now,
                                       "lo": BAND_QUANTILES[0], "hi": BAND_QUANTILES[1]})
        values = cur.fetchone()
    band = {}
    for k in range(1, hours + 1):
        lo, hi, n = values[3 * (k - 1): 3 * k]
        if n >= 100:
            band[k] = (lo, hi)
    missing = [k for k in range(1, hours + 1) if k not in band]
    if missing:
        raise RuntimeError(f"Not enough history for the uncertainty band (hours {missing})")
    return band


def run(conn: psycopg.Connection, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    with job_run(conn, "predict") as run_entry:
        model_id = ensure_model(conn)
        observed_at, level = latest_level(conn)
        age = now - observed_at
        if age > MAX_OBSERVATION_AGE:
            raise RuntimeError(f"Newest water level is from {observed_at:%Y-%m-%d %H:%M} UTC, {age} old")

        issued_at = now.replace(second=0, microsecond=0) - timedelta(minutes=now.minute % 15)
        hours = math.ceil(HORIZON / timedelta(hours=1))
        band = change_band(conn, now, hours)

        rows = []
        lead = STEP
        while lead <= HORIZON:
            lo, hi = band[math.ceil(lead / timedelta(hours=1))]
            rows.append((model_id, issued_at, issued_at + lead, level, level + min(lo, 0.0), level + max(hi, 0.0)))
            lead += STEP
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO ml.forecast (model_id, issued_at, target_time, level_cm, lower_cm, upper_cm)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (model_id, issued_at, target_time) DO UPDATE
                   SET level_cm = EXCLUDED.level_cm, lower_cm = EXCLUDED.lower_cm, upper_cm = EXCLUDED.upper_cm
                """,
                rows,
            )
        run_entry.rows_written = len(rows)
        run_entry.message = f"{MODEL_NAME}: {level:.0f} cm from {observed_at:%H:%M} UTC, issued {issued_at:%H:%M} UTC"
        run_entry.details = {"observed_at": observed_at.isoformat(), "level_cm": level,
                             "band": {str(k): [round(lo, 1), round(hi, 1)] for k, (lo, hi) in band.items()}}
    return len(rows)
