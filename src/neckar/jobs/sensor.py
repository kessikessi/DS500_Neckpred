"""Long-running listener for the jetty sensor (``neckar sensor``).

Subscribes to the MQTT server of The Things Network and stores every uplink.
TTN does not keep messages for a disconnected client (QoS 0), so this runs
permanently as its own service. MQTT reconnects by itself. When the database
fails the process exits and Docker starts it again (``restart: unless-stopped``).

Without ``NECKAR_TTN_API_KEY`` the service only waits, so a setup without the
sensor still starts cleanly.
"""

from __future__ import annotations

import logging
import threading
import uuid

import psycopg

from neckar import store
from neckar.sources.base import Observation
from neckar.sources.ttn import PORT, SOURCE, Settings, Uplink, parse_uplink

logger = logging.getLogger(__name__)


def device_stations(conn: psycopg.Connection) -> dict[str, str]:
    """Map TTN device ids to station ids (``meta.ttn_device_id`` in core.station)."""
    with conn.cursor() as cur:
        cur.execute(
            "SELECT meta ->> 'ttn_device_id', station_id FROM core.station WHERE meta ? 'ttn_device_id'"
        )
        return dict(cur.fetchall())


def store_uplink(conn: psycopg.Connection, uplink: Uplink, stations: dict[str, str]) -> bool:
    """Store one uplink. Returns True if it was new.

    Every uplink goes into raw.sensor_uplink. A real measurement of a known
    device also goes into raw.observation, where the regular validation of the
    ingest job checks it.
    """
    from psycopg.types.json import Jsonb

    station = stations.get(uplink.device_id)
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO raw.sensor_uplink (device_id, received_at, station_id, frame_type, f_port, distance_mm,
                                           supply_voltage, error, simulated, rssi, snr, message)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (uplink.device_id, uplink.received_at, station, uplink.frame_type, uplink.f_port, uplink.distance_mm,
             uplink.supply_voltage, uplink.error, uplink.simulated, uplink.rssi, uplink.snr, Jsonb(uplink.message)),
        )
        new = cur.rowcount == 1
        if new and station and not uplink.simulated:
            values = []
            if uplink.distance_mm is not None:
                values.append(Observation(station, "sensor_distance", uplink.received_at, uplink.distance_mm, SOURCE))
            if uplink.supply_voltage is not None:
                values.append(Observation(station, "supply_voltage", uplink.received_at, uplink.supply_voltage, SOURCE))
            store.write_observations(conn, values)
    return new


def _describe(uplink: Uplink, station: str | None) -> str:
    what = f"distance {uplink.distance_mm} mm" if uplink.distance_mm is not None else uplink.error
    extra = " (simulated)" if uplink.simulated else ""
    if station is None:
        extra += " (device not assigned to a station)"
    return f"{uplink.device_id} {uplink.received_at:%Y-%m-%d %H:%M:%S}Z {what}{extra}"


def idle() -> None:
    """Without an API key: wait forever, so Docker does not restart in a loop."""
    logger.info("NECKAR_TTN_API_KEY is not set, the sensor listener is idle")
    threading.Event().wait()


def run(conn: psycopg.Connection, settings: Settings) -> None:
    """Connect to TTN and store uplinks until the process is stopped."""
    import paho.mqtt.client as mqtt

    conn.autocommit = True
    stations = device_stations(conn)
    logger.info("Known sensor devices: %s", stations or "none")

    def on_connect(client, _userdata, _flags, reason_code, _properties):
        if reason_code.is_failure:
            # 5 / "Not authorized": wrong username, API key or host, or the key expired.
            logger.error("TTN refused the connection: %s", reason_code)
            return
        logger.info("Connected to %s, subscribing to %s", settings.host, settings.topic)
        client.subscribe(settings.topic)  # here, so it subscribes again after a reconnect

    def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
        logger.warning("Disconnected from TTN (%s), reconnecting", reason_code)

    def on_message(_client, _userdata, message):
        try:
            uplink = parse_uplink(message.payload)
        except ValueError as exc:
            logger.warning("Ignored message on %s: %s", message.topic, exc)
            return
        if store_uplink(conn, uplink, stations):
            logger.info("Stored %s", _describe(uplink, stations.get(uplink.device_id)))

    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=f"neckar-{uuid.uuid4().hex[:8]}",
        protocol=mqtt.MQTTv311,
    )
    client.username_pw_set(settings.username, settings.api_key)
    client.tls_set()  # verified against the system CA certificates
    client.reconnect_delay_set(min_delay=1, max_delay=120)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    client.connect_async(settings.host, PORT, keepalive=60)
    # Exceptions in callbacks (e.g. database gone) end the loop and the process.
    client.loop_forever(retry_first_connection=True)
