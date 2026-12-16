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

-- Cena wpisana ręcznie przy prześwietlonej działce. To nie jest ogłoszenie z portalu.
CREATE TABLE IF NOT EXISTS asking_prices (
    id BIGSERIAL PRIMARY KEY,
    teryt TEXT NOT NULL REFERENCES parcels (teryt) ON DELETE CASCADE,
    asking_price_pln NUMERIC NOT NULL CHECK (asking_price_pln > 0),
    area_m2 NUMERIC,
    asking_per_m2 NUMERIC,
    rcn_median_per_m2 NUMERIC,
    discount_pct NUMERIC,
    meets_threshold BOOLEAN,
    threshold_pct NUMERIC NOT NULL DEFAULT 30,
    comparable BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_asking_prices_teryt
    ON asking_prices (teryt, created_at DESC);

-- Zapis na test. Adresy nie są wystawiane publiczną listą i nic stąd nie wychodzi mailem.
CREATE TABLE IF NOT EXISTS subscribers (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    discount_threshold_pct NUMERIC NOT NULL DEFAULT 30 CHECK (
        discount_threshold_pct >= 0 AND discount_threshold_pct <= 100
    ),
    area_label TEXT,
    filters JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT subscribers_email_unique UNIQUE (email)
);

CREATE INDEX IF NOT EXISTS idx_subscribers_created
    ON subscribers (created_at DESC);
