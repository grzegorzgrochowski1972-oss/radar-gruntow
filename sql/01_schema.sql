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
    extra_costs_pln NUMERIC,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE asking_prices ADD COLUMN IF NOT EXISTS extra_costs_pln NUMERIC;

CREATE INDEX IF NOT EXISTS idx_asking_prices_teryt
    ON asking_prices (teryt, created_at DESC);

-- Zapis na test. Adres jest identyfikatorem okresu próbnego.
-- Lista adresów nie jest publiczna i nic stąd nie wychodzi mailem.
-- Klucz zapisu trzymamy jako skrót. Hasła nie ma.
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
    trial_started_at TIMESTAMPTZ,
    trial_ends_at TIMESTAMPTZ,
    telegram_chat_id BIGINT,
    telegram_linked_at TIMESTAMPTZ,
    access_token_hash TEXT,
    plan_code TEXT DEFAULT 'trial',
    paid_started_at TIMESTAMPTZ,
    paid_ends_at TIMESTAMPTZ,
    promo_used BOOLEAN DEFAULT FALSE,
    CONSTRAINT subscribers_email_unique UNIQUE (email)
);

ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS trial_started_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS trial_ends_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_chat_id BIGINT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_linked_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS access_token_hash TEXT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS plan_code TEXT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS paid_started_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS paid_ends_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS promo_used BOOLEAN;

-- Istniejący zapis bez etapu zostaje na trialu. Promocja 199 zł jest jeszcze dostępna.
UPDATE subscribers
SET plan_code = 'trial'
WHERE plan_code IS NULL OR BTRIM(plan_code) = '';

UPDATE subscribers
SET promo_used = FALSE
WHERE promo_used IS NULL;

ALTER TABLE subscribers ALTER COLUMN plan_code SET DEFAULT 'trial';
ALTER TABLE subscribers ALTER COLUMN promo_used SET DEFAULT FALSE;

CREATE INDEX IF NOT EXISTS idx_subscribers_created
    ON subscribers (created_at DESC);

-- Jednorazowy kod ze Start w bocie. W bazie jest tylko skrót kodu.
CREATE TABLE IF NOT EXISTS telegram_link_codes (
    code_hash TEXT PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_telegram_link_codes_subscriber
    ON telegram_link_codes (subscriber_id, created_at DESC);

-- Jedna wysłana okazja na abonenta, działkę i cenę ofertową.
CREATE TABLE IF NOT EXISTS opportunity_notifications (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    teryt TEXT NOT NULL,
    asking_price_pln NUMERIC NOT NULL,
    discount_pct NUMERIC,
    threshold_pct NUMERIC,
    telegram_message_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at TIMESTAMPTZ,
    CONSTRAINT opportunity_notifications_once UNIQUE (subscriber_id, teryt, asking_price_pln)
);

CREATE INDEX IF NOT EXISTS idx_opportunity_notifications_subscriber
    ON opportunity_notifications (subscriber_id, created_at DESC);

-- Ogłoszenia wklejone albo przekazane przez użytkownika. To nie jest crawler portali.
CREATE TABLE IF NOT EXISTS private_listings (
    id BIGSERIAL PRIMARY KEY,
    source_url TEXT,
    title TEXT,
    location_text TEXT,
    teryt TEXT,
    price_pln NUMERIC,
    area_m2 NUMERIC,
    price_per_m2 NUMERIC,
    seller_type TEXT,
    seller_signals TEXT,
    rcn_median_per_m2 NUMERIC,
    discount_pct NUMERIC,
    is_opportunity BOOLEAN NOT NULL DEFAULT FALSE,
    raw_excerpt TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_private_listings_created
    ON private_listings (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_private_listings_filters
    ON private_listings (seller_type, is_opportunity, created_at DESC);
