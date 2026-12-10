-- Live sensor at the jetty (Steg Lustnau).
--
-- An ELV-LW-INT1 with a DUS1 ultrasonic sensor measures the distance down to
-- the water surface and sends it over LoRaWAN to The Things Network (TTN).
-- `neckar sensor` (service "sensor") subscribes to TTN via MQTT.
--
-- * raw.sensor_uplink keeps every message, also the ones without a usable
--   measurement (sensor fault "Overflow", Device-Info frames, test messages).
--   That makes sensor problems visible and lets us reprocess everything later.
-- * Usable distances go into raw.observation as variable sensor_distance, so
--   they pass the same plausibility checks and quarantine as all gauges.
-- * core.sensor_level turns the distance into a water level. The mounting
--   height is stored in core.station.meta (sensor_height_mm), so a corrected
--   calibration applies to all past values without touching the raw data.

INSERT INTO core.variable (variable, unit, description, min_value, max_value, max_step) VALUES
    ('sensor_distance', 'mm', 'Distance from an ultrasonic sensor down to the water surface', 0, 10000, 300),
    ('supply_voltage',  'V',  'Battery or supply voltage of a sensor',                        0, 10,    NULL);

INSERT INTO core.station (station_id, source, name, kind, lat, lon, meta) VALUES
    ('steg', 'ttn', 'Steg Lustnau (Ultraschallsensor)', 'sensor', 48.522883, 9.083089,
     '{"ttn_application": "trv-pegelmessstelle", "ttn_device_id": "trv-sensor1",
       "sensor_model": "ELV-LW-INT1 with DUS1",
       "sensor_height_mm": null,
       "note": "sensor_height_mm = height of the sensor above the reference point of the rowing limits, in mm"}');

CREATE TABLE raw.sensor_uplink (
    device_id       text        NOT NULL,       -- TTN end device id, e.g. trv-sensor1
    received_at     timestamptz NOT NULL,       -- time TTN received the uplink
    station_id      text REFERENCES core.station,  -- NULL for devices not assigned to a station
    frame_type      text,                       -- Status-Info carries the measurement
    f_port          integer,
    distance_mm     integer,                    -- NULL if the uplink has no usable measurement
    supply_voltage  double precision,
    error           text,                       -- why distance_mm is NULL
    simulated       boolean     NOT NULL DEFAULT false,  -- test message from the TTN console
    rssi            double precision,           -- best gateway
    snr             double precision,
    message         jsonb       NOT NULL,       -- the complete message as received
    fetched_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, received_at)
);
CREATE INDEX sensor_uplink_received_idx ON raw.sensor_uplink (received_at DESC);

-- Water level from the distance. NULL until the mounting height is known.
CREATE VIEW core.sensor_level AS
SELECT o.station_id,
       o.time,
       o.value AS distance_mm,
       ((s.meta ->> 'sensor_height_mm')::double precision - o.value) / 10 AS water_level_cm
  FROM core.observation o
  JOIN core.station s USING (station_id)
 WHERE o.variable = 'sensor_distance';

-- Default privileges already give neckar_read SELECT on new tables in raw and
-- core, and the dashboard SELECT on new views in core.
