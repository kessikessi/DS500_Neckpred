-- Stations the model uses and the external ids the adapters need.
--
-- The adapters read their station lists from here (core.station.meta), so a
-- new gauge or weather station is added with a new migration, not in code.
--
-- LUBW gauges: lubw_nr = number in the LUBW CSV exports (Messstellennummer),
-- hvz_id = id on the HVZ website, pegelnullpunkt_m_nn = gauge zero in m above
-- sea level (from the HVZ). Water levels are in cm above gauge zero.

INSERT INTO core.variable (variable, unit, description, min_value, max_value, max_step) VALUES
    ('precipitation_probability', '%', 'Probability of precipitation in the forecast hour', 0, 100, NULL);

INSERT INTO core.station (station_id, source, name, kind, lat, lon, meta) VALUES
    ('lubw:kirchentellinsfurt', 'lubw', 'Kirchentellinsfurt (Neckar)', 'gauge', NULL, NULL,
     '{"lubw_nr": "420", "hvz_id": "00086", "water": "Neckar", "pegelnullpunkt_m_nn": 303.48, "role": "target"}'),
    ('lubw:horb', 'lubw', 'Horb (Neckar)', 'gauge', NULL, NULL,
     '{"lubw_nr": "411", "hvz_id": "00117", "water": "Neckar", "pegelnullpunkt_m_nn": 380.83}'),
    ('lubw:oberndorf', 'lubw', 'Oberndorf (Neckar)', 'gauge', NULL, NULL,
     '{"lubw_nr": "409", "hvz_id": "00197", "water": "Neckar", "pegelnullpunkt_m_nn": 459.83}'),
    ('lubw:rottweil', 'lubw', 'Rottweil (Neckar)', 'gauge', NULL, NULL,
     '{"lubw_nr": "76406", "hvz_id": "00441", "water": "Neckar", "pegelnullpunkt_m_nn": 549.63}'),
    ('lubw:pfaeffingen', 'lubw', 'Pfäffingen (Ammer)', 'gauge', NULL, NULL,
     '{"lubw_nr": "417", "hvz_id": "00359", "water": "Ammer", "pegelnullpunkt_m_nn": 346.07}'),
    ('lubw:tuebingen-steinlach', 'lubw', 'Tübingen (Steinlach)', 'gauge', NULL, NULL,
     '{"lubw_nr": "2489", "hvz_id": "00089", "water": "Steinlach", "pegelnullpunkt_m_nn": 339.28}'),

    ('dwd:02074', 'dwd', 'DWD-Station 02074', 'weather', NULL, NULL, '{"dwd_id": "02074"}'),
    ('dwd:03278', 'dwd', 'DWD-Station 03278', 'weather', NULL, NULL, '{"dwd_id": "03278"}'),
    ('dwd:03402', 'dwd', 'DWD-Station 03402', 'weather', NULL, NULL, '{"dwd_id": "03402"}'),
    ('dwd:04931', 'dwd', 'DWD-Station 04931', 'weather', NULL, NULL, '{"dwd_id": "04931"}'),
    ('dwd:06275', 'dwd', 'DWD-Station 06275', 'weather', NULL, NULL, '{"dwd_id": "06275"}'),

    -- Same grid point as data/moe_raw/open_meteo.csv
    ('om:tuebingen', 'open_meteo', 'Open-Meteo Gitterpunkt Tübingen', 'grid', 48.529858, 9.04349,
     '{"elevation_m": 334}');
