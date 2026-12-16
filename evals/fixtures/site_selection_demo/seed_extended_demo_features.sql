-- Idempotent seed for extended synthetic demo control features (explicitly SYNTHETIC_DEMO, EPSG:4326)
-- Covers:
--   1. DEMO-HSR-SL-01: Chengdu Shuangliu (510116) synthetic suburban high-speed railway segment
--   2. DEMO-RV-ZJ-01: Zhejiang Province (330000) synthetic grade 4/5 river dike line
--   3. DEMO-RV-GS-01: Gansu Province (620000) synthetic grade 1 river dike line
BEGIN;
ALTER TABLE spatial_control_features ADD COLUMN IF NOT EXISTS feature_grade VARCHAR(64) NULL;
ALTER TABLE spatial_control_features ADD COLUMN IF NOT EXISTS half_width_m DOUBLE PRECISION NULL;
DELETE FROM spatial_control_features WHERE feature_code IN ('DEMO-HSR-SL-01', 'DEMO-RV-ZJ-01', 'DEMO-RV-GS-01');
INSERT INTO spatial_control_features (feature_code, adcode, category, name, road_class, feature_grade, half_width_m, source_dataset, geometry) VALUES ('DEMO-HSR-SL-01', '510116', 'railway', '双流区仿真高速铁路郊区段01', 'hsr', 'hsr_suburban', NULL, 'SYNTHETIC_DEMO', ST_SetSRID(ST_GeomFromGeoJSON('{"type":"LineString","coordinates":[[103.9185,30.514],[103.9235,30.5175],[103.9285,30.521]]}'), 4326));
INSERT INTO spatial_control_features (feature_code, adcode, category, name, road_class, feature_grade, half_width_m, source_dataset, geometry) VALUES ('DEMO-RV-ZJ-01', '330000', 'river', '浙江省杭嘉湖仿真四五级堤防河道01', NULL, 'river_grade4_5', NULL, 'SYNTHETIC_DEMO', ST_SetSRID(ST_GeomFromGeoJSON('{"type":"LineString","coordinates":[[120.21,30.21],[120.215,30.213],[120.22,30.216]]}'), 4326));
INSERT INTO spatial_control_features (feature_code, adcode, category, name, road_class, feature_grade, half_width_m, source_dataset, geometry) VALUES ('DEMO-RV-GS-01', '620000', 'river', '甘肃省黄河兰州段仿真一级堤防河道01', NULL, 'river_grade1', NULL, 'SYNTHETIC_DEMO', ST_SetSRID(ST_GeomFromGeoJSON('{"type":"LineString","coordinates":[[103.815,36.065],[103.8215,36.066],[103.828,36.067]]}'), 4326));
COMMIT;
