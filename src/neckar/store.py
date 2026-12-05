"""Writing source records into the raw tables and reading the station list.

Writes go through a temporary table and ``COPY``, so tens of thousands of rows
per call are cheap (the bootstrap loads millions). Existing rows are only
updated when the value changed, so polling the same value again writes nothing.
"""

from __future__ import annotations

from collections.abc import Iterable

import psycopg

from neckar.sources.base import ForecastValue, Observation

BATCH = 50_000


def _batches(rows: Iterable, size: int = BATCH):
    batch = []
    for row in rows:
        batch.append(row)
        if len(batch) >= size:
            yield batch
            batch = []
    if batch:
        yield batch


def write_observations(conn: psycopg.Connection, observations: Iterable[Observation]) -> int:
    """Insert or update observations. Returns the number of rows written."""
    written = 0
    with conn.cursor() as cur:
        cur.execute(
            "CREATE TEMP TABLE IF NOT EXISTS tmp_observation "
            "(station_id text, variable text, time timestamptz, value double precision, source text) ON COMMIT DELETE ROWS"
        )
        for batch in _batches(observations):
            with cur.copy("COPY tmp_observation (station_id, variable, time, value, source) FROM STDIN") as copy:
                for o in batch:
                    copy.write_row((o.station_id, o.variable, o.time, o.value, o.source))
            cur.execute(
                """
                INSERT INTO raw.observation AS t (station_id, variable, time, value, source)
                SELECT DISTINCT ON (station_id, variable, time) station_id, variable, time, value, source
                  FROM tmp_observation ORDER BY station_id, variable, time
                ON CONFLICT (station_id, variable, time) DO UPDATE
                   SET value = EXCLUDED.value, source = EXCLUDED.source, fetched_at = now()
                 WHERE t.value IS DISTINCT FROM EXCLUDED.value
                """
            )
            written += cur.rowcount
            cur.execute("TRUNCATE tmp_observation")
    return written


def write_forecasts(conn: psycopg.Connection, forecasts: Iterable[ForecastValue]) -> int:
    """Insert or update forecast values. Returns the number of rows written."""
    written = 0
    with conn.cursor() as cur:
        cur.execute(
            "CREATE TEMP TABLE IF NOT EXISTS tmp_forecast (location_id text, variable text, issued_at timestamptz, "
            "valid_time timestamptz, value double precision, source text) ON COMMIT DELETE ROWS"
        )
        for batch in _batches(forecasts):
            with cur.copy("COPY tmp_forecast (location_id, variable, issued_at, valid_time, value, source) FROM STDIN") as copy:
                for f in batch:
                    copy.write_row((f.location_id, f.variable, f.issued_at, f.valid_time, f.value, f.source))
            cur.execute(
                """
                INSERT INTO raw.weather_forecast AS t (location_id, variable, issued_at, valid_time, value, source)
                SELECT DISTINCT ON (location_id, variable, issued_at, valid_time)
                       location_id, variable, issued_at, valid_time, value, source
                  FROM tmp_forecast ORDER BY location_id, variable, issued_at, valid_time
                ON CONFLICT (location_id, variable, issued_at, valid_time) DO UPDATE
                   SET value = EXCLUDED.value, source = EXCLUDED.source, fetched_at = now()
                 WHERE t.value IS DISTINCT FROM EXCLUDED.value
                """
            )
            written += cur.rowcount
            cur.execute("TRUNCATE tmp_forecast")
    return written


def stations_by_meta(conn: psycopg.Connection, source: str, key: str) -> dict[str, str]:
    """Map ``meta[key]`` (an external id) to station_id for all stations of one source."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT meta ->> %s, station_id FROM core.station WHERE source = %s AND meta ? %s ORDER BY station_id",
            (key, source, key),
        )
        return dict(cur.fetchall())


def station_location(conn: psycopg.Connection, station_id: str) -> tuple[float, float]:
    with conn.cursor() as cur:
        cur.execute("SELECT lat, lon FROM core.station WHERE station_id = %s", (station_id,))
        row = cur.fetchone()
    if row is None or None in row:
        raise RuntimeError(f"Station {station_id} has no coordinates in core.station")
    return row


def replace_alerts(conn: psycopg.Connection, cells, alerts, fetched_at=None) -> int:
    """Replace the stored weather warnings of the given warn cells by the current set."""
    from datetime import datetime, timezone

    fetched_at = fetched_at or datetime.now(timezone.utc)
    cells = [int(c) for c in cells]
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("DELETE FROM raw.weather_alert WHERE warn_cell_id = ANY(%s)", (cells,))
        for a in alerts:
            t = a.texts
            cur.execute(
                """
                INSERT INTO raw.weather_alert
                    (alert_id, warn_cell_id, fetched_at, status, severity, urgency, certainty, response_type,
                     event_code, effective, onset, expires, event_de, event_en, headline_de, headline_en,
                     description_de, description_en, instruction_de, instruction_en)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (alert_id, warn_cell_id) DO NOTHING
                """,
                (a.alert_id, a.warn_cell_id, fetched_at, a.status, a.severity, a.urgency, a.certainty,
                 a.response_type, a.event_code, a.effective, a.onset, a.expires,
                 t.get("event_de"), t.get("event_en"), t.get("headline_de"), t.get("headline_en"),
                 t.get("description_de"), t.get("description_en"), t.get("instruction_de"), t.get("instruction_en")),
            )
    return len(alerts)
