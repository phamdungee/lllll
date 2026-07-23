-- =============================================================================
-- Supabase schema cho TrackShopee webcheck (Node.js + Python bot)
-- Dán vào: https://supabase.com/dashboard/project/ppijotxmcmfoaffwtylx/sql/new
-- =============================================================================

-- ─── accounts ─────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.accounts (
    id           TEXT PRIMARY KEY,
    telegram_id  TEXT,
    username     TEXT,
    status       TEXT,
    last_checked TIMESTAMPTZ,
    created_at   TIMESTAMPTZ DEFAULT NOW(),
    updated_at   TIMESTAMPTZ DEFAULT NOW(),
    doc          JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_accounts_doc        ON public.accounts USING gin(doc);
CREATE INDEX IF NOT EXISTS idx_accounts_telegram   ON public.accounts (telegram_id);
CREATE INDEX IF NOT EXISTS idx_accounts_username   ON public.accounts (username);

-- ─── system_proxies ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.system_proxies (
    id               TEXT PRIMARY KEY,
    key              TEXT UNIQUE,
    source_id        TEXT,
    protocol         TEXT DEFAULT 'http',
    host             TEXT,
    port             INTEGER,
    is_active        BOOLEAN DEFAULT TRUE,
    last_used_at     TIMESTAMPTZ,
    use_count        INTEGER DEFAULT 0,
    created_at       TIMESTAMPTZ DEFAULT NOW(),
    updated_at       TIMESTAMPTZ DEFAULT NOW(),
    doc              JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_system_proxies_doc      ON public.system_proxies USING gin(doc);
CREATE INDEX IF NOT EXISTS idx_system_proxies_active   ON public.system_proxies (is_active, last_used_at, use_count);

-- ─── telegram_users ───────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.telegram_users (
    id          TEXT PRIMARY KEY,
    telegram_id TEXT UNIQUE,
    username    TEXT,
    last_seen   TIMESTAMPTZ,
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    updated_at  TIMESTAMPTZ DEFAULT NOW(),
    doc         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_telegram_users_doc        ON public.telegram_users USING gin(doc);
CREATE INDEX IF NOT EXISTS idx_telegram_users_tgid       ON public.telegram_users (telegram_id);

-- ─── telegram_sessions ────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.telegram_sessions (
    id          TEXT PRIMARY KEY,
    token_hash  TEXT UNIQUE,
    telegram_id TEXT,
    expires_at  TIMESTAMPTZ,
    last_seen   TIMESTAMPTZ,
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    doc         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_telegram_sessions_doc    ON public.telegram_sessions USING gin(doc);
CREATE INDEX IF NOT EXISTS idx_telegram_sessions_hash   ON public.telegram_sessions (token_hash);
CREATE INDEX IF NOT EXISTS idx_telegram_sessions_tgid   ON public.telegram_sessions (telegram_id);

-- ─── telegram_login_codes ─────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.telegram_login_codes (
    id          TEXT PRIMARY KEY,
    code        TEXT UNIQUE,
    status      TEXT DEFAULT 'pending',
    telegram_id TEXT,
    expires_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    doc         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_telegram_login_codes_doc    ON public.telegram_login_codes USING gin(doc);
CREATE INDEX IF NOT EXISTS idx_telegram_login_codes_code   ON public.telegram_login_codes (code);
CREATE INDEX IF NOT EXISTS idx_telegram_login_codes_status ON public.telegram_login_codes (status);

-- ─── bot_states ───────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.bot_states (
    id         TEXT PRIMARY KEY,
    key        TEXT UNIQUE,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_bot_states_key ON public.bot_states (key);

-- ─── shopee_account_lookup_cache ──────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.shopee_account_lookup_cache (
    id         TEXT PRIMARY KEY,
    key        TEXT UNIQUE,
    expires_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_shopee_lookup_cache_key ON public.shopee_account_lookup_cache (key);

-- ─── shopee_product_result_cache ──────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS public.shopee_product_result_cache (
    id         TEXT PRIMARY KEY,
    key        TEXT UNIQUE,
    expires_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_shopee_product_cache_key ON public.shopee_product_result_cache (key);

-- ─── Bảng Python bot (giữ nguyên từ schema cũ) ───────────────────────────────
CREATE TABLE IF NOT EXISTS public.orders (
    id                 TEXT PRIMARY KEY,
    order_id           TEXT,
    user_id            BIGINT,
    status             TEXT,
    type               TEXT,
    product_id         TEXT,
    sale_completed_at  TIMESTAMPTZ,
    delivered_at       TIMESTAMPTZ,
    created_at         TIMESTAMPTZ DEFAULT NOW(),
    updated_at         TIMESTAMPTZ DEFAULT NOW(),
    doc                JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_orders_doc ON public.orders USING gin(doc);

CREATE TABLE IF NOT EXISTS public.products (
    id         TEXT PRIMARY KEY,
    product_id TEXT,
    name       TEXT,
    price      NUMERIC,
    status     TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_products_doc ON public.products USING gin(doc);

CREATE TABLE IF NOT EXISTS public.users (
    id          TEXT PRIMARY KEY,
    telegram_id BIGINT,
    username    TEXT,
    balance     NUMERIC DEFAULT 0,
    created_at  TIMESTAMPTZ DEFAULT NOW(),
    updated_at  TIMESTAMPTZ DEFAULT NOW(),
    doc         JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_users_doc ON public.users USING gin(doc);

CREATE TABLE IF NOT EXISTS public.settings (
    id         TEXT PRIMARY KEY,
    key        TEXT,
    value      JSONB,
    updated_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.spx_logs (
    id            TEXT PRIMARY KEY,
    tracking_code TEXT,
    status        TEXT,
    created_at    TIMESTAMPTZ DEFAULT NOW(),
    doc           JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.groups (
    id         TEXT PRIMARY KEY,
    chat_id    BIGINT,
    title      TEXT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.processed_transactions (
    id             TEXT PRIMARY KEY,
    transaction_id TEXT,
    amount         NUMERIC,
    user_id        BIGINT,
    created_at     TIMESTAMPTZ DEFAULT NOW(),
    doc            JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public.address_catalog (
    id         TEXT PRIMARY KEY,
    version    INT,
    created_at TIMESTAMPTZ DEFAULT NOW(),
    doc        JSONB NOT NULL DEFAULT '{}'::jsonb
);
