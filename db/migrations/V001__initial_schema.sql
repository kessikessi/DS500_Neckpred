-- Initial schema of the Neckar forecast database.
--
-- Runs as the pipeline user (neckar_pipeline), which therefore owns every
-- schema and table. The roles neckar_dashboard and neckar_read are created
-- beforehand by `neckar migrate` (see src/neckar/migrate.py).
--
-- Conventions
--   * All timestamps are timestamptz and stored in UTC.
--   * Water levels in cm, discharge in m3/s, precipitation in mm.
--   * Raw data is never deleted or overwritten by validation. Suspicious values
--     are listed in core.quarantine and hidden by the view core.observation.
--   * Never edit this file once it is applied. Add V002__... instead.

CREATE SCHEMA raw;   -- data exactly as received from the sources
CREATE SCHEMA core;  -- reference data, validation, cleaned views
CREATE SCHEMA ml;    -- model versions and forecasts
CREATE SCHEMA ops;   -- job runs and user feedback

-- ---------------------------------------------------------------------------
-- Reference data
-- ---------------------------------------------------------------------------

CREATE TABLE core.station (
    station_id   text PRIMARY KEY,           -- e.g. 'lubw:kirchentellinsfurt', 'dwd:04931', 'steg'
    source       text NOT NULL,              -- e.g. 'lubw', 'dwd', 'open_meteo', 'steg_sensor'
    name         text NOT NULL,
    kind         text NOT NULL CHECK (kind IN ('gauge', 'weather', 'grid', 'sensor')),
    lat          double precision,
    lon          double precision,
    elevation_m  double precision,
    meta         jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE core.variable (
    variable     text PRIMARY KEY,
    unit         text NOT NULL,
    description  text NOT NULL,
    -- Plausibility limits used by the validation step. NULL means no check.
    min_value    double precision,
    max_value    double precision,
    max_step     double precision            -- largest plausible change between two consecutive values
);

INSERT INTO core.variable (variable, unit, description, min_value, max_value, max_step) VALUES
    ('water_level',       'cm',   'Water level relative to the gauge zero',      0,   1000, 50),
    ('discharge',         'm3/s', 'Discharge',                                    0,   2000, NULL),
    ('precipitation',     'mm',   'Precipitation sum of the preceding interval',  0,   100,  NULL),
    ('temperature_air',   'degC', 'Air temperature 2 m above ground',           -40,   45,   10),
    ('humidity_relative', '%',    'Relative humidity',                            0,   100,  NULL),
    ('pressure_vapor',    'hPa',  'Vapour pressure',                              0,   60,   NULL);

-- ---------------------------------------------------------------------------
-- Raw data
-- ---------------------------------------------------------------------------

CREATE TABLE raw.observation (
    station_id   text NOT NULL REFERENCES core.station,
    variable     text NOT NULL REFERENCES core.variable,
    time         timestamptz NOT NULL,       -- end of the measurement interval
    value        double precision NOT NULL,
    source       text NOT NULL,              -- adapter that delivered the value
    fetched_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (station_id, variable, time)
);
CREATE INDEX observation_time_idx ON raw.observation (time);

-- Weather forecasts keep the time they were issued. A backtest may only use
-- forecasts that were already issued at the simulated forecast time.
CREATE TABLE raw.weather_forecast (
    location_id  text NOT NULL REFERENCES core.station,
    variable     text NOT NULL REFERENCES core.variable,
    issued_at    timestamptz NOT NULL,
    valid_time   timestamptz NOT NULL,
    value        double precision NOT NULL,
    source       text NOT NULL,
    fetched_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (location_id, variable, issued_at, valid_time)
);
CREATE INDEX weather_forecast_valid_idx ON raw.weather_forecast (valid_time);

-- ---------------------------------------------------------------------------
-- Validation
-- ---------------------------------------------------------------------------

CREATE TABLE core.quarantine (
    station_id   text NOT NULL,
    variable     text NOT NULL,
    time         timestamptz NOT NULL,
    rule         text NOT NULL,              -- e.g. 'range', 'step', 'flatline', 'manual'
    detail       text,
    detected_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (station_id, variable, time, rule),
    FOREIGN KEY (station_id, variable, time) REFERENCES raw.observation ON DELETE CASCADE
);

-- Cleaned observations: everything that is not in quarantine.
CREATE VIEW core.observation AS
SELECT o.station_id, o.variable, o.time, o.value, o.source
  FROM raw.observation o
 WHERE NOT EXISTS (
        SELECT 1 FROM core.quarantine q
         WHERE q.station_id = o.station_id AND q.variable = o.variable AND q.time = o.time);

-- ---------------------------------------------------------------------------
-- Models and forecasts
-- ---------------------------------------------------------------------------

CREATE TABLE ml.model (
    model_id        serial PRIMARY KEY,
    name            text NOT NULL,           -- e.g. 'moe_v8_real_bimodal'
    version         text NOT NULL,           -- e.g. git commit or release tag
    target_station  text NOT NULL REFERENCES core.station,
    trained_at      timestamptz NOT NULL,
    train_start     timestamptz,
    train_end       timestamptz,
    metrics         jsonb NOT NULL DEFAULT '{}'::jsonb,
    artifact_path   text NOT NULL,           -- path inside the models volume
    is_active       boolean NOT NULL DEFAULT false,
    created_at      timestamptz NOT NULL DEFAULT now(),
    UNIQUE (name, version)
);
-- At most one active model per forecast target.
CREATE UNIQUE INDEX model_one_active_idx ON ml.model (target_station) WHERE is_active;

CREATE TABLE ml.forecast (
    model_id     integer NOT NULL REFERENCES ml.model,
    issued_at    timestamptz NOT NULL,       -- forecast origin
    target_time  timestamptz NOT NULL,
    horizon_h    integer GENERATED ALWAYS AS ((extract(epoch FROM target_time - issued_at) / 3600)::integer) STORED,
    level_cm     double precision NOT NULL,
    lower_cm     double precision,           -- lower bound of the prediction interval
    upper_cm     double precision,           -- upper bound of the prediction interval
    PRIMARY KEY (model_id, issued_at, target_time),
    CHECK (target_time > issued_at),
    CHECK (lower_cm IS NULL OR lower_cm <= level_cm),
    CHECK (upper_cm IS NULL OR upper_cm >= level_cm)
);
CREATE INDEX forecast_issued_idx ON ml.forecast (issued_at DESC);

-- ---------------------------------------------------------------------------
-- Operations
-- ---------------------------------------------------------------------------

CREATE TABLE ops.job_run (
    run_id        bigserial PRIMARY KEY,
    job           text NOT NULL,
    status        text NOT NULL CHECK (status IN ('running', 'success', 'failed')),
    started_at    timestamptz NOT NULL DEFAULT now(),
    finished_at   timestamptz,
    rows_written  integer,
    message       text,
    details       jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX job_run_job_started_idx ON ops.job_run (job, started_at DESC);

CREATE TABLE ops.feedback (
    feedback_id    bigserial PRIMARY KEY,
    created_at     timestamptz NOT NULL DEFAULT now(),
    category       text NOT NULL CHECK (category IN ('forecast_wrong', 'page_broken', 'other')),
    comment        text NOT NULL CHECK (length(comment) BETWEEN 1 AND 2000),
    contact_email  text CHECK (contact_email IS NULL OR length(contact_email) <= 254),
    context        jsonb NOT NULL DEFAULT '{}'::jsonb,  -- forecast shown, model version, data age
    client_hash    text,                               -- salted hash of the IP, only for rate limiting
    notified_at    timestamptz                         -- when the team was notified (GitHub issue, chat)
);
CREATE INDEX feedback_client_created_idx ON ops.feedback (client_hash, created_at DESC);

-- ---------------------------------------------------------------------------
-- Permissions
-- ---------------------------------------------------------------------------

-- Supervisors (neckar_read): read everything, except contact e-mail addresses.
GRANT USAGE ON SCHEMA raw, core, ml, ops, meta TO neckar_read;
GRANT SELECT ON ALL TABLES IN SCHEMA raw, core, ml, ops, meta TO neckar_read;
REVOKE SELECT ON ops.feedback FROM neckar_read;
GRANT SELECT (feedback_id, created_at, category, comment, context, notified_at) ON ops.feedback TO neckar_read;
ALTER DEFAULT PRIVILEGES IN SCHEMA raw, core, ml, ops GRANT SELECT ON TABLES TO neckar_read;

-- Dashboard (neckar_dashboard): read cleaned data, forecasts and job runs,
-- write feedback only. It cannot read raw data or other people's feedback.
GRANT USAGE ON SCHEMA core, ml, ops TO neckar_dashboard;
GRANT SELECT ON ALL TABLES IN SCHEMA core, ml TO neckar_dashboard;
GRANT SELECT ON ops.job_run TO neckar_dashboard;
GRANT INSERT (category, comment, contact_email, context, client_hash) ON ops.feedback TO neckar_dashboard;
GRANT USAGE ON SEQUENCE ops.feedback_feedback_id_seq TO neckar_dashboard;
-- Rate limiting needs to count recent feedback per client, nothing more.
GRANT SELECT (client_hash, created_at) ON ops.feedback TO neckar_dashboard;
ALTER DEFAULT PRIVILEGES IN SCHEMA core, ml GRANT SELECT ON TABLES TO neckar_dashboard;
