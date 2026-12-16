-- Schemat radaru gruntów. Uruchamiany przy pierwszym starcie Postgresa
-- oraz ponownie przez aplikację (CREATE IF NOT EXISTS).

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS parcels (
    teryt TEXT PRIMARY KEY,
    voivodeship TEXT,
    county TEXT,
    commune TEXT,
    precinct TEXT,
    parcel_number TEXT,
    area_m2 NUMERIC,
    has_mpzp BOOLEAN,
    has_protected_soil BOOLEAN,
    direct_public_road_access BOOLEAN,
    neighbors_100m INTEGER,
    rcn_median_per_m2 NUMERIC,
    geom geometry(MultiPolygon, 2180),
    report JSONB NOT NULL,
    analyzed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_parcels_geom ON parcels USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_parcels_filters
    ON parcels (county, area_m2, has_mpzp, has_protected_soil, direct_public_road_access);
