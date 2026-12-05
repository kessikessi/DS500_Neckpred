"""Gauges of the LUBW flood forecasting centre (HVZ Baden-Wuerttemberg).

Live values: the HVZ website loads ``js/hvz-data-peg-db.js``, a JavaScript file
with the newest water level (W) and discharge (Q) of every gauge, refreshed
about every 15 minutes. One gauge per line::

    ['00086','Kirchentellinsfurt','Neckar',4,'115','cm','-1','05.12.2026 11:20:00','','7.61','m³/s','-0.37','05.12.2026 11:20:00',0,...]

Fields used (0-based): 0 HVZ id, 4 W value, 5 W unit, 7 W time, 9 Q value,
10 Q unit, 12 Q time. Times are MEZ (UTC+1, no daylight saving). "--" means no
current value, for example during maintenance. These are unchecked raw values.

The file only holds the newest value, so history builds up by polling every
15 minutes. Past values come from the LUBW CSV exports (``bootstrap``).

Which gauges are fetched is defined in ``core.station``: every station with
``source = 'lubw'`` and an ``hvz_id`` in ``meta``.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

from neckar.sources.base import MEZ, Observation, SourceResult, http_get, to_float

HVZ_URL = "https://hvz.lubw.baden-wuerttemberg.de/js/hvz-data-peg-db.js"
SOURCE = "lubw_hvz"

_TOKEN = re.compile(r"'((?:[^'\\]|\\.)*)'|(-?\d+(?:\.\d+)?)")
_RECORD = re.compile(r"^\s*\[\s*'(\d{5})'")


def parse_hvz(text: str) -> dict[str, dict]:
    """Return ``{hvz_id: {"W": (time_utc, value, unit), "Q": ...}}`` for all gauges in the file."""
    gauges: dict[str, dict] = {}
    for line in text.splitlines():
        if not _RECORD.match(line):
            continue
        fields = [quoted if quoted or number == "" else number for quoted, number in _TOKEN.findall(line)]
        if len(fields) < 13:
            continue
        entry = {}
        for key, (iv, iu, it) in {"W": (4, 5, 7), "Q": (9, 10, 12)}.items():
            value, stamp = to_float(fields[iv]), fields[it].strip()
            if value is None or not stamp:
                continue
            try:
                local = datetime.strptime(stamp, "%d.%m.%Y %H:%M:%S").replace(tzinfo=MEZ)
            except ValueError:
                continue
            entry[key] = (local.astimezone(timezone.utc), value, fields[iu])
        gauges[fields[0]] = entry
    return gauges


def observations_from_hvz(gauges: dict[str, dict], stations: dict[str, str]) -> SourceResult:
    """Pick the configured gauges. ``stations`` maps hvz_id to our station_id."""
    result = SourceResult()
    for hvz_id, station_id in stations.items():
        entry = gauges.get(hvz_id)
        if entry is None:
            result.notes.append(f"{station_id}: not in the HVZ file")
            continue
        for key, variable, unit in [("W", "water_level", "cm"), ("Q", "discharge", "m³/s")]:
            if key not in entry:
                result.notes.append(f"{station_id}: no current {variable}")
                continue
            time_utc, value, got_unit = entry[key]
            # Compare loosely: the "³" may arrive in another encoding.
            if not (got_unit == unit or (variable == "discharge" and got_unit.startswith("m") and got_unit.endswith("/s"))):
                result.notes.append(f"{station_id}: unexpected unit {got_unit!r} for {variable}, skipped")
                continue
            if variable == "discharge" and value < 0:
                continue
            result.observations.append(Observation(station_id, variable, time_utc, value, SOURCE))
    return result


def fetch(stations: dict[str, str]) -> SourceResult:
    response = http_get(HVZ_URL)
    if not response.encoding or response.encoding.lower() == "iso-8859-1":
        response.encoding = response.apparent_encoding
    return observations_from_hvz(parse_hvz(response.text), stations)
