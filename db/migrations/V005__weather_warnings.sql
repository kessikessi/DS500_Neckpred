-- Weather warnings for the website.
--
-- * Official warnings of the Deutscher Wetterdienst (DWD) for the warn cells
--   around the jetty, from the CAP files on opendata.dwd.de, in German and
--   English. The table holds the current set only: every fetch replaces the
--   rows of the configured warn cells.
-- * Two more Open-Meteo variables: visibility (fog) and the WMO weather code
--   (thunderstorm).

INSERT INTO core.variable (variable, unit, description, min_value, max_value, max_step) VALUES
    ('visibility',   'm',    'Horizontal visibility',                  0, 100000, NULL),
    ('weather_code', 'code', 'WMO weather interpretation code (0-99)', 0, 99,     NULL);

CREATE TABLE raw.weather_alert (
    alert_id        text        NOT NULL,      -- CAP identifier without language suffix
    warn_cell_id    bigint      NOT NULL,      -- DWD warn cell, e.g. 808416041 = Stadt Tuebingen
    source          text        NOT NULL DEFAULT 'dwd',
    fetched_at      timestamptz NOT NULL,
    status          text,                      -- actual, test, ...
    severity        text,                      -- minor, moderate, severe, extreme
    urgency         text,                      -- immediate, future
    certainty       text,
    response_type   text,                      -- prepare, monitor, allclear, none
    event_code      integer,                   -- DWD event code (II), e.g. 59 = fog
    effective       timestamptz,
    onset           timestamptz,
    expires         timestamptz,
    event_de        text, event_en       text,
    headline_de     text, headline_en    text,
    description_de  text, description_en text,
    instruction_de  text, instruction_en text,
    PRIMARY KEY (alert_id, warn_cell_id)
);

GRANT SELECT ON raw.weather_alert TO neckar_dashboard;
