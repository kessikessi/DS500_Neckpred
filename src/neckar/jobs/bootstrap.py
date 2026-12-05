"""Job ``neckar bootstrap <folder>``: load historical data from files.

Live polling only starts today. The history the model needs (up to 30 days
back for its features, decades for training) comes from the files the team
exported. The command walks the folder and recognises three kinds of file by
their header

* LUBW exports ("Messwerte der Station ..."), semicolon separated with the
  columns Messstellennummer, Parameter, Messzeitpunkt, Zeitbezug, Messwert.
  Times in MEZ. Matched to stations by ``meta.lubw_nr``.
* DWD hourly tables (``station_id,timestamp,...,precipitation_amount,...``),
  timestamps in UTC as delivered by the ``wetterdienst`` package.
* Open-Meteo CSV exports (first line starts with ``latitude,longitude``),
  times in the offset given in the file. Stored as forecasts whose issue time
  equals the valid time, because the export does not say when they were issued.

In the repo these files live in ``data/intermediate`` and ``data/moe_raw``.
Loading is idempotent: running it again only writes changed values.
"""

from __future__ import annotations

import csv
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from neckar import store
from neckar.jobs.runs import job_run
from neckar.sources.base import MEZ, ForecastValue, Observation, to_float
from neckar.validation import run_checks

logger = logging.getLogger(__name__)

LUBW_PARAMETERS = {"Wasserstand W": "water_level", "Abfluss Q": "discharge"}
DWD_COLUMNS = {"precipitation_amount": "precipitation", "temperature_air_2m": "temperature_air"}
OPEN_METEO_COLUMNS = {
    "temperature_2m (°C)": "temperature_air",
    "precipitation (mm)": "precipitation",
    "precipitation_probability (%)": "precipitation_probability",
}


def detect(path: Path) -> str | None:
    with path.open(encoding="utf-8-sig", errors="replace") as handle:
        first = handle.readline()
    if "Messstellennummer" in first and "Messwert" in first:
        return "lubw"
    if first.startswith("station_id,timestamp") and "precipitation_amount" in first:
        return "dwd"
    if first.startswith("latitude,longitude"):
        return "open_meteo"
    return None


def read_lubw(path: Path, stations: dict[str, str], since: datetime) -> Iterator[Observation]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        for row in csv.DictReader(handle, delimiter=";"):
            station_id = stations.get((row.get("Messstellennummer") or "").strip())
            variable = LUBW_PARAMETERS.get((row.get("Parameter") or "").strip())
            if station_id is None or variable is None:
                continue
            if (row.get("Zeitbezug") or "MEZ").strip() != "MEZ":
                raise ValueError(f"{path.name}: unexpected time reference {row.get('Zeitbezug')!r}")
            value = to_float(row.get("Messwert"))
            if value is None or value <= -999 or (variable == "discharge" and value < 0):
                continue
            t = datetime.strptime(row["Messzeitpunkt"].strip(), "%d.%m.%Y %H:%M").replace(tzinfo=MEZ).astimezone(timezone.utc)
            if t >= since:
                yield Observation(station_id, variable, t, value, "lubw_export")


def read_dwd(path: Path, stations: dict[str, str], since: datetime) -> Iterator[Observation]:
    with path.open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            station_id = stations.get(row["station_id"].strip().zfill(5))
            if station_id is None:
                continue
            t = datetime.fromisoformat(row["timestamp"].strip())
            t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
            if t < since:
                continue
            for column, variable in DWD_COLUMNS.items():
                value = to_float(row.get(column))
                if value is None or value <= -999 or (variable == "precipitation" and value < 0):
                    continue
                yield Observation(station_id, variable, t, value, "dwd_hourly_archive")


def read_open_meteo(path: Path, location_id: str, since: datetime) -> Iterator[ForecastValue]:
    with path.open(encoding="utf-8", newline="") as handle:
        handle.readline()  # latitude,longitude,elevation,utc_offset_seconds,...
        meta = next(csv.reader([handle.readline()]))
        offset = timezone(timedelta(seconds=int(meta[3])))
        line = handle.readline()
        while line and not line.startswith("time,"):
            line = handle.readline()
        header = next(csv.reader([line]))
        for row in csv.reader(handle):
            if not row:
                continue
            record = dict(zip(header, row, strict=False))
            t = datetime.fromisoformat(record["time"]).replace(tzinfo=offset).astimezone(timezone.utc)
            if t < since:
                continue
            for column, variable in OPEN_METEO_COLUMNS.items():
                value = to_float(record.get(column))
                if value is None or value != value:  # NaN
                    continue
                yield ForecastValue(location_id, variable, t, t, value, "open_meteo_archive")


def run(conn: psycopg.Connection, folder: Path, since: datetime) -> dict[str, int]:
    lubw_stations = store.stations_by_meta(conn, "lubw", "lubw_nr")
    dwd_stations = store.stations_by_meta(conn, "dwd", "dwd_id")
    files = sorted(p for p in folder.rglob("*.csv") if p.is_file())
    if not files:
        raise FileNotFoundError(f"No CSV files found in {folder}")
    written: dict[str, int] = {}
    with job_run(conn, "bootstrap") as run_entry:
        for path in files:
            kind = detect(path)
            if kind is None:
                logger.info("Skipping %s (unknown format)", path)
                continue
            if kind == "lubw":
                n = store.write_observations(conn, read_lubw(path, lubw_stations, since))
            elif kind == "dwd":
                n = store.write_observations(conn, read_dwd(path, dwd_stations, since))
            else:
                n = store.write_forecasts(conn, read_open_meteo(path, "om:tuebingen", since))
            conn.commit()
            written[str(path.relative_to(folder))] = n
            logger.info("%s: %s, %d rows written", path.name, kind, n)
        checks = run_checks(conn, since)
        run_entry.rows_written = sum(written.values())
        run_entry.details = {"files": written, "quarantine": checks, "since": since.isoformat()}
    return written
