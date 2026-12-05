"""Weather observations of the German Weather Service (DWD Open Data).

The model uses hourly precipitation and air temperature of five DWD stations.
The hourly products on opendata.dwd.de are only updated once a day, so live
values come from the 10-minute "now" files, which cover the current day and
are refreshed several times per hour::

    .../10_minutes/precipitation/now/10minutenwerte_nieder_04931_now.zip
    .../10_minutes/air_temperature/now/10minutenwerte_TU_04931_now.zip

Each ZIP holds one semicolon-separated text file. ``MESS_DATUM`` is
``YYYYMMDDHHMM`` in UTC and marks the end of the 10-minute interval. -999
means missing.

Aggregation to hours, matching the hourly DWD product the model was trained on

* precipitation: sum of the six intervals ending in (H-1h, H], only if all six exist
* temperature: the value at H:00

Which stations are fetched is defined in ``core.station`` (``source = 'dwd'``,
``meta.dwd_id``).

``fetch_recent_hourly`` reads the hourly "recent" product (about the last 500
days, updated daily, with first quality checks). It runs once a day to fill
gaps and to replace the 10-minute aggregates with the official hourly values::

    .../hourly/precipitation/recent/stundenwerte_RR_04931_akt.zip    (column R1)
    .../hourly/air_temperature/recent/stundenwerte_TU_04931_akt.zip  (column TT_TU)

There ``MESS_DATUM`` is ``YYYYMMDDHH`` in UTC, the hour the value belongs to.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from neckar.sources.base import Observation, SourceResult, http_get, to_float

BASE_URL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/10_minutes"
PRECIPITATION_URL = BASE_URL + "/precipitation/now/10minutenwerte_nieder_{dwd_id}_now.zip"
TEMPERATURE_URL = BASE_URL + "/air_temperature/now/10minutenwerte_TU_{dwd_id}_now.zip"
HOURLY_URL = "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/hourly"
RECENT_PRECIPITATION_URL = HOURLY_URL + "/precipitation/recent/stundenwerte_RR_{dwd_id}_akt.zip"
RECENT_TEMPERATURE_URL = HOURLY_URL + "/air_temperature/recent/stundenwerte_TU_{dwd_id}_akt.zip"
SOURCE = "dwd_10min_now"
SOURCE_RECENT = "dwd_hourly_recent"


def read_zip_table(content: bytes) -> list[dict[str, str]]:
    """Rows of the single data file inside a DWD ZIP, with stripped column names."""
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = [n for n in archive.namelist() if n.lower().endswith(".txt") and n.lower().startswith("produkt")]
        if len(names) != 1:
            raise ValueError(f"Expected one produkt_*.txt in the DWD ZIP, found {archive.namelist()}")
        text = archive.read(names[0]).decode("latin-1")
    reader = csv.DictReader(io.StringIO(text), delimiter=";")
    return [{(k or "").strip(): (v or "").strip() for k, v in row.items()} for row in reader]


def _time(row: dict[str, str]) -> datetime:
    stamp = row["MESS_DATUM"]
    fmt = "%Y%m%d%H%M" if len(stamp) == 12 else "%Y%m%d%H"
    return datetime.strptime(stamp, fmt).replace(tzinfo=timezone.utc)


def _value(row: dict[str, str], column: str) -> float | None:
    value = to_float(row.get(column))
    return None if value is None or value <= -999 else value


def hourly_precipitation(rows: list[dict[str, str]]) -> dict[datetime, float]:
    sums: dict[datetime, float] = defaultdict(float)
    counts: dict[datetime, int] = defaultdict(int)
    for row in rows:
        value = _value(row, "RWS_10")
        if value is None or value < 0:
            continue
        end = _time(row)
        # An interval ending exactly at H:00 belongs to hour H, one ending at H:10 to H+1.
        hour = end.replace(minute=0) if end.minute == 0 else end.replace(minute=0) + timedelta(hours=1)
        sums[hour] += value
        counts[hour] += 1
    return {hour: round(total, 2) for hour, total in sums.items() if counts[hour] == 6}


def hourly_temperature(rows: list[dict[str, str]]) -> dict[datetime, float]:
    result = {}
    for row in rows:
        t = _time(row)
        value = _value(row, "TT_10")
        if t.minute == 0 and value is not None:
            result[t] = value
    return result


def observations_for_station(station_id: str, precipitation_zip: bytes | None, temperature_zip: bytes | None) -> list[Observation]:
    out = []
    if precipitation_zip is not None:
        for t, v in hourly_precipitation(read_zip_table(precipitation_zip)).items():
            out.append(Observation(station_id, "precipitation", t, v, SOURCE))
    if temperature_zip is not None:
        for t, v in hourly_temperature(read_zip_table(temperature_zip)).items():
            out.append(Observation(station_id, "temperature_air", t, v, SOURCE))
    return out


def fetch(stations: dict[str, str]) -> SourceResult:
    """``stations`` maps the 5-digit DWD id to our station_id."""
    result = SourceResult()
    for dwd_id, station_id in stations.items():
        for kind, template in [("precipitation", PRECIPITATION_URL), ("temperature", TEMPERATURE_URL)]:
            try:
                content = http_get(template.format(dwd_id=dwd_id)).content
            except RuntimeError as exc:
                result.notes.append(f"{station_id}: {kind} not available ({exc.__cause__ or exc})")
                continue
            args = (content, None) if kind == "precipitation" else (None, content)
            result.observations.extend(observations_for_station(station_id, *args))
    return result


def recent_hourly_observations(station_id: str, precipitation_zip: bytes | None, temperature_zip: bytes | None,
                               since: datetime | None = None) -> list[Observation]:
    out = []
    for content, column, variable in [(precipitation_zip, "R1", "precipitation"), (temperature_zip, "TT_TU", "temperature_air")]:
        if content is None:
            continue
        for row in read_zip_table(content):
            value, t = _value(row, column), _time(row)
            if value is None or (variable == "precipitation" and value < 0) or (since and t < since):
                continue
            out.append(Observation(station_id, variable, t, value, SOURCE_RECENT))
    return out


def fetch_recent_hourly(stations: dict[str, str], since: datetime | None = None) -> SourceResult:
    result = SourceResult()
    for dwd_id, station_id in stations.items():
        for kind, template in [("precipitation", RECENT_PRECIPITATION_URL), ("temperature", RECENT_TEMPERATURE_URL)]:
            try:
                content = http_get(template.format(dwd_id=dwd_id), timeout=120).content
            except RuntimeError as exc:
                result.notes.append(f"{station_id}: hourly {kind} not available ({exc.__cause__ or exc})")
                continue
            args = (content, None) if kind == "precipitation" else (None, content)
            result.observations.extend(recent_hourly_observations(station_id, *args, since=since))
    return result
