"""Tests of the jetty sensor (TTN uplinks)."""

from __future__ import annotations

import copy
import json
import os
from datetime import datetime, timezone

import psycopg
import pytest

from neckar.jobs.sensor import device_stations, store_uplink
from neckar.sources import ttn
from tests.test_pipeline import database  # noqa: F401  (fixture)

STATUS = {
    "end_device_ids": {"device_id": "trv-sensor1", "application_ids": {"application_id": "trv-pegelmessstelle"}},
    "received_at": "2026-12-03T10:08:44.868680817Z",
    "uplink_message": {
        "f_port": 10,
        "decoded_payload": {"Frame_Type": "Status-Info", "DUS1_Distance": 1234, "DUS1_Level": 50, "Supply_Voltage": "3.00"},
        "rx_metadata": [{"rssi": -110, "snr": -2.5}, {"rssi": -97, "snr": 7.25}],
    },
}


def _variant(**decoded) -> dict:
    message = copy.deepcopy(STATUS)
    message["uplink_message"]["decoded_payload"] = decoded
    return message


def test_status_frame_is_a_measurement():
    up = ttn.parse_uplink(json.dumps(STATUS).encode())
    assert up.device_id == "trv-sensor1"
    assert up.received_at == datetime(2026, 12, 3, 10, 8, 44, 868680, tzinfo=timezone.utc)
    assert (up.distance_mm, up.error, up.supply_voltage, up.frame_type) == (1234, None, 3.0, "Status-Info")
    assert (up.rssi, up.snr) == (-97.0, 7.25)  # best gateway
    assert up.usable


@pytest.mark.parametrize(
    ("decoded", "error"),
    [
        ({"Frame_Type": "Status-Info", "DUS1_Distance": "Overflow"}, "sensor reported Overflow"),
        ({"Frame_Type": "Status-Info", "DUS1_Distance": "Error"}, "sensor reported Error"),
        ({"Frame_Type": "Device-Info", "Firmware": "1.2"}, "no measurement in Device-Info frame"),
        ({"parser_error": "Wrong Port Number"}, "payload formatter: Wrong Port Number"),
        ({}, "no decoded_payload"),
    ],
)
def test_uplinks_without_measurement_keep_the_reason(decoded, error):
    up = ttn.parse_uplink(_variant(**decoded))
    assert up.distance_mm is None and up.error == error and not up.usable


def test_simulated_message_is_not_usable():
    message = copy.deepcopy(STATUS)
    message["simulated"] = True
    up = ttn.parse_uplink(message)
    assert up.simulated and up.distance_mm == 1234 and not up.usable


def test_other_messages_are_rejected():
    with pytest.raises(ValueError):
        ttn.parse_uplink({"end_device_ids": {"device_id": "x"}})


def test_settings_from_environment(monkeypatch):
    monkeypatch.delenv("NECKAR_TTN_API_KEY", raising=False)
    monkeypatch.delenv("NECKAR_TTN_APP_ID", raising=False)
    s = ttn.settings()
    assert s.api_key is None
    assert s.username == "trv-pegelmessstelle@ttn"
    assert s.topic == "v3/trv-pegelmessstelle@ttn/devices/+/up"


needs_db = pytest.mark.skipif(not os.getenv("NECKAR_TEST_DB_HOST"), reason="NECKAR_TEST_DB_HOST not set")


@needs_db
def test_uplinks_are_stored_and_converted(database):  # noqa: F811
    overflow = copy.deepcopy(STATUS)
    overflow["received_at"] = "2026-12-03T10:23:44Z"
    overflow["uplink_message"]["decoded_payload"]["DUS1_Distance"] = "Overflow"
    test = copy.deepcopy(STATUS)
    test["received_at"] = "2026-12-03T10:38:44Z"
    test["simulated"] = True

    with psycopg.connect(database["pipeline"].conninfo(), autocommit=True) as conn:
        stations = device_stations(conn)
        assert stations == {"trv-sensor1": "steg"}
        assert store_uplink(conn, ttn.parse_uplink(STATUS), stations)
        assert not store_uplink(conn, ttn.parse_uplink(STATUS), stations)  # same message twice
        store_uplink(conn, ttn.parse_uplink(overflow), stations)
        store_uplink(conn, ttn.parse_uplink(test), stations)

        uplinks = conn.execute("SELECT distance_mm, error, simulated FROM raw.sensor_uplink ORDER BY received_at").fetchall()
        assert uplinks == [(1234, None, False), (None, "sensor reported Overflow", False), (1234, None, True)]
        observed = conn.execute(
            "SELECT variable, value FROM raw.observation WHERE station_id = 'steg' ORDER BY variable, time"
        ).fetchall()
        # The battery voltage is still valid when the distance is not.
        assert observed == [("sensor_distance", 1234.0), ("supply_voltage", 3.0), ("supply_voltage", 3.0)]

        # No level until the mounting height is known, then for all values.
        assert conn.execute("SELECT water_level_cm FROM core.sensor_level").fetchall() == [(None,)]
        conn.execute("UPDATE core.station SET meta = jsonb_set(meta, '{sensor_height_mm}', '1850') WHERE station_id = 'steg'")
        assert conn.execute("SELECT water_level_cm FROM core.sensor_level").fetchall() == [(61.6,)]

    with psycopg.connect(database["reader"].conninfo()) as conn:
        assert conn.execute("SELECT count(*) FROM raw.sensor_uplink").fetchone() == (3,)
        assert conn.execute("SELECT count(*) FROM core.sensor_level").fetchone() == (1,)


@needs_db
def test_listener_subscribes_and_stores_messages(database, monkeypatch):  # noqa: F811
    """Drive run() with a stand-in MQTT client that calls the real callbacks."""
    import paho.mqtt.client as mqtt
    from paho.mqtt.packettypes import PacketTypes
    from paho.mqtt.reasoncodes import ReasonCode

    from neckar.jobs import sensor

    seen = {}

    class FakeClient:
        def __init__(self, *args, **kwargs):
            seen["protocol"] = kwargs.get("protocol")

        def username_pw_set(self, user, password):
            seen["login"] = (user, password)

        def tls_set(self):
            seen["tls"] = True

        def reconnect_delay_set(self, **kwargs):
            pass

        def connect_async(self, host, port, keepalive):
            seen["server"] = (host, port)

        def subscribe(self, topic):
            seen["topic"] = topic

        def loop_forever(self, retry_first_connection):
            self.on_connect(self, None, None, ReasonCode(PacketTypes.CONNACK, identifier=0), None)
            message = mqtt.MQTTMessage(topic=b"v3/trv-pegelmessstelle@ttn/devices/trv-sensor1/up")
            message.payload = json.dumps(STATUS).encode()
            self.on_message(self, None, message)
            bad = mqtt.MQTTMessage(topic=b"v3/x/devices/y/up")
            bad.payload = b'{"hello": 1}'
            self.on_message(self, None, bad)  # ignored, does not stop the listener

    monkeypatch.setattr(mqtt, "Client", FakeClient)
    settings = ttn.Settings(api_key="NNSXS.test", app_id="trv-pegelmessstelle", host="eu1.cloud.thethings.network")
    with psycopg.connect(database["pipeline"].conninfo()) as conn:
        sensor.run(conn, settings)
        stored = conn.execute("SELECT device_id, distance_mm, station_id FROM raw.sensor_uplink").fetchall()

    assert seen["login"] == ("trv-pegelmessstelle@ttn", "NNSXS.test")
    assert seen["server"] == ("eu1.cloud.thethings.network", 8883) and seen["tls"]
    assert seen["topic"] == "v3/trv-pegelmessstelle@ttn/devices/+/up"
    assert stored == [("trv-sensor1", 1234, "steg")]
