"""Automatic plausibility checks.

Suspicious values are never deleted. They are listed in ``core.quarantine``
with the rule that flagged them and disappear from ``core.observation``, which
model and dashboard read. Removing a quarantine row brings a value back.

Rules (limits per variable in ``core.variable``)

* ``range``: value below ``min_value`` or above ``max_value``
* ``spike``: a single value that jumps by more than ``max_step`` away from
  BOTH neighbours (each at most 2 hours away) in the same direction, so it
  goes up and comes straight back down, or the reverse. A steady rise is never
  flagged: a summer flood at Kirchentellinsfurt can climb more than 100 cm in
  an hour (28.06.2021), and those values are exactly what the model must see.
  The newest value of a series has no next neighbour yet and is checked on the
  next run.
* ``flatline``: water level or discharge with exactly the same value for at
  least 48 hours, a typical sign of a stuck sensor. The window is long on
  purpose: behind a weir the level can stay on the same centimetre for hours.

Checks only look at values from ``since`` on, so a run every 15 minutes is cheap.
Each rule is idempotent: running it twice adds nothing.
"""

from __future__ import annotations

from datetime import datetime

import psycopg

RANGE_SQL = """
INSERT INTO core.quarantine (station_id, variable, time, rule, detail)
SELECT o.station_id, o.variable, o.time, 'range',
       format('%%s %%s outside %%s to %%s', o.value, v.unit, coalesce(v.min_value::text, '-'), coalesce(v.max_value::text, '-'))
  FROM raw.observation o JOIN core.variable v USING (variable)
 WHERE o.time >= %(since)s
   AND ((v.min_value IS NOT NULL AND o.value < v.min_value) OR (v.max_value IS NOT NULL AND o.value > v.max_value))
ON CONFLICT DO NOTHING
"""

SPIKE_SQL = """
WITH series AS (
    SELECT o.station_id, o.variable, o.time, o.value,
           lag(o.value) OVER w AS prev_value, lag(o.time) OVER w AS prev_time,
           lead(o.value) OVER w AS next_value, lead(o.time) OVER w AS next_time
      FROM raw.observation o
     WHERE o.time >= %(since)s::timestamptz - interval '2 hours'
       AND NOT EXISTS (SELECT 1 FROM core.quarantine q
                        WHERE q.rule = 'range' AND q.station_id = o.station_id
                          AND q.variable = o.variable AND q.time = o.time)
    WINDOW w AS (PARTITION BY o.station_id, o.variable ORDER BY o.time)
)
INSERT INTO core.quarantine (station_id, variable, time, rule, detail)
SELECT s.station_id, s.variable, s.time, 'spike',
       format('%%s %%s, neighbours %%s and %%s', s.value, v.unit, s.prev_value, s.next_value)
  FROM series s JOIN core.variable v USING (variable)
 WHERE s.time >= %(since)s AND v.max_step IS NOT NULL
   AND s.prev_time >= s.time - interval '2 hours'
   AND s.next_time <= s.time + interval '2 hours'
   AND abs(s.value - s.prev_value) > v.max_step
   AND abs(s.value - s.next_value) > v.max_step
   AND sign(s.value - s.prev_value) = sign(s.value - s.next_value)
ON CONFLICT DO NOTHING
"""

FLATLINE_SQL = """
WITH series AS (
    SELECT o.station_id, o.variable, o.time, o.value,
           o.value IS DISTINCT FROM lag(o.value) OVER w AS changed
      FROM raw.observation o
     WHERE o.variable IN ('water_level', 'discharge')
       AND o.time >= %(since)s::timestamptz - interval '48 hours'
    WINDOW w AS (PARTITION BY o.station_id, o.variable ORDER BY o.time)
), runs AS (
    SELECT *, sum(changed::int) OVER (PARTITION BY station_id, variable ORDER BY time) AS run_id FROM series
), long_runs AS (
    SELECT station_id, variable, run_id
      FROM runs GROUP BY station_id, variable, run_id
    HAVING max(time) - min(time) >= interval '48 hours'
)
INSERT INTO core.quarantine (station_id, variable, time, rule, detail)
SELECT r.station_id, r.variable, r.time, 'flatline', format('value %%s unchanged for at least 48 hours', r.value)
  FROM runs r JOIN long_runs l USING (station_id, variable, run_id)
 WHERE r.time >= %(since)s
ON CONFLICT DO NOTHING
"""


def run_checks(conn: psycopg.Connection, since: datetime) -> dict[str, int]:
    """Apply all rules to values from ``since`` on. Returns new quarantine rows per rule."""
    counts = {}
    with conn.cursor() as cur:
        for rule, statement in [("range", RANGE_SQL), ("spike", SPIKE_SQL), ("flatline", FLATLINE_SQL)]:
            cur.execute(statement, {"since": since})
            counts[rule] = cur.rowcount
    return counts
