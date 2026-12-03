-- 20261126_spatial_control_features.sql
-- Authoritative schema definition for spatial_control_features table used by GeoSQL and compliance analysis.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS spatial_control_features (
    id BIGSERIAL PRIMARY KEY,
    feature_code VARCHAR(64) NOT NULL,
    adcode VARCHAR(16) NOT NULL,
    category VARCHAR(32) NOT NULL,
    name VARCHAR(255) NOT NULL,
    road_class VARCHAR(64) NULL,
    source_dataset VARCHAR(128) NOT NULL,
    geometry GEOMETRY(Geometry, 4326) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_scf_geom
    ON spatial_control_features USING GIST (geometry);

CREATE INDEX IF NOT EXISTS idx_scf_adcode_cat
    ON spatial_control_features (adcode, category);
