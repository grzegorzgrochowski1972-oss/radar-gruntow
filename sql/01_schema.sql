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

-- Zapis abonamentu. Adres jest identyfikatorem okresu próbnego.
-- Lista adresów nie jest publiczna. Klucz zapisu trzymamy jako skrót.
-- Konto z hasłem jest w tabeli users i może być powiązane przez user_id.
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

-- Konta użytkowników. E-mail jest unikalny bez względu na wielkość liter.
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    email TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    accepted_terms_at TIMESTAMPTZ,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_uidx ON users (LOWER(email));

CREATE TABLE IF NOT EXISTS user_sessions (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_user_sessions_user
    ON user_sessions (user_id, expires_at);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_password_reset_tokens_user
    ON password_reset_tokens (user_id, created_at DESC);

ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS user_id BIGINT REFERENCES users (id) ON DELETE SET NULL;
CREATE UNIQUE INDEX IF NOT EXISTS subscribers_user_id_uidx
    ON subscribers (user_id)
    WHERE user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_subscribers_email_lower ON subscribers (LOWER(email));

ALTER TABLE private_listings ADD COLUMN IF NOT EXISTS subscriber_id BIGINT REFERENCES subscribers (id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_private_listings_subscriber
    ON private_listings (subscriber_id, created_at DESC);

-- Płatności Stripe. Pola na koncie, synchronizacja z subscribers przy webhooku.
ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_customer_id TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS stripe_subscription_id TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS billing_status TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS billing_mode TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS paid_until TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS has_used_first_month_promo BOOLEAN;

UPDATE users
SET billing_status = 'trial'
WHERE billing_status IS NULL OR BTRIM(billing_status) = '';

UPDATE users
SET billing_mode = 'trial'
WHERE billing_mode IS NULL OR BTRIM(billing_mode) = '';

UPDATE users
SET has_used_first_month_promo = FALSE
WHERE has_used_first_month_promo IS NULL;

ALTER TABLE users ALTER COLUMN billing_status SET DEFAULT 'trial';
ALTER TABLE users ALTER COLUMN billing_mode SET DEFAULT 'trial';
ALTER TABLE users ALTER COLUMN has_used_first_month_promo SET DEFAULT FALSE;

CREATE UNIQUE INDEX IF NOT EXISTS users_stripe_customer_id_uidx
    ON users (stripe_customer_id)
    WHERE stripe_customer_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_users_stripe_subscription
    ON users (stripe_subscription_id)
    WHERE stripe_subscription_id IS NOT NULL;

-- Idempotencja webhooków Stripe. Ten sam event_id nie przedłuża dostępu drugi raz.
CREATE TABLE IF NOT EXISTS stripe_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Jedna aktywacja na sesję Checkout, także gdy przyjdzie completed i async_payment_succeeded.
CREATE TABLE IF NOT EXISTS stripe_checkout_sessions (
    session_id TEXT PRIMARY KEY,
    user_id BIGINT REFERENCES users (id) ON DELETE SET NULL,
    billing_mode TEXT,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
