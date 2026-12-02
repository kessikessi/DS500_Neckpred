"""Runs the pipeline jobs on a fixed schedule (service ``scheduler``).

The schedule lives in a crontab-like text file (``docker/schedule.txt``), one
job per line::

    */15 * * * *   heartbeat

The five time fields follow cron syntax and are interpreted in UTC. The rest
of the line are the arguments of ``neckar``. Each job runs in its own process,
so a crashing job never takes down the scheduler. A job is skipped if its
previous run is still going.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    cron: str
    args: tuple[str, ...]

    @property
    def name(self) -> str:
        return " ".join(self.args)


def parse_schedule(text: str) -> list[Entry]:
    """Parse the schedule file. Empty lines and lines starting with # are ignored."""
    entries = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = shlex.split(line)
        if len(parts) < 6:
            raise ValueError(f"Schedule line {number}: expected 5 time fields and a command, got {raw!r}")
        cron, args = " ".join(parts[:5]), tuple(parts[5:])
        CronTrigger.from_crontab(cron, timezone="UTC")  # validates the expression
        entries.append(Entry(cron, args))
    if not entries:
        raise ValueError("The schedule file contains no jobs")
    return entries


def _run(entry: Entry) -> None:
    logger.info("Starting job: neckar %s", entry.name)
    result = subprocess.run([sys.executable, "-m", "neckar.cli", *entry.args], check=False)
    if result.returncode == 0:
        logger.info("Job finished: neckar %s", entry.name)
    else:
        logger.error("Job failed with exit code %d: neckar %s", result.returncode, entry.name)


def run_forever(schedule_path: Path) -> None:
    entries = parse_schedule(schedule_path.read_text(encoding="utf-8"))
    scheduler = BlockingScheduler(timezone="UTC")
    for entry in entries:
        scheduler.add_job(
            _run,
            CronTrigger.from_crontab(entry.cron, timezone="UTC"),
            args=[entry],
            id=entry.name,
            max_instances=1,  # never run the same job twice in parallel
            coalesce=True,  # after a pause, run a missed job once, not many times
            misfire_grace_time=300,
        )
        logger.info("Scheduled %-20s at '%s' (UTC)", entry.name, entry.cron)
    scheduler.start()
