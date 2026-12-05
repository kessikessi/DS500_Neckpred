"""Roles and schema migrations.

``neckar migrate`` runs once every time the stack starts (service ``migrate``
in ``compose.yaml``). It is safe to run any number of times.

1. As superuser it creates the database roles, or updates their passwords if
   they already exist. Changing a password in ``.env`` and restarting is
   therefore enough to rotate it.
2. As the pipeline user it applies every file ``db/migrations/V<number>__*.sql``
   that has not been applied yet, each in its own transaction, in order of the
   number. Applied files are recorded with a checksum in
   ``meta.schema_migration``. Editing an applied file is an error: add a new
   migration instead.
"""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import psycopg
from psycopg import sql

from neckar import config
from neckar.db import connect

logger = logging.getLogger(__name__)

_FILENAME = re.compile(r"^V(\d+)__([A-Za-z0-9_]+)\.sql$")
_LOCK_ID = 4_815_162_342  # advisory lock, prevents two migrate runs at once


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.path.read_bytes()).hexdigest()


def discover(folder: Path) -> list[Migration]:
    """Find all migration files and check that their numbers are unique."""
    found: dict[int, Migration] = {}
    for path in sorted(folder.glob("*.sql")):
        match = _FILENAME.match(path.name)
        if not match:
            raise ValueError(f"Migration file {path.name} does not match V<number>__<name>.sql")
        version = int(match.group(1))
        if version in found:
            raise ValueError(f"Two migrations with number {version}: {found[version].path.name}, {path.name}")
        found[version] = Migration(version, match.group(2), path)
    return [found[v] for v in sorted(found)]


# --------------------------------------------------------------------------
# Roles (as superuser)
# --------------------------------------------------------------------------


def _role_exists(cur: psycopg.Cursor, role: str) -> bool:
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    return cur.fetchone() is not None


def _upsert_login_role(cur: psycopg.Cursor, role: str, password: str) -> None:
    verb = "ALTER" if _role_exists(cur, role) else "CREATE"
    cur.execute(
        sql.SQL(verb + " ROLE {} LOGIN PASSWORD {}").format(sql.Identifier(role), sql.Literal(password))
    )


def ensure_roles(admin: config.DbTarget, passwords: config.RolePasswords, dbname: str) -> None:
    """Create or update all roles. Requires a superuser connection."""
    with connect(admin, autocommit=True) as conn, conn.cursor() as cur:
        if not _role_exists(cur, config.ROLE_READ):
            cur.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(config.ROLE_READ)))

        _upsert_login_role(cur, config.ROLE_PIPELINE, passwords.pipeline)
        _upsert_login_role(cur, config.ROLE_DASHBOARD, passwords.dashboard)
        if passwords.reader_user:
            _upsert_login_role(cur, passwords.reader_user, passwords.reader)
            cur.execute(
                sql.SQL("GRANT {} TO {}").format(
                    sql.Identifier(config.ROLE_READ), sql.Identifier(passwords.reader_user)
                )
            )

        db = sql.Identifier(dbname)
        # Only our roles may connect. The pipeline may create schemas and temp tables (bulk writes).
        cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(db))
        cur.execute(sql.SQL("GRANT CONNECT, CREATE, TEMPORARY ON DATABASE {} TO {}").format(db, sql.Identifier(config.ROLE_PIPELINE)))
        cur.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                db, sql.Identifier(config.ROLE_DASHBOARD), sql.Identifier(config.ROLE_READ)
            )
        )
    logger.info("Roles are up to date")


# --------------------------------------------------------------------------
# Migrations (as pipeline user)
# --------------------------------------------------------------------------


def apply_migrations(target: config.DbTarget, folder: Path) -> list[Migration]:
    """Apply all pending migrations. Returns the ones applied in this run."""
    migrations = discover(folder)
    applied_now: list[Migration] = []

    with connect(target) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (_LOCK_ID,))
            cur.execute("CREATE SCHEMA IF NOT EXISTS meta")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meta.schema_migration (
                    version     integer PRIMARY KEY,
                    name        text        NOT NULL,
                    checksum    text        NOT NULL,
                    applied_at  timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute("SELECT version, checksum FROM meta.schema_migration")
            done = dict(cur.fetchall())
        conn.commit()

        try:
            for migration in migrations:
                if migration.version in done:
                    if done[migration.version] != migration.checksum:
                        raise RuntimeError(
                            f"Migration {migration.path.name} was changed after it was applied. "
                            "Do not edit applied migrations, add a new one instead."
                        )
                    continue
                logger.info("Applying %s", migration.path.name)
                with conn.transaction(), conn.cursor() as cur:
                    cur.execute(migration.path.read_text(encoding="utf-8"))
                    cur.execute(
                        "INSERT INTO meta.schema_migration (version, name, checksum) VALUES (%s, %s, %s)",
                        (migration.version, migration.name, migration.checksum),
                    )
                applied_now.append(migration)
        finally:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
            conn.commit()

    if applied_now:
        logger.info("Applied %d migration(s)", len(applied_now))
    else:
        logger.info("Schema is up to date (%d migration(s))", len(migrations))
    return applied_now
