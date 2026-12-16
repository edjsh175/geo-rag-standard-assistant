-- 20261215_spatial_control_features_grade_width.sql
-- Idempotently extend spatial_control_features with feature_grade and half_width_m
-- for river/feature grading and authoritative centerline half-width grounding.

ALTER TABLE spatial_control_features
    ADD COLUMN IF NOT EXISTS feature_grade VARCHAR(64) NULL;

ALTER TABLE spatial_control_features
    ADD COLUMN IF NOT EXISTS half_width_m DOUBLE PRECISION NULL;

CREATE INDEX IF NOT EXISTS idx_scf_feature_grade
    ON spatial_control_features (adcode, category, feature_grade);
