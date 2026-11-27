-- Synthetic ecological protection redline demo polygon for Expansion B/C (explicitly SYNTHETIC_DEMO)
BEGIN;
DELETE FROM spatial_control_features WHERE feature_code = 'DEMO-ECO-SL-01';
INSERT INTO spatial_control_features (feature_code, adcode, category, name, road_class, source_dataset, geometry) VALUES ('DEMO-ECO-SL-01', '510116', 'ecological_redline', '双流区仿真生态保护红线样区01', NULL, 'SYNTHETIC_DEMO', ST_SetSRID(ST_GeomFromGeoJSON('{"type":"Polygon","coordinates":[[[103.992714,30.532779],[103.991991,30.532012],[103.992679,30.531531],[103.993402,30.532298],[103.992714,30.532779]]]}'), 4326));
COMMIT;
