-- Positions of the LUBW gauges, from the master data of the HVZ
-- (pegel.html?id=..., tab "Stammdaten", ETRS89 / UTM zone 32N, converted to
-- WGS84 with pyproj). The website map uses the same values (app/static/rivers.json).

UPDATE core.station AS s SET lat = v.lat, lon = v.lon,
       meta = s.meta || jsonb_build_object('utm32_east', v.east, 'utm32_north', v.north)
  FROM (VALUES
    ('lubw:rottweil',            48.16587, 8.63819, 473097, 5334800),
    ('lubw:oberndorf',           48.28981, 8.57786, 468687, 5348598),
    ('lubw:horb',                48.44597, 8.70628, 478279, 5365912),
    ('lubw:pfaeffingen',         48.52628, 8.96420, 497357, 5374797),
    ('lubw:tuebingen-steinlach', 48.49052, 9.06587, 504867, 5370824),
    ('lubw:kirchentellinsfurt',  48.53484, 9.13370, 509870, 5375757)
  ) AS v(station_id, lat, lon, east, north)
 WHERE s.station_id = v.station_id;
