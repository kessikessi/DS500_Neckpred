-- Wind from the Open-Meteo forecast and read access for the dashboard.
--
-- The dashboard shows the current weather in Tuebingen (temperature, rain in
-- the next hours, wind). Those values live in raw.weather_forecast, which the
-- dashboard user could not read so far. It gets SELECT on this one table only,
-- raw.observation stays hidden (the dashboard reads validated measurements
-- from core.observation).

INSERT INTO core.variable (variable, unit, description, min_value, max_value, max_step) VALUES
    ('wind_speed',     'km/h', 'Mean wind speed 10 m above ground',               0, 250, NULL),
    ('wind_direction', 'deg',  'Direction the wind comes from, 0 = north',        0, 360, NULL),
    ('wind_gusts',     'km/h', 'Maximum gust 10 m above ground in the hour',      0, 300, NULL);

GRANT USAGE ON SCHEMA raw TO neckar_dashboard;
GRANT SELECT ON raw.weather_forecast TO neckar_dashboard;
