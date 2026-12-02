"""Bookkeeping of job runs in ``ops.job_run``.

Every job wraps its work in ``job_run``. The run is recorded as ``running``
before the work starts and as ``success`` or ``failed`` afterwards, in a
separate transaction, so a failed job still leaves a trace. The dashboard
uses this table for "last updated" and for warnings about stale data.

Example::

    with job_run(conn, "ingest_dwd") as run:
        rows = write_observations(...)
        run.rows_written = rows
"""

from __future__ import annotations

import json
import logging
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator

import psycopg

logger = logging.getLogger(__name__)


@dataclass
class Run:
    run_id: int
    job: str
    rows_written: int | None = None
    message: str | None = None
    details: dict = field(default_factory=dict)


@contextmanager
def job_run(conn: psycopg.Connection, job: str) -> Iterator[Run]:
    """Record one run of ``job``. Re-raises any exception after recording it."""
    with conn.cursor() as cur:
        cur.execute("INSERT INTO ops.job_run (job, status) VALUES (%s, 'running') RETURNING run_id", (job,))
        run = Run(run_id=cur.fetchone()[0], job=job)
    conn.commit()
    logger.info("Job %s started (run %d)", job, run.run_id)

    try:
        yield run
    except BaseException as exc:
        conn.rollback()  # discard the job's partial work
        message = f"{type(exc).__name__}: {exc}"[:2000]
        _finish(conn, run, "failed", message, {**run.details, "traceback": traceback.format_exc()[-8000:]})
        logger.error("Job %s failed (run %d): %s", job, run.run_id, message)
        raise
    else:
        conn.commit()
        _finish(conn, run, "success", run.message, run.details)
        logger.info("Job %s finished (run %d, rows=%s)", job, run.run_id, run.rows_written)


def _finish(conn: psycopg.Connection, run: Run, status: str, message: str | None, details: dict) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE ops.job_run
               SET status = %s, finished_at = now(), rows_written = %s, message = %s, details = %s
             WHERE run_id = %s
            """,
            (status, run.rows_written, message, json.dumps(details), run.run_id),
        )
    conn.commit()
