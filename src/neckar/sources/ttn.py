"""Jetty sensor: uplinks from The Things Network (TTN).

The sensor (ELV-LW-INT1 with a DUS1 ultrasonic sensor) sends over LoRaWAN to
TTN. TTN decodes the bytes and publishes every uplink as JSON on its MQTT
server. ``neckar sensor`` subscribes there (see ``neckar.jobs.sensor``); this
module only turns one message into an :class:`Uplink`.

Fields of ``uplink_message.decoded_payload`` that matter

* ``DUS1_Distance``: distance from the sensor down to the water surface in mm
  (integer). Higher water means a smaller number. On a sensor fault it is the
  string ``"Error"``, ``"Unknown"`` or ``"Overflow"``.
* ``Frame_Type``: only ``Status-Info`` frames carry a measurement. Other frames
  (``Device-Info``, ``Config-Info``, for example after a restart) have none.
* ``Supply_Voltage``: battery voltage as a string, for example ``"3.00"``.

Test messages sent from the TTN console carry ``"simulated": true``.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone

SOURCE = "ttn"
DEFAULT_APP_ID = "trv-pegelmessstelle"
DEFAULT_HOST = "eu1.cloud.thethings.network"
PORT = 8883  # MQTT over TLS


@dataclass(frozen=True)
class Settings:
    api_key: str | None
    app_id: str
    host: str

    @property
    def username(self) -> str:
        return f"{self.app_id}@ttn"  # the "@ttn" suffix is required

    @property
    def topic(self) -> str:
        return f"v3/{self.username}/devices/+/up"  # uplinks of all devices of the application


def settings() -> Settings:
    return Settings(
        api_key=os.getenv("NECKAR_TTN_API_KEY") or None,
        app_id=os.getenv("NECKAR_TTN_APP_ID") or DEFAULT_APP_ID,
        host=os.getenv("NECKAR_TTN_HOST") or DEFAULT_HOST,
    )


@dataclass(frozen=True)
class Uplink:
    device_id: str
    received_at: datetime
    frame_type: str | None
    f_port: int | None
    distance_mm: int | None
    supply_voltage: float | None
    error: str | None
    simulated: bool
    rssi: float | None
    snr: float | None
    message: dict

    @property
    def usable(self) -> bool:
        """True if this uplink carries a real measurement."""
        return self.distance_mm is not None and not self.simulated


_FRACTION = re.compile(r"(\.\d{6})\d+")


def parse_time(value: str) -> datetime:
    """TTN writes nanoseconds (``...44.868680817Z``). Python keeps microseconds."""
    parsed = datetime.fromisoformat(_FRACTION.sub(r"\1", value).replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc)


def extract_distance(decoded: dict | None) -> tuple[int | None, str | None]:
    """Return ``(distance_mm, error)``. Exactly one of the two is None."""
    if not decoded:
        return None, "no decoded_payload"
    if "parser_error" in decoded:  # e.g. "Wrong Port Number" for FPort != 10
        return None, f"payload formatter: {decoded['parser_error']}"
    value = decoded.get("DUS1_Distance")
    if isinstance(value, bool):
        return None, f"sensor reported {value}"
    if isinstance(value, int):
        return value, None
    if isinstance(value, float) and value.is_integer():
        return int(value), None
    if value is None:
        return None, f"no measurement in {decoded.get('Frame_Type', 'unknown')} frame"
    return None, f"sensor reported {value}"  # "Error", "Unknown" or "Overflow"


def _voltage(decoded: dict | None) -> float | None:
    try:
        return float((decoded or {}).get("Supply_Voltage"))
    except (TypeError, ValueError):
        return None


def _best_signal(metadata: list | None) -> tuple[float | None, float | None]:
    gateways = [m for m in metadata or [] if isinstance(m, dict) and m.get("rssi") is not None]
    if not gateways:
        return None, None
    best = max(gateways, key=lambda m: m["rssi"])
    return float(best["rssi"]), (float(best["snr"]) if best.get("snr") is not None else None)


def parse_uplink(payload: bytes | str | dict) -> Uplink:
    """Turn one MQTT message into an Uplink. Raises ValueError if it is not an uplink."""
    message = payload if isinstance(payload, dict) else json.loads(payload)
    try:
        device_id = message["end_device_ids"]["device_id"]
        received_at = parse_time(message["received_at"])
        uplink = message["uplink_message"]
    except (KeyError, TypeError) as exc:
        raise ValueError(f"not a TTN uplink message: missing {exc}") from exc

    decoded = uplink.get("decoded_payload")
    distance, error = extract_distance(decoded)
    rssi, snr = _best_signal(uplink.get("rx_metadata"))
    return Uplink(
        device_id=device_id,
        received_at=received_at,
        frame_type=(decoded or {}).get("Frame_Type"),
        f_port=uplink.get("f_port"),
        distance_mm=distance,
        supply_voltage=_voltage(decoded),
        error=error,
        simulated=bool(message.get("simulated") or uplink.get("simulated")),
        rssi=rssi,
        snr=snr,
        message=message,
    )
