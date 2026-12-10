"""Command line entry point: ``neckar <command>``.

Commands

    migrate     create or update roles, then apply pending schema migrations
    scheduler   run the jobs from the schedule file until stopped
    ingest      fetch new values from LUBW, DWD and Open-Meteo, then validate
    bootstrap   load historical CSV files from a folder
    validate    run the plausibility checks again for the last days
    predict     write the current forecast (transitional persistence model)
    notify-feedback  forward new dashboard feedback as GitHub issues
    sensor      receive the jetty sensor from The Things Network (runs permanently)
    heartbeat   minimal job that only records a run (checks the whole chain)
    status      show the newest job runs

Every command can also be started by hand on the server, for example
``docker compose run --rm scheduler neckar status``.
"""

from __future__ import annotations

import argparse
import logging
import sys

from neckar import __version__, config


def _setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
    )


def cmd_migrate(_: argparse.Namespace) -> None:
    from neckar.migrate import apply_migrations, ensure_roles

    pipeline = config.pipeline_db()
    ensure_roles(config.admin_db(), config.role_passwords(), pipeline.dbname)
    apply_migrations(pipeline, config.migrations_dir())


def cmd_scheduler(_: argparse.Namespace) -> None:
    from neckar.scheduler import run_forever

    run_forever(config.schedule_file())


def cmd_heartbeat(_: argparse.Namespace) -> None:
    from neckar.db import connect
    from neckar.jobs.runs import job_run

    with connect(config.pipeline_db()) as conn, job_run(conn, "heartbeat") as run:
        run.message = f"neckar {__version__}"


def cmd_ingest(args: argparse.Namespace) -> None:
    from neckar.db import connect
    from neckar.jobs import ingest

    only = [s.strip() for s in args.only.split(",")] if args.only else None
    with connect(config.pipeline_db()) as conn:
        if not ingest.run(conn, only):
            raise SystemExit(1)


def cmd_bootstrap(args: argparse.Namespace) -> None:
    from datetime import datetime, timezone
    from pathlib import Path

    from neckar.db import connect
    from neckar.jobs import bootstrap

    since = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc)
    with connect(config.pipeline_db()) as conn:
        written = bootstrap.run(conn, Path(args.folder), since)
    print(f"{sum(written.values())} rows written from {len(written)} file(s)")


def cmd_validate(args: argparse.Namespace) -> None:
    from datetime import datetime, timedelta, timezone

    from neckar.db import connect
    from neckar.jobs import ingest

    with connect(config.pipeline_db()) as conn:
        counts = ingest.validate(conn, datetime.now(timezone.utc) - timedelta(days=args.days))
    print("new quarantine rows: " + ", ".join(f"{k}={v}" for k, v in counts.items()))


def cmd_predict(_: argparse.Namespace) -> None:
    from neckar.db import connect
    from neckar.jobs import predict

    with connect(config.pipeline_db()) as conn:
        predict.run(conn)


def cmd_notify(_: argparse.Namespace) -> None:
    from neckar.db import connect
    from neckar.jobs import notify

    with connect(config.pipeline_db()) as conn:
        notify.run(conn)


def cmd_sensor(_: argparse.Namespace) -> None:
    from neckar.db import connect
    from neckar.jobs import sensor
    from neckar.sources import ttn

    settings = ttn.settings()
    if not settings.api_key:
        sensor.idle()
    with connect(config.pipeline_db()) as conn:
        sensor.run(conn, settings)


def cmd_status(args: argparse.Namespace) -> None:
    from neckar.db import connect

    with connect(config.pipeline_db()) as conn, conn.cursor() as cur:
        cur.execute(
            """
            SELECT job, status, started_at, finished_at, rows_written, coalesce(message, '')
              FROM ops.job_run ORDER BY started_at DESC LIMIT %s
            """,
            (args.limit,),
        )
        rows = cur.fetchall()
    if not rows:
        print("No job runs yet.")
    for job, status, started, finished, n, message in rows:
        duration = f"{(finished - started).total_seconds():.1f}s" if finished else "-"
        print(f"{started:%Y-%m-%d %H:%M:%S}Z  {job:<20} {status:<8} {duration:>8}  rows={n}  {message}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="neckar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", action="version", version=f"neckar {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="create roles and apply migrations").set_defaults(func=cmd_migrate)
    sub.add_parser("scheduler", help="run scheduled jobs").set_defaults(func=cmd_scheduler)
    ingest = sub.add_parser("ingest", help="fetch new values and validate")
    ingest.add_argument("--only", help="comma separated subset of: lubw,dwd,open_meteo,dwd_recent")
    ingest.set_defaults(func=cmd_ingest)
    boot = sub.add_parser("bootstrap", help="load historical CSV files")
    boot.add_argument("folder", help="folder with LUBW, DWD and Open-Meteo CSV files (searched recursively)")
    boot.add_argument("--since", default="2000-01-01", help="ignore values before this date (default 2000-01-01)")
    boot.set_defaults(func=cmd_bootstrap)
    val = sub.add_parser("validate", help="run plausibility checks again")
    val.add_argument("--days", type=int, default=3)
    val.set_defaults(func=cmd_validate)
    sub.add_parser("predict", help="write the current forecast").set_defaults(func=cmd_predict)
    sub.add_parser("notify-feedback", help="forward feedback as GitHub issues").set_defaults(func=cmd_notify)
    sub.add_parser("sensor", help="receive the jetty sensor (runs permanently)").set_defaults(func=cmd_sensor)
    sub.add_parser("heartbeat", help="record a test run").set_defaults(func=cmd_heartbeat)
    status = sub.add_parser("status", help="show the newest job runs")
    status.add_argument("--limit", type=int, default=20)
    status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    _setup_logging()
    try:
        args.func(args)
    except Exception:
        logging.getLogger("neckar").exception("Command %s failed", args.command)
        sys.exit(1)


if __name__ == "__main__":
    main()
