"""Tests of the pipeline package (src/neckar).

The database tests need a PostgreSQL 16 server with a superuser. They are
skipped unless NECKAR_TEST_DB_HOST is set, for example

    NECKAR_TEST_DB_HOST=localhost NECKAR_TEST_DB_PORT=5432 \
    NECKAR_TEST_DB_ADMIN_USER=postgres NECKAR_TEST_DB_ADMIN_PASSWORD=postgres pytest

Each test run creates a fresh database and drops it afterwards. In GitHub
Actions a postgres service container provides the server.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import psycopg
import pytest

from neckar import config
from neckar.jobs.runs import job_run
from neckar.migrate import apply_migrations, discover, ensure_roles
from neckar.scheduler import parse_schedule

REPO = Path(__file__).resolve().parents[1]
MIGRATIONS = REPO / "db" / "migrations"


# --------------------------------------------------------------------------
# Without database
# --------------------------------------------------------------------------


def test_migrations_are_numbered_uniquely():
    found = discover(MIGRATIONS)
    assert found, "no migrations found"
    assert [m.version for m in found] == sorted({m.version for m in found})


def test_discover_rejects_bad_names(tmp_path):
    (tmp_path / "initial.sql").write_text("SELECT 1;")
    with pytest.raises(ValueError):
        discover(tmp_path)


def test_schedule_file_of_the_repo_is_valid():
    entries = parse_schedule((REPO / "docker" / "schedule.txt").read_text())
    assert any(e.args == ("heartbeat",) for e in entries)


def test_schedule_rejects_invalid_lines():
    with pytest.raises(ValueError):
        parse_schedule("*/15 * * *  heartbeat")  # only four time fields
    with pytest.raises(ValueError):
        parse_schedule("# only a comment")


# --------------------------------------------------------------------------
# With database
# --------------------------------------------------------------------------

needs_db = pytest.mark.skipif(not os.getenv("NECKAR_TEST_DB_HOST"), reason="NECKAR_TEST_DB_HOST not set")

PASSWORDS = config.RolePasswords(pipeline="pipe-pw", dashboard="dash-pw", reader_user="betreuer_test", reader="read-pw")


def _target(user: str, password: str, dbname: str) -> config.DbTarget:
    return config.DbTarget(
        host=os.environ["NECKAR_TEST_DB_HOST"],
        port=int(os.getenv("NECKAR_TEST_DB_PORT", "5432")),
        dbname=dbname,
        user=user,
        password=password,
    )


@pytest.fixture()
def database():
    """Fresh database with roles and all migrations applied."""
    admin_user = os.environ["NECKAR_TEST_DB_ADMIN_USER"]
    admin_pw = os.environ["NECKAR_TEST_DB_ADMIN_PASSWORD"]
    name = f"neckar_test_{uuid.uuid4().hex[:8]}"
    maintenance = _target(admin_user, admin_pw, "postgres")
    with psycopg.connect(maintenance.conninfo(), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    try:
        ensure_roles(_target(admin_user, admin_pw, name), PASSWORDS, name)
        apply_migrations(_target(config.ROLE_PIPELINE, PASSWORDS.pipeline, name), MIGRATIONS)
        yield {
            "name": name,
            "admin": _target(admin_user, admin_pw, name),
            "pipeline": _target(config.ROLE_PIPELINE, PASSWORDS.pipeline, name),
            "dashboard": _target(config.ROLE_DASHBOARD, PASSWORDS.dashboard, name),
            "reader": _target(PASSWORDS.reader_user, PASSWORDS.reader, name),
        }
    finally:
        with psycopg.connect(maintenance.conninfo(), autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@needs_db
def test_migrate_is_idempotent(database):
    ensure_roles(database["admin"], PASSWORDS, database["name"])
    assert apply_migrations(database["pipeline"], MIGRATIONS) == []


@needs_db
def test_changed_migration_is_rejected(database, tmp_path):
    for m in discover(MIGRATIONS):
        (tmp_path / m.path.name).write_text(m.path.read_text() + "\n-- edited\n")
    with pytest.raises(RuntimeError, match="was changed"):
        apply_migrations(database["pipeline"], tmp_path)


@needs_db
def test_quarantined_values_are_hidden(database):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        conn.execute("INSERT INTO core.station (station_id, source, name, kind) VALUES ('t', 'test', 'T', 'gauge')")
        conn.execute(
            "INSERT INTO raw.observation (station_id, variable, time, value, source) VALUES "
            "('t', 'water_level', '2026-01-01T00:00Z', 120, 'test'), "
            "('t', 'water_level', '2026-01-01T01:00Z', 999, 'test')"
        )
        conn.execute(
            "INSERT INTO core.quarantine (station_id, variable, time, rule) VALUES ('t', 'water_level', '2026-01-01T01:00Z', 'step')"
        )
        values = [r[0] for r in conn.execute("SELECT value FROM core.observation ORDER BY time")]
    assert values == [120]


@needs_db
def test_dashboard_may_only_write_feedback(database):
    with psycopg.connect(database["dashboard"].conninfo()) as conn:
        conn.execute(
            "INSERT INTO ops.feedback (category, comment, contact_email) VALUES ('other', 'Test', 'a@b.de')"
        )
        conn.commit()
        conn.execute("SELECT count(*) FROM core.observation")  # allowed
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT count(*) FROM raw.observation")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT comment FROM ops.feedback")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM ops.job_run")


@needs_db
def test_reader_sees_feedback_without_email(database):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        conn.execute("INSERT INTO ops.feedback (category, comment, contact_email) VALUES ('other', 'Hi', 'a@b.de')")
    with psycopg.connect(database["reader"].conninfo()) as conn:
        assert conn.execute("SELECT comment FROM ops.feedback").fetchone()[0] == "Hi"
        conn.execute("SELECT count(*) FROM raw.observation")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT contact_email FROM ops.feedback")
        conn.rollback()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("INSERT INTO ops.job_run (job, status) VALUES ('x', 'running')")


@needs_db
def test_job_run_records_success_and_failure(database):
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        with job_run(conn, "ok_job") as run:
            run.rows_written = 3
        with pytest.raises(ZeroDivisionError):
            with job_run(conn, "bad_job"):
                conn.execute("INSERT INTO core.station (station_id, source, name, kind) VALUES ('x', 't', 'X', 'gauge')")
                1 / 0
        rows = dict(conn.execute("SELECT job, status FROM ops.job_run").fetchall())
        leftover = conn.execute("SELECT count(*) FROM core.station WHERE station_id = 'x'").fetchone()[0]
    assert rows == {"ok_job": "success", "bad_job": "failed"}
    assert leftover == 0, "partial work of a failed job must be rolled back"
