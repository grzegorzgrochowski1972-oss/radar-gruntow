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
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_username TEXT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_display_name TEXT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_profile_fetched_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS telegram_test_sent_at TIMESTAMPTZ;

-- Istniejący zapis bez etapu zostaje na trialu.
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
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    billing_status TEXT DEFAULT 'trial',
    paid_until TIMESTAMPTZ,
    has_used_first_month_promo BOOLEAN DEFAULT FALSE
);

CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower_uidx ON users (LOWER(email));

ALTER TABLE users ADD COLUMN IF NOT EXISTS billing_status TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS paid_until TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS has_used_first_month_promo BOOLEAN;

UPDATE users
SET billing_status = 'trial'
WHERE billing_status IS NULL OR BTRIM(billing_status) = '';

UPDATE users
SET has_used_first_month_promo = FALSE
WHERE has_used_first_month_promo IS NULL;

ALTER TABLE users ALTER COLUMN billing_status SET DEFAULT 'trial';
ALTER TABLE users ALTER COLUMN has_used_first_month_promo SET DEFAULT FALSE;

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

-- Płatności Paynow. external_id jest naszym numerem zamówienia (Idempotency-Key).
-- credited_at gwarantuje, że ponowiony webhook CONFIRMED nie przedłuży paid_until drugi raz.
CREATE TABLE IF NOT EXISTS paynow_payments (
    external_id TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    paynow_payment_id TEXT UNIQUE,
    amount_grosze INTEGER NOT NULL,
    currency TEXT NOT NULL DEFAULT 'PLN',
    is_first_month_promo BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'NEW',
    credited_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_paynow_payments_user
    ON paynow_payments (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_paynow_payments_paynow_id
    ON paynow_payments (paynow_payment_id);

-- Odczyt szczegółów ogłoszenia przetargu. Ten sam URL i ta sama treść nie są parsowane drugi raz.
CREATE TABLE IF NOT EXISTS tender_detail_cache (
    url TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    last_modified TEXT,
    extracted JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Ogłoszenia działek ze źródeł, które pozwalają na automatyczny odczyt.
-- Trzymamy link i pola kluczowe. Zdjęć ani pełnych opisów nie zapisujemy.
CREATE TABLE IF NOT EXISTS market_listings (
    id BIGSERIAL PRIMARY KEY,
    source_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    catalog_url TEXT,
    external_id TEXT,
    title TEXT,
    price_pln NUMERIC,
    area_m2 NUMERIC,
    price_per_m2 NUMERIC,
    location_text TEXT,
    gmina TEXT,
    powiat TEXT,
    wojewodztwo TEXT,
    teryt TEXT,
    listed_at DATE,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rcn_median_per_m2 NUMERIC,
    discount_pct NUMERIC,
    comparable BOOLEAN NOT NULL DEFAULT FALSE,
    rcn_note TEXT,
    sanity_ok BOOLEAN NOT NULL DEFAULT TRUE,
    dedupe_key TEXT NOT NULL,
    canonical_id BIGINT REFERENCES market_listings (id) ON DELETE SET NULL,
    is_canonical BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT market_listings_source_url UNIQUE (source_id, source_url)
);

CREATE INDEX IF NOT EXISTS idx_market_listings_seen
    ON market_listings (last_seen_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_market_listings_dedupe
    ON market_listings (dedupe_key);
CREATE INDEX IF NOT EXISTS idx_market_listings_place
    ON market_listings (gmina, powiat, wojewodztwo);
CREATE INDEX IF NOT EXISTS idx_market_listings_canonical
    ON market_listings (is_canonical, last_seen_at DESC);

-- Obserwowany obszar i filtry automatycznych alertów. Próg rabatu zostaje przy abonamencie.
CREATE TABLE IF NOT EXISTS market_watch (
    subscriber_id BIGINT PRIMARY KEY REFERENCES subscribers (id) ON DELETE CASCADE,
    auto_alerts BOOLEAN NOT NULL DEFAULT TRUE,
    areas JSONB,
    min_price_pln NUMERIC,
    max_price_pln NUMERIC,
    min_area_m2 NUMERIC,
    max_area_m2 NUMERIC,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE market_watch ADD COLUMN IF NOT EXISTS tender_alerts BOOLEAN NOT NULL DEFAULT TRUE;

-- Jedna wysyłka na abonenta i kanoniczne ogłoszenie (także gdy oferta wraca z innego źródła).
CREATE TABLE IF NOT EXISTS market_listing_alerts (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    listing_id BIGINT NOT NULL REFERENCES market_listings (id) ON DELETE CASCADE,
    canonical_id BIGINT NOT NULL,
    telegram_sent BOOLEAN NOT NULL DEFAULT FALSE,
    email_sent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at TIMESTAMPTZ,
    CONSTRAINT market_listing_alerts_once UNIQUE (subscriber_id, canonical_id)
);

CREATE INDEX IF NOT EXISTS idx_market_listing_alerts_subscriber
    ON market_listing_alerts (subscriber_id, created_at DESC);

-- Cache odpowiedzi źródła. Ten sam URL nie jest pobierany ponownie przed upływem TTL.
CREATE TABLE IF NOT EXISTS market_fetch_cache (
    url TEXT PRIMARY KEY,
    content_hash TEXT NOT NULL,
    body TEXT NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Obserwowane gminy i działki. Alert o zmianie planu jest funkcją abonamentu.
CREATE TABLE IF NOT EXISTS plan_watches (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('gmina', 'parcel')),
    gmina_teryt TEXT NOT NULL,
    teryt TEXT NOT NULL DEFAULT '',
    commune TEXT,
    county TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT plan_watches_once UNIQUE (subscriber_id, kind, gmina_teryt, teryt)
);

CREATE INDEX IF NOT EXISTS idx_plan_watches_gmina
    ON plan_watches (gmina_teryt, kind);
CREATE INDEX IF NOT EXISTS idx_plan_watches_subscriber
    ON plan_watches (subscriber_id, created_at DESC);

-- Ostatni udany odczyt źródła. Nieudane pobranie nie nadpisuje fingerprintu pustką.
CREATE TABLE IF NOT EXISTS plan_source_snapshots (
    source_key TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    payload JSONB NOT NULL,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_error TEXT,
    last_error_at TIMESTAMPTZ
);

-- Zdarzenie planistyczne: zmiana zbioru APP albo ogłoszenie BIP.
CREATE TABLE IF NOT EXISTS plan_events (
    id BIGSERIAL PRIMARY KEY,
    event_key TEXT NOT NULL UNIQUE,
    gmina_teryt TEXT NOT NULL,
    commune TEXT,
    county TEXT,
    plan_kind TEXT NOT NULL,
    event_type TEXT NOT NULL,
    title TEXT NOT NULL,
    source_url TEXT,
    source_name TEXT,
    deadline DATE,
    published_at TIMESTAMPTZ,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    baseline BOOLEAN NOT NULL DEFAULT FALSE,
    payload JSONB
);

CREATE INDEX IF NOT EXISTS idx_plan_events_gmina
    ON plan_events (gmina_teryt, detected_at DESC);
CREATE INDEX IF NOT EXISTS idx_plan_events_type
    ON plan_events (event_type, plan_kind, detected_at DESC);

-- Porównanie stref obserwowanej działki przy zdarzeniu.
CREATE TABLE IF NOT EXISTS plan_parcel_impacts (
    id BIGSERIAL PRIMARY KEY,
    event_id BIGINT NOT NULL REFERENCES plan_events (id) ON DELETE CASCADE,
    teryt TEXT NOT NULL,
    old_zone TEXT,
    new_zone TEXT,
    old_class TEXT,
    new_class TEXT,
    change_kind TEXT NOT NULL,
    details JSONB,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT plan_parcel_impacts_once UNIQUE (event_id, teryt)
);

CREATE INDEX IF NOT EXISTS idx_plan_parcel_impacts_teryt
    ON plan_parcel_impacts (teryt, computed_at DESC);

-- Jedna wysyłka na abonenta i zdarzenie. Ponowienie po błędzie obu kanałów zwalnia rezerwację.
CREATE TABLE IF NOT EXISTS plan_alert_deliveries (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    event_id BIGINT NOT NULL REFERENCES plan_events (id) ON DELETE CASCADE,
    telegram_sent_at TIMESTAMPTZ,
    email_sent_at TIMESTAMPTZ,
    telegram_message_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT plan_alert_deliveries_once UNIQUE (subscriber_id, event_id)
);

CREATE INDEX IF NOT EXISTS idx_plan_alert_deliveries_subscriber
    ON plan_alert_deliveries (subscriber_id, created_at DESC);

-- Osobny adres odbiorczy na subdomenie. Token jest losowy i nie da się go zgadnąć.
CREATE TABLE IF NOT EXISTS inbound_mailboxes (
    subscriber_id BIGINT PRIMARY KEY REFERENCES subscribers (id) ON DELETE CASCADE,
    local_part TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    rotated_at TIMESTAMPTZ,
    CONSTRAINT inbound_mailboxes_local_part UNIQUE (local_part)
);

-- Potwierdzenie przekazywania (np. Gmail). Kod i link są pokazywane w panelu.
CREATE TABLE IF NOT EXISTS inbound_confirmations (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    provider TEXT,
    confirmation_code TEXT,
    confirmation_url TEXT,
    subject TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    dismissed_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_inbound_confirmations_subscriber
    ON inbound_confirmations (subscriber_id, created_at DESC);

-- Ślad przyjęcia wiadomości do limitu i idempotencji webhooka. Bez treści maila.
CREATE TABLE IF NOT EXISTS inbound_receipts (
    id BIGSERIAL PRIMARY KEY,
    local_part TEXT NOT NULL,
    provider_email_id TEXT,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    listing_count INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS inbound_receipts_provider_email_uidx
    ON inbound_receipts (provider_email_id)
    WHERE provider_email_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_inbound_receipts_local_part
    ON inbound_receipts (local_part, received_at DESC);

ALTER TABLE private_listings ADD COLUMN IF NOT EXISTS source_kind TEXT;
ALTER TABLE private_listings ADD COLUMN IF NOT EXISTS portal TEXT;
ALTER TABLE private_listings ADD COLUMN IF NOT EXISTS canonical_key TEXT;

UPDATE private_listings
SET source_kind = 'manual'
WHERE source_kind IS NULL OR BTRIM(source_kind) = '';

ALTER TABLE private_listings ALTER COLUMN source_kind SET DEFAULT 'manual';

CREATE UNIQUE INDEX IF NOT EXISTS private_listings_inbound_once_uidx
    ON private_listings (subscriber_id, canonical_key)
    WHERE source_kind = 'email_alert'
      AND canonical_key IS NOT NULL
      AND subscriber_id IS NOT NULL;

-- Jedna wysyłka alertu na abonenta i ogłoszenie z powiadomienia e-mail.
CREATE TABLE IF NOT EXISTS inbound_listing_alerts (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    listing_id BIGINT NOT NULL REFERENCES private_listings (id) ON DELETE CASCADE,
    telegram_sent BOOLEAN NOT NULL DEFAULT FALSE,
    email_sent BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at TIMESTAMPTZ,
    CONSTRAINT inbound_listing_alerts_once UNIQUE (subscriber_id, listing_id)
);

CREATE INDEX IF NOT EXISTS idx_inbound_listing_alerts_subscriber
    ON inbound_listing_alerts (subscriber_id, created_at DESC);

-- Jedna wysyłka alertu o okazji z przetargu na abonenta i ogłoszenie.
-- Pierwsze odświeżenie po wdrożeniu wysyła też okazje, które już są na liście.
CREATE TABLE IF NOT EXISTS tender_alert_deliveries (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    tender_key TEXT NOT NULL,
    telegram_sent_at TIMESTAMPTZ,
    email_sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT tender_alert_deliveries_once UNIQUE (subscriber_id, tender_key)
);

CREATE INDEX IF NOT EXISTS idx_tender_alert_deliveries_subscriber
    ON tender_alert_deliveries (subscriber_id, created_at DESC);

-- Nowy cennik: okres rozliczeniowy, promocja Inwestor 49 zł, przypomnienie przed końcem.
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS billing_period TEXT;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS inwestor_promo_used BOOLEAN;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS renewal_reminded_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS inwestor_promo_used BOOLEAN;

UPDATE subscribers
SET inwestor_promo_used = COALESCE(inwestor_promo_used, promo_used, FALSE)
WHERE inwestor_promo_used IS NULL;

UPDATE users
SET inwestor_promo_used = COALESCE(inwestor_promo_used, has_used_first_month_promo, FALSE)
WHERE inwestor_promo_used IS NULL;

ALTER TABLE subscribers ALTER COLUMN billing_period SET DEFAULT 'month';
ALTER TABLE subscribers ALTER COLUMN inwestor_promo_used SET DEFAULT FALSE;
ALTER TABLE users ALTER COLUMN inwestor_promo_used SET DEFAULT FALSE;

-- Stare etapy 199/299 zł przechodzą na Inwestor z zachowaniem daty końca.
UPDATE subscribers
SET plan_code = 'inwestor',
    billing_period = COALESCE(NULLIF(BTRIM(billing_period), ''), 'month'),
    inwestor_promo_used = TRUE,
    promo_used = TRUE
WHERE plan_code IN ('promo', 'regular');

UPDATE users u
SET inwestor_promo_used = TRUE,
    has_used_first_month_promo = TRUE
WHERE COALESCE(u.has_used_first_month_promo, FALSE) = TRUE
   OR EXISTS (
        SELECT 1 FROM subscribers s
        WHERE (s.user_id = u.id OR LOWER(s.email) = LOWER(u.email))
          AND s.plan_code = 'inwestor'
          AND s.paid_ends_at IS NOT NULL
   );

-- Długi trial przyznany administracyjnie (np. id 4 do 2027-12-31) zostaje pełnym dostępem Pro.
UPDATE subscribers
SET plan_code = 'comp',
    paid_started_at = COALESCE(paid_started_at, trial_started_at, NOW()),
    paid_ends_at = COALESCE(paid_ends_at, trial_ends_at),
    billing_period = COALESCE(NULLIF(BTRIM(billing_period), ''), 'comp')
WHERE COALESCE(NULLIF(BTRIM(plan_code), ''), 'trial') IN ('trial', 'free')
  AND trial_ends_at IS NOT NULL
  AND trial_ends_at > NOW() + INTERVAL '30 days';

UPDATE subscribers
SET plan_code = 'comp',
    paid_started_at = COALESCE(paid_started_at, trial_started_at, NOW()),
    paid_ends_at = TIMESTAMPTZ '2027-12-31 23:59:59+00',
    trial_ends_at = TIMESTAMPTZ '2027-12-31 23:59:59+00',
    billing_period = 'comp'
WHERE id = 4;

ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS product_code TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS period_days INTEGER;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS teryt TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_company BOOLEAN;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_nip TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_company_name TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_name TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_address TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_email TEXT;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoiced_at TIMESTAMPTZ;
ALTER TABLE paynow_payments ADD COLUMN IF NOT EXISTS invoice_hook_at TIMESTAMPTZ;

UPDATE paynow_payments
SET product_code = CASE
        WHEN COALESCE(is_first_month_promo, FALSE) THEN 'inwestor_promo'
        ELSE COALESCE(NULLIF(BTRIM(product_code), ''), 'inwestor_month')
    END
WHERE product_code IS NULL OR BTRIM(product_code) = '';

UPDATE paynow_payments
SET period_days = COALESCE(period_days, 30)
WHERE period_days IS NULL;

UPDATE paynow_payments
SET invoice_company = COALESCE(invoice_company, FALSE)
WHERE invoice_company IS NULL;

-- Zużycie analiz działek: jeden TERYT liczy się raz w miesiącu kalendarzowym.
CREATE TABLE IF NOT EXISTS parcel_analysis_usage (
    id BIGSERIAL PRIMARY KEY,
    subscriber_id BIGINT NOT NULL REFERENCES subscribers (id) ON DELETE CASCADE,
    teryt TEXT NOT NULL,
    year_month TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT parcel_analysis_usage_once UNIQUE (subscriber_id, teryt, year_month)
);

CREATE INDEX IF NOT EXISTS idx_parcel_analysis_usage_month
    ON parcel_analysis_usage (subscriber_id, year_month);

-- Kupiony albo wygenerowany raport PDF. Plik jest w bazie, bo dysk hostingu jest ulotny.
CREATE TABLE IF NOT EXISTS parcel_reports (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    subscriber_id BIGINT REFERENCES subscribers (id) ON DELETE SET NULL,
    teryt TEXT NOT NULL,
    payment_external_id TEXT,
    pdf BYTEA NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_parcel_reports_user
    ON parcel_reports (user_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS parcel_reports_payment_uidx
    ON parcel_reports (payment_external_id)
    WHERE payment_external_id IS NOT NULL;

-- Faktura VAT z Fakturowni. Jedna płatność Paynow ma najwyżej jeden dokument.
CREATE TABLE IF NOT EXISTS invoices (
    id BIGSERIAL PRIMARY KEY,
    payment_external_id TEXT NOT NULL UNIQUE REFERENCES paynow_payments (external_id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    fakturownia_id BIGINT,
    number TEXT,
    view_url TEXT,
    pdf_url TEXT,
    token TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    email_status TEXT,
    amount_grosze INTEGER NOT NULL,
    product_code TEXT,
    paid_on DATE,
    last_error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    issued_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_invoices_user
    ON invoices (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_invoices_retry
    ON invoices (status, updated_at)
    WHERE status IN ('pending', 'failed', 'skipped', 'issued');

-- Newsletter: zgoda RODO, wydania, pozycje i dostawy. Istniejące konta nie są zapisywane automatycznie.
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_opt_in BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_consent_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_consent_source TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_consent_text_version TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_unsubscribed_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS newsletter_invite_dismissed_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS newsletter_issues (
    id BIGSERIAL PRIMARY KEY,
    week_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    subject TEXT,
    html TEXT,
    text_body TEXT,
    content JSONB,
    approval_required BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    approved_at TIMESTAMPTZ,
    sending_at TIMESTAMPTZ,
    sent_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ,
    owner_preview_sent_at TIMESTAMPTZ,
    last_error TEXT
);

CREATE INDEX IF NOT EXISTS idx_newsletter_issues_status
    ON newsletter_issues (status, created_at DESC);

CREATE TABLE IF NOT EXISTS newsletter_items (
    id BIGSERIAL PRIMARY KEY,
    issue_id BIGINT NOT NULL REFERENCES newsletter_issues (id) ON DELETE CASCADE,
    section TEXT NOT NULL,
    item_key TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT,
    item_date DATE,
    source_url TEXT,
    source_name TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT newsletter_items_issue_key UNIQUE (issue_id, item_key)
);

CREATE INDEX IF NOT EXISTS idx_newsletter_items_key
    ON newsletter_items (item_key);

CREATE TABLE IF NOT EXISTS newsletter_deliveries (
    id BIGSERIAL PRIMARY KEY,
    issue_id BIGINT NOT NULL REFERENCES newsletter_issues (id) ON DELETE CASCADE,
    user_id BIGINT REFERENCES users (id) ON DELETE SET NULL,
    email TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    provider_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    sent_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT newsletter_deliveries_once UNIQUE (issue_id, email, kind)
);

CREATE INDEX IF NOT EXISTS idx_newsletter_deliveries_issue
    ON newsletter_deliveries (issue_id, status);

CREATE TABLE IF NOT EXISTS newsletter_events (
    id BIGSERIAL PRIMARY KEY,
    provider_email_id TEXT,
    event_type TEXT NOT NULL,
    email TEXT,
    payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS newsletter_events_provider_uidx
    ON newsletter_events (provider_email_id, event_type)
    WHERE provider_email_id IS NOT NULL;

-- Dzienne zużycie funkcji AI. subject_key to konto albo skrót adresu niezalogowanego.
CREATE TABLE IF NOT EXISTS ai_usage_daily (
    subject_key TEXT NOT NULL,
    day DATE NOT NULL,
    used INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (subject_key, day)
);

-- Log tokenów i szacunkowego kosztu. Bez treści pytań i bez kluczy.
CREATE TABLE IF NOT EXISTS ai_usage_log (
    id BIGSERIAL PRIMARY KEY,
    subject_key TEXT NOT NULL,
    feature TEXT NOT NULL,
    model TEXT,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    cost_usd NUMERIC,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_log_created ON ai_usage_log (created_at);

-- Podsumowanie raportu, jedno na działkę i moment analizy.
CREATE TABLE IF NOT EXISTS ai_report_summaries (
    teryt TEXT PRIMARY KEY,
    analyzed_at TIMESTAMPTZ,
    summary TEXT NOT NULL,
    model TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Potwierdzenie adresu i ochrona okresu próbnego.
ALTER TABLE users ADD COLUMN IF NOT EXISTS canonical_email TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified_at TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verification_sent_at TIMESTAMPTZ;
ALTER TABLE subscribers ADD COLUMN IF NOT EXISTS canonical_email TEXT;

CREATE UNIQUE INDEX IF NOT EXISTS users_canonical_email_uidx
    ON users (canonical_email)
    WHERE canonical_email IS NOT NULL;

CREATE TABLE IF NOT EXISTS schema_migrations (
    name TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS email_verification_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at TIMESTAMPTZ NOT NULL,
    used_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_email_verification_tokens_user
    ON email_verification_tokens (user_id, created_at DESC);

-- Skróty identyfikatora przeglądarki i adresu IP. Surowe wartości nie są zapisywane.
CREATE TABLE IF NOT EXISTS trial_claims (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT REFERENCES users (id) ON DELETE SET NULL,
    canonical_email TEXT NOT NULL,
    device_hash TEXT,
    ip_hash TEXT,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_trial_claims_canonical
    ON trial_claims (canonical_email, claimed_at DESC);
CREATE INDEX IF NOT EXISTS idx_trial_claims_device
    ON trial_claims (device_hash, claimed_at DESC);
CREATE INDEX IF NOT EXISTS idx_trial_claims_ip
    ON trial_claims (ip_hash, claimed_at DESC);
