"""Settings of the pipeline, read from environment variables only.

Nothing in the code may depend on a specific server, path or provider. Every
value that differs between a laptop and the server comes from the
environment (usually the ``.env`` file read by Docker Compose).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# Fixed role names. They are referenced in the SQL migrations, so they are not
# configurable. Only passwords (and the name of the supervisors' login) are.
ROLE_PIPELINE = "neckar_pipeline"
ROLE_DASHBOARD = "neckar_dashboard"
ROLE_READ = "neckar_read"  # group role without login, granted to the supervisors

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _env(name: str, default: str | None = None, *, required: bool = False) -> str | None:
    value = os.getenv(name, default)
    if required and not value:
        raise RuntimeError(f"Environment variable {name} is not set. See .env.example.")
    return value


@dataclass(frozen=True)
class DbTarget:
    """Connection parameters for one database user."""

    host: str
    port: int
    dbname: str
    user: str
    password: str

    def conninfo(self) -> str:
        # psycopg accepts keyword arguments; building them here keeps
        # passwords with special characters safe (no URL encoding needed).
        from psycopg.conninfo import make_conninfo

        return make_conninfo(
            host=self.host,
            port=self.port,
            dbname=self.dbname,
            user=self.user,
            password=self.password,
            application_name="neckar",
            connect_timeout=10,
            options="-c TimeZone=UTC",  # all timestamps in UTC, independent of the server
        )


def _target(user_var: str, password_var: str, default_user: str | None = None) -> DbTarget:
    return DbTarget(
        host=_env("NECKAR_DB_HOST", "localhost"),
        port=int(_env("NECKAR_DB_PORT", "5432")),
        dbname=_env("NECKAR_DB_NAME", "neckar"),
        user=_env(user_var, default_user, required=True),
        password=_env(password_var, required=True),
    )


def pipeline_db() -> DbTarget:
    """Database user of all pipeline jobs. Owns the schemas."""
    return _target("NECKAR_DB_USER", "NECKAR_DB_PASSWORD", ROLE_PIPELINE)


def admin_db() -> DbTarget:
    """Superuser, only used by ``neckar migrate`` to create and update roles."""
    return _target("NECKAR_DB_ADMIN_USER", "NECKAR_DB_ADMIN_PASSWORD")


@dataclass(frozen=True)
class RolePasswords:
    pipeline: str
    dashboard: str
    reader_user: str | None
    reader: str | None


def role_passwords() -> RolePasswords:
    """Passwords of the login roles that ``neckar migrate`` keeps in sync."""
    reader_user = _env("NECKAR_READER_USER") or None
    return RolePasswords(
        pipeline=_env("NECKAR_DB_PASSWORD", required=True),
        dashboard=_env("NECKAR_DASHBOARD_PASSWORD", required=True),
        reader_user=reader_user,
        reader=_env("NECKAR_READER_PASSWORD", required=bool(reader_user)),
    )


def migrations_dir() -> Path:
    """Folder with the SQL migrations (``db/migrations`` in the repo)."""
    return Path(_env("NECKAR_MIGRATIONS_DIR", str(_REPO_ROOT / "db" / "migrations")))


def schedule_file() -> Path:
    """Crontab-like file that defines when which job runs."""
    return Path(_env("NECKAR_SCHEDULE_FILE", str(_REPO_ROOT / "docker" / "schedule.txt")))
