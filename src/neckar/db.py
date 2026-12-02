"""Database connections with retries.

The database may still be starting when a job begins (for example right after
``docker compose up``). ``connect`` therefore retries for a while before it
gives up with a clear error message.
"""

from __future__ import annotations

import logging
import time

import psycopg

from neckar.config import DbTarget

logger = logging.getLogger(__name__)


def connect(target: DbTarget, *, attempts: int = 10, wait_s: float = 3.0, autocommit: bool = False) -> psycopg.Connection:
    """Open a connection, retrying while the database is not reachable yet."""
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return psycopg.connect(target.conninfo(), autocommit=autocommit)
        except psycopg.OperationalError as exc:
            if "authentication failed" in str(exc):
                # A wrong password does not fix itself, fail at once.
                raise RuntimeError(f"Database login failed for user {target.user}. Check the password in .env.") from exc
            last_error = exc
            logger.warning(
                "Database %s@%s:%s not reachable (attempt %d/%d): %s",
                target.user, target.host, target.port, attempt, attempts, str(exc).strip(),
            )
            if attempt < attempts:
                time.sleep(wait_s)
    raise RuntimeError(f"Could not connect to the database after {attempts} attempts") from last_error
