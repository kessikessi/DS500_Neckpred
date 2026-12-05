"""Tests of the source adapters, ingest job, validation and bootstrap.

Parser tests use excerpts of real provider responses and need no network.
Database tests use the ``database`` fixture from test_pipeline.py and are
skipped unless NECKAR_TEST_DB_HOST is set.
"""

from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone

import psycopg
import pytest

from neckar.jobs import bootstrap, ingest
from neckar.sources import dwd_alerts
from neckar.sources import dwd, lubw, open_meteo
from neckar.sources.base import ForecastValue, Observation, SourceResult
from neckar.validation import run_checks
from test_pipeline import database, needs_db  # noqa: F401  (fixture)

UTC = timezone.utc

# Lines of js/hvz-data-peg-db.js from 05.12.2026, shortened after field 14.
HVZ_SAMPLE = """// HVZ-DATA-PEG-DB.JS Stand: 05.12.2026-11:25 MEZ\r
if (typeof HVZ_Site === 'undefined') var HVZ_Site = {};\r
HVZ_Site.DATA.PEG.DB = [\r
['00086','Kirchentellinsfurt','Neckar',4,'115','cm','-1','05.12.2026 11:20:00','','7.61','m³/s','-0.37','05.12.2026 11:20:00',0,7,'KIRCHENTELLINSFURT'],\r
['00117','Horb','Neckar',4,'37','cm','','05.12.2026 11:20:00','','3.73','m³/s','+0.04','05.12.2026 11:20:00',0,8,'HORB'],\r
['00441','Rottweil','Neckar',4,'--','cm','','','','--','m³/s','','',0,6,'Rottweil'],\r
];\r
"""


# --------------------------------------------------------------------------
# LUBW
# --------------------------------------------------------------------------


def test_hvz_parser_reads_values_and_converts_mez_to_utc():
    gauges = lubw.parse_hvz(HVZ_SAMPLE)
    t, value, unit = gauges["00086"]["W"]
    assert (value, unit) == (115.0, "cm")
    assert t == datetime(2026, 12, 5, 10, 20, tzinfo=UTC)
    assert gauges["00086"]["Q"][1] == 7.61
    assert gauges["00441"] == {}  # no current values during maintenance


def test_hvz_observations_only_for_configured_stations():
    result = lubw.observations_from_hvz(
        lubw.parse_hvz(HVZ_SAMPLE),
        {"00086": "lubw:kirchentellinsfurt", "00441": "lubw:rottweil", "99999": "lubw:missing"},
    )
    assert {(o.station_id, o.variable) for o in result.observations} == {
        ("lubw:kirchentellinsfurt", "water_level"),
        ("lubw:kirchentellinsfurt", "discharge"),
    }
    assert any("lubw:missing" in n for n in result.notes)
    assert any("lubw:rottweil" in n for n in result.notes)


# --------------------------------------------------------------------------
# DWD
# --------------------------------------------------------------------------


def _zip(name: str, text: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, text.encode("latin-1"))
        archive.writestr("Metadaten_Geographie_04931.txt", "ignored")
    return buffer.getvalue()


def test_dwd_hourly_precipitation_needs_all_six_intervals():
    rows = ["STATIONS_ID;MESS_DATUM;  QN;RWS_DAU_10;RWS_10;RWS_IND_10;eor"]
    for minute in ["0910", "0920", "0930", "0940", "0950", "1000"]:
        rows.append(f"4931;20261205{minute};    3;   10;   0.10;   1;eor")
    rows.append("4931;202612051010;    3;   10;   0.50;   1;eor")  # incomplete next hour
    rows.append("4931;202612051020;    3; -999; -999;-999;eor")
    content = _zip("produkt_zehn_now_rr_20261205_20261205_04931.txt", "\n".join(rows))
    hourly = dwd.hourly_precipitation(dwd.read_zip_table(content))
    assert hourly == {datetime(2026, 12, 5, 10, tzinfo=UTC): 0.6}


def test_dwd_hourly_temperature_takes_full_hour_value():
    text = "\n".join([
        "STATIONS_ID;MESS_DATUM;  QN;PP_10;TT_10;TM5_10;RF_10;TD_10;eor",
        "4931;202612050950;    3;  -999;   4.1;   3.0;  80.0;   1.0;eor",
        "4931;202612051000;    3;  -999;   4.3;   3.2;  79.0;   1.1;eor",
        "4931;202612051100;    3;  -999;  -999;   3.2;  79.0;   1.1;eor",
    ])
    obs = dwd.observations_for_station("dwd:04931", None, _zip("produkt_zehn_now_tu_x_04931.txt", text))
    assert [(o.variable, o.time.hour, o.value) for o in obs] == [("temperature_air", 10, 4.3)]


# --------------------------------------------------------------------------
# Open-Meteo
# --------------------------------------------------------------------------


def test_open_meteo_forecast_values():
    data = {
        "utc_offset_seconds": 0,
        "hourly": {
            "time": ["2026-12-05T10:00", "2026-12-05T11:00"],
            "temperature_2m": [4.2, None],
            "precipitation": [0.0, 0.3],
            "precipitation_probability": [10, 35],
            "wind_speed_10m": [12.5, 14.0],
            "wind_direction_10m": [225, 230],
        },
    }
    issued = datetime(2026, 12, 5, 10, tzinfo=UTC)
    values = open_meteo.forecasts_from_response(data, "om:tuebingen", issued)
    assert len(values) == 9  # wind_gusts_10m is missing in this answer and simply skipped
    assert ForecastValue("om:tuebingen", "wind_direction", issued, issued, 225.0, "open_meteo") in values
    assert ForecastValue("om:tuebingen", "precipitation", issued, datetime(2026, 12, 5, 11, tzinfo=UTC), 0.3, "open_meteo") in values


def test_open_meteo_rejects_local_time():
    with pytest.raises(ValueError):
        open_meteo.forecasts_from_response({"utc_offset_seconds": 3600, "hourly": {"time": []}}, "om:tuebingen", datetime.now(UTC))


# --------------------------------------------------------------------------
# Bootstrap file readers
# --------------------------------------------------------------------------

LUBW_EXPORT = '''﻿"Messstellennummer";"Station";"Gewässer";"Parameter";"Produkt";"Messzeitpunkt";"Zeitbezug";"Messwert";"Dimension"
"420";"Kirchentellinsfurt";"Neckar";"Wasserstand W";"Stundenmittelwert";"24.11.2026 11:00";"MEZ";"133";"cm"
"420";"Kirchentellinsfurt";"Neckar";"Wasserstand W";"Stundenmittelwert";"24.11.2026 10:00";"MEZ";"-999";"cm"
"420";"Kirchentellinsfurt";"Neckar";"Abfluss Q";"Stundenmittelwert";"24.11.2026 11:00";"MEZ";" 6,55";"m³/s"
"999";"Elsewhere";"Neckar";"Abfluss Q";"Stundenmittelwert";"24.11.2026 11:00";"MEZ";"1,0";"m³/s"
'''

DWD_ARCHIVE = """station_id,timestamp,humidity_relative,pressure_vapor,temperature_air_2m,precipitation_amount
04931,2026-07-13 22:00:00,80.0,10.1,18.5,0.2
04931,2026-07-13 23:00:00,,,,-1.0
"""

OPEN_METEO_EXPORT = """latitude,longitude,elevation,utc_offset_seconds,timezone,timezone_abbreviation
48.529858,9.04349,334.0,3600,Europe/Berlin,GMT+1

time,temperature_2m (°C),precipitation (mm),precipitation_probability (%)
2026-11-23T23:00,0.3,0.00,0
2026-11-24T00:00,NaN,NaN,NaN
"""


def test_bootstrap_detects_and_reads_files(tmp_path):
    (tmp_path / "k.csv").write_text(LUBW_EXPORT, encoding="utf-8")
    (tmp_path / "d.csv").write_text(DWD_ARCHIVE, encoding="utf-8")
    (tmp_path / "o.csv").write_text(OPEN_METEO_EXPORT, encoding="utf-8")
    since = datetime(2000, 1, 1, tzinfo=UTC)
    assert [bootstrap.detect(tmp_path / f) for f in ["k.csv", "d.csv", "o.csv"]] == ["lubw", "dwd", "open_meteo"]

    lubw_rows = list(bootstrap.read_lubw(tmp_path / "k.csv", {"420": "lubw:kirchentellinsfurt"}, since))
    assert [(o.variable, o.time.hour, o.value) for o in lubw_rows] == [("water_level", 10, 133.0), ("discharge", 10, 6.55)]

    dwd_rows = list(bootstrap.read_dwd(tmp_path / "d.csv", {"04931": "dwd:04931"}, since))
    assert {(o.variable, o.value) for o in dwd_rows} == {("temperature_air", 18.5), ("precipitation", 0.2)}

    om_rows = list(bootstrap.read_open_meteo(tmp_path / "o.csv", "om:tuebingen", since))
    assert {(f.variable, f.valid_time.hour) for f in om_rows} == {
        ("temperature_air", 22), ("precipitation", 22), ("precipitation_probability", 22)
    }


# --------------------------------------------------------------------------
# With database
# --------------------------------------------------------------------------


def _obs(station, variable, hour, value, minute=0):
    return Observation(station, variable, datetime(2026, 12, 5, hour, minute, tzinfo=UTC), value, "test")


@needs_db
def test_ingest_writes_once_and_records_failures(database):
    def fake(conn, name):
        if name == "dwd":
            raise RuntimeError("DWD down")
        if name == "lubw":
            return SourceResult(observations=[_obs("lubw:kirchentellinsfurt", "water_level", 10, 115)])
        if name == "dwd_alerts":
            return SourceResult(alerts=dwd_alerts.parse_cap(CAP_FOG, {808416041}), alert_cells=(808416041,))
        issued = datetime(2026, 12, 5, 10, tzinfo=UTC)
        return SourceResult(forecasts=[ForecastValue("om:tuebingen", "precipitation", issued, issued, 0.1, "test")])

    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        assert ingest.run(conn, fetcher=fake) is False
        assert ingest.run(conn, only=["lubw"], fetcher=fake) is True
        runs = conn.execute(
            "SELECT job, status, rows_written FROM ops.job_run WHERE job LIKE 'ingest_%' ORDER BY run_id"
        ).fetchall()
        n_obs = conn.execute("SELECT count(*) FROM raw.observation").fetchone()[0]
    assert runs == [
        ("ingest_lubw", "success", 1),
        ("ingest_dwd", "failed", None),
        ("ingest_open_meteo", "success", 1),
        ("ingest_dwd_alerts", "success", 1),
        ("ingest_lubw", "success", 0),  # same value again writes nothing
    ]
    assert n_obs == 1


@needs_db
def test_validation_rules(database):
    from neckar import store

    k = "lubw:kirchentellinsfurt"
    rows = [_obs(k, "water_level", 6, 120), _obs(k, "water_level", 7, 121), _obs(k, "water_level", 8, 300),
            _obs(k, "water_level", 9, 122), _obs(k, "water_level", 10, 160), _obs(k, "water_level", 11, 290),
            _obs(k, "water_level", 12, 300), _obs(k, "discharge", 6, 5), _obs("lubw:horb", "water_level", 6, 1200)]
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        store.write_observations(conn, rows)
        counts = run_checks(conn, datetime(2026, 12, 5, tzinfo=UTC))
        again = run_checks(conn, datetime(2026, 12, 5, tzinfo=UTC))
        flagged = conn.execute("SELECT station_id, extract(hour FROM time)::int, rule FROM core.quarantine ORDER BY 1, 2").fetchall()
        visible = conn.execute("SELECT count(*) FROM core.observation").fetchone()[0]
    # 300 at 08:00 is a spike (up and straight back). 122 -> 160 -> 290 is a flood rise (+130 in an hour) and stays.
    assert counts == {"range": 1, "spike": 1, "flatline": 0}
    assert again == {"range": 0, "spike": 0, "flatline": 0}
    assert flagged == [("lubw:horb", 6, "range"), (k, 8, "spike")]
    assert visible == 7


@needs_db
def test_bootstrap_loads_folder(database, tmp_path):
    (tmp_path / "k.csv").write_text(LUBW_EXPORT, encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "o.csv").write_text(OPEN_METEO_EXPORT, encoding="utf-8")
    (tmp_path / "notes.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        written = bootstrap.run(conn, tmp_path, datetime(2000, 1, 1, tzinfo=UTC))
        again = bootstrap.run(conn, tmp_path, datetime(2000, 1, 1, tzinfo=UTC))
    assert written == {"k.csv": 2, "sub/o.csv": 3}
    assert again == {"k.csv": 0, "sub/o.csv": 0}


def test_dwd_recent_hourly_product():
    precipitation = "\n".join([
        "STATIONS_ID;MESS_DATUM;QN_8;   R1;RS_IND;WRTR;eor",
        "      4931;2026120408;    3;   0.3;   1;   6;eor",
        "      4931;2026120409;    3;-999;  -999;-999;eor",
    ])
    temperature = "\n".join([
        "STATIONS_ID;MESS_DATUM;QN_9;TT_TU;RF_TU;eor",
        "      4931;2026120408;    3;   2.5;  91.0;eor",
    ])
    obs = dwd.recent_hourly_observations(
        "dwd:04931",
        _zip("produkt_rr_stunde_20250601_20261204_04931.txt", precipitation),
        _zip("produkt_tu_stunde_20250601_20261204_04931.txt", temperature),
    )
    assert sorted((o.variable, o.time.hour, o.value) for o in obs) == [("precipitation", 8, 0.3), ("temperature_air", 8, 2.5)]
    assert {o.source for o in obs} == {"dwd_hourly_recent"}


CAP_FOG = """<?xml version="1.0" encoding="UTF-8"?>
<alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">
  <identifier>2.49.0.0.276.0.DWD.PVW.1796500000000.abc.MUL</identifier>
  <sender>opendata@dwd.de</sender>
  <sent>2026-12-05T19:00:00+01:00</sent>
  <status>Actual</status>
  <msgType>Alert</msgType>
  <scope>Public</scope>
  <info>
    <language>de-DE</language>
    <category>Met</category>
    <event>NEBEL</event>
    <responseType>Prepare</responseType>
    <urgency>Immediate</urgency>
    <severity>Moderate</severity>
    <certainty>Likely</certainty>
    <eventCode><valueName>II</valueName><value>59</value></eventCode>
    <effective>2026-12-05T19:00:00+01:00</effective>
    <onset>2026-12-05T20:00:00+01:00</onset>
    <expires>2026-12-06T10:00:00+01:00</expires>
    <headline>Amtliche WARNUNG vor NEBEL</headline>
    <description>Es tritt Nebel mit Sichtweiten unter 150 m auf.</description>
    <instruction></instruction>
    <area>
      <areaDesc>Stadt Tübingen</areaDesc>
      <geocode><valueName>WARNCELLID</valueName><value>808416041</value></geocode>
    </area>
    <area>
      <areaDesc>Stadt Stuttgart</areaDesc>
      <geocode><valueName>WARNCELLID</valueName><value>808111000</value></geocode>
    </area>
  </info>
  <info>
    <language>en-GB</language>
    <event>fog</event>
    <eventCode><valueName>II</valueName><value>59</value></eventCode>
    <headline>Official WARNING of FOG</headline>
    <description>There is a risk of fog (visibility &lt; 150m).</description>
    <area>
      <areaDesc>Stadt Tübingen</areaDesc>
      <geocode><valueName>WARNCELLID</valueName><value>808416041</value></geocode>
    </area>
  </info>
</alert>
""".encode()


def test_dwd_alert_parsing_keeps_both_languages_and_only_our_cells():
    alerts = dwd_alerts.parse_cap(CAP_FOG, {808416041, 808416022})
    assert len(alerts) == 1
    a = alerts[0]
    assert a.warn_cell_id == 808416041 and a.alert_id == "2.49.0.0.276.0.DWD.PVW.1796500000000.abc"
    assert (a.status, a.severity, a.event_code, a.response_type) == ("actual", "moderate", 59, "prepare")
    assert a.onset == datetime(2026, 12, 5, 19, tzinfo=UTC)
    assert a.texts["headline_de"] == "Amtliche WARNUNG vor NEBEL"
    assert a.texts["headline_en"] == "Official WARNING of FOG"
    assert a.texts["instruction_de"] is None
    assert dwd_alerts.parse_cap(CAP_FOG, {808416022}) == []


def test_dwd_alert_archive_skips_test_messages():
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("a.xml", CAP_FOG)
        zf.writestr("b.xml", CAP_FOG.replace(b"<status>Actual</status>", b"<status>Test</status>").replace(b".abc.", b".def."))
    alerts = dwd_alerts.parse_archive(buf.getvalue(), {808416041})
    assert [a.alert_id.rsplit(".", 1)[-1] for a in alerts] == ["abc"]


def test_warncells_from_environment(monkeypatch):
    monkeypatch.delenv("NECKAR_DWD_WARNCELLS", raising=False)
    assert dwd_alerts.warncells() == (808416041, 808416022)
    monkeypatch.setenv("NECKAR_DWD_WARNCELLS", "108416000, 808416041")
    assert dwd_alerts.warncells() == (108416000, 808416041)
