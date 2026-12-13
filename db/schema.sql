-- Project Oracle schema. Idempotent: the bot runs this on every start.
-- Single-server bot, so there is no guild_id column.
-- Embeddings use pgvector (extension created by db/setup.sql). Dimension 384
-- matches the small local embedding models considered for Stage 3; change it
-- before any embeddings are stored if a different model is picked.

-- Key/value settings (retention policy, decay, maintenance flag, review channel, ...)
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- people

CREATE TABLE IF NOT EXISTS users (
    user_id     BIGINT PRIMARY KEY,
    first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen   TIMESTAMPTZ NOT NULL DEFAULT now(),
    left_at     TIMESTAMPTZ,
    notes_enc   BYTEA                -- facts the user explicitly told Oracle (encrypted)
);

-- Discord role -> server-wide level (1 helper, 3 moderator, 4 admin)
CREATE TABLE IF NOT EXISTS role_levels (
    role_id     BIGINT PRIMARY KEY,
    level       SMALLINT NOT NULL CHECK (level IN (1, 3, 4))
);

-- Oracle <-> user rapport, plus opt-outs
CREATE TABLE IF NOT EXISTS user_rapport (
    user_id          BIGINT PRIMARY KEY,
    score            REAL NOT NULL DEFAULT 0,
    roast_opt_out    BOOLEAN NOT NULL DEFAULT false,
    banter_opt_out   BOOLEAN NOT NULL DEFAULT false,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS first_interaction TIMESTAMPTZ;
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS last_interaction  TIMESTAMPTZ;
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS gained_today      REAL NOT NULL DEFAULT 0;
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS gain_day          DATE;
-- Manual tier set by /dev rapport set (NULL = computed from score)
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS tier_override     TEXT
    CHECK (tier_override IN ('stranger', 'acquaintance', 'regular', 'friend'));

-- People Oracle should recognise specially (set by owner/developer).
-- Developer and owner are recognised automatically from IDs and need no row.
CREATE TABLE IF NOT EXISTS special_users (
    user_id     BIGINT PRIMARY KEY,
    title       TEXT NOT NULL CHECK (length(title) <= 40),
    note        TEXT CHECK (length(note) <= 300),   -- persona guidance, e.g. "the server's art lead; hype their work"
    set_by      BIGINT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Pair statistics only, never message text. user_low < user_high;
-- "lh" = low -> high direction, "hl" = high -> low.
CREATE TABLE IF NOT EXISTS relationships (
    user_low        BIGINT NOT NULL,
    user_high       BIGINT NOT NULL,
    msgs_lh         INTEGER NOT NULL DEFAULT 0,
    msgs_hl         INTEGER NOT NULL DEFAULT 0,
    positive_lh     INTEGER NOT NULL DEFAULT 0,   -- positive reactions low gave high
    positive_hl     INTEGER NOT NULL DEFAULT 0,
    conflict_events INTEGER NOT NULL DEFAULT 0,
    affinity        REAL NOT NULL DEFAULT 0,
    conflict        REAL NOT NULL DEFAULT 0,
    first_seen      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_low, user_high),
    CHECK (user_low < user_high)
);
CREATE INDEX IF NOT EXISTS relationships_high_idx ON relationships (user_high);
CREATE INDEX IF NOT EXISTS relationships_last_seen_idx ON relationships (last_seen);

-- --------------------------------------------------------------- channels

CREATE TABLE IF NOT EXISTS channel_profiles (
    channel_id        BIGINT PRIMARY KEY,
    auto_mode         TEXT NOT NULL DEFAULT 'auto' CHECK (auto_mode IN ('auto', 'suggest', 'off')),
    strictness        SMALLINT NOT NULL DEFAULT 2 CHECK (strictness BETWEEN 1 AND 3),
    banter_tolerance  SMALLINT NOT NULL DEFAULT 2 CHECK (banter_tolerance BETWEEN 1 AND 3),
    oracle_chat       BOOLEAN NOT NULL DEFAULT true,
    oracle_troll      BOOLEAN NOT NULL DEFAULT true,
    report_channel_id BIGINT,          -- NULL = default review channel
    report_role_id    BIGINT,          -- role pinged once per new case
    takeover_until    TIMESTAMPTZ      -- human takeover: bot stands down until then
);

-- Channel-scoped roles (stewards, level 2)
CREATE TABLE IF NOT EXISTS channel_role_levels (
    channel_id  BIGINT NOT NULL,
    role_id     BIGINT NOT NULL,
    level       SMALLINT NOT NULL DEFAULT 2 CHECK (level = 2),
    PRIMARY KEY (channel_id, role_id)
);

-- ------------------------------------------------------------- moderation

-- Bot flags and human reports are both cases.
CREATE TABLE IF NOT EXISTS cases (
    case_id      BIGSERIAL PRIMARY KEY,
    source       TEXT NOT NULL CHECK (source IN ('auto', 'report')),
    channel_id   BIGINT NOT NULL,
    message_id   BIGINT,
    author_id    BIGINT NOT NULL,       -- whose behaviour is in question
    victim_id    BIGINT,
    reporter_id  BIGINT,
    status       TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'claimed', 'resolved')),
    claimed_by   BIGINT,
    priority     SMALLINT NOT NULL DEFAULT 1,
    verdict      JSONB,                 -- judge output minus free text (no message content)
    outcome      TEXT,
    legal_hold   BOOLEAN NOT NULL DEFAULT false,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS cases_author_idx ON cases (author_id);
CREATE INDEX IF NOT EXISTS cases_open_idx ON cases (status) WHERE status <> 'resolved';

-- Offense metadata (no text). Drives decay / the action ladder.
CREATE TABLE IF NOT EXISTS offenses (
    offense_id  BIGSERIAL PRIMARY KEY,
    case_id     BIGINT REFERENCES cases (case_id) ON DELETE SET NULL,
    user_id     BIGINT NOT NULL,
    category    TEXT NOT NULL,
    severity    SMALLINT NOT NULL CHECK (severity BETWEEN 1 AND 3),  -- 1 minor, 2 moderate, 3 severe
    hard_line   BOOLEAN NOT NULL DEFAULT false,
    action      TEXT NOT NULL,          -- none / warn / timeout / kick / ban ...
    ban_active  BOOLEAN NOT NULL DEFAULT false,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS offenses_user_idx ON offenses (user_id, created_at);

-- Lifetime counters that old offense rows are folded into before deletion.
CREATE TABLE IF NOT EXISTS user_offense_totals (
    user_id   BIGINT PRIMARY KEY,
    minor     INTEGER NOT NULL DEFAULT 0,
    moderate  INTEGER NOT NULL DEFAULT 0,
    severe    INTEGER NOT NULL DEFAULT 0
);

-- Encrypted evidence. purge_after NULL = keep while a ban stands.
CREATE TABLE IF NOT EXISTS flagged_content (
    content_id        BIGSERIAL PRIMARY KEY,
    case_id           BIGINT NOT NULL REFERENCES cases (case_id) ON DELETE CASCADE,
    message_id        BIGINT,
    content_enc       BYTEA NOT NULL,
    rationale_enc     BYTEA,
    outcome_tier      TEXT NOT NULL DEFAULT 'pending'
                      CHECK (outcome_tier IN ('pending', 'false_positive', 'minor', 'moderate', 'severe', 'ban')),
    purge_after       TIMESTAMPTZ,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS flagged_content_purge_idx ON flagged_content (purge_after);

-- Audit trail of every bot and human action. actor_id 0 = Oracle.
CREATE TABLE IF NOT EXISTS case_events (
    event_id    BIGSERIAL PRIMARY KEY,
    case_id     BIGINT REFERENCES cases (case_id) ON DELETE CASCADE,
    actor_id    BIGINT NOT NULL,
    action      TEXT NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS case_events_created_idx ON case_events (created_at);

CREATE TABLE IF NOT EXISTS reporter_trust (
    user_id           BIGINT PRIMARY KEY,
    reports_filed     INTEGER NOT NULL DEFAULT 0,
    reports_upheld    INTEGER NOT NULL DEFAULT 0,
    reports_rejected  INTEGER NOT NULL DEFAULT 0,
    last_report_at    TIMESTAMPTZ
);

-- Curated examples for similarity matching (not linked to any user).
CREATE TABLE IF NOT EXISTS flag_patterns (
    pattern_id  BIGSERIAL PRIMARY KEY,
    category    TEXT NOT NULL,
    severity    SMALLINT NOT NULL CHECK (severity BETWEEN 1 AND 3),
    hard_line   BOOLEAN NOT NULL DEFAULT false,
    example     TEXT NOT NULL,
    embedding   vector(384),
    created_by  BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ------------------------------------------------------ knowledge / media

CREATE TABLE IF NOT EXISTS rules (
    rule_no   SMALLINT PRIMARY KEY,
    title     TEXT NOT NULL,
    body      TEXT NOT NULL,
    wording   JSONB NOT NULL DEFAULT '{}'::jsonb   -- alternative explanations (short, example, strict ...)
);

CREATE TABLE IF NOT EXISTS faq (
    faq_id         BIGSERIAL PRIMARY KEY,
    question_norm  TEXT NOT NULL,     -- mentions/names stripped
    answer         TEXT NOT NULL,
    embedding      vector(384),
    hits           INTEGER NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_hit_at    TIMESTAMPTZ
);

-- Stage 5: image library details (storage is manual: /img store, /img unstore)
ALTER TABLE images ADD COLUMN IF NOT EXISTS hits INTEGER NOT NULL DEFAULT 0;
ALTER TABLE images ADD COLUMN IF NOT EXISTS last_used_at TIMESTAMPTZ;
ALTER TABLE images ADD COLUMN IF NOT EXISTS size_bytes INTEGER;
ALTER TABLE images ADD COLUMN IF NOT EXISTS content_type TEXT;
ALTER TABLE images ADD COLUMN IF NOT EXISTS broken BOOLEAN NOT NULL DEFAULT false;  -- reference's source is gone

-- Long-term memory for priority members (developer, owner, admins): short encrypted notes
-- summarised from finished conversations with Oracle. Never raw messages.
CREATE TABLE IF NOT EXISTS memories (
    memory_id     BIGSERIAL PRIMARY KEY,
    user_id       BIGINT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('fact', 'topic', 'joke', 'summary')),
    note_enc      BYTEA NOT NULL,
    embedding     vector(384),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at  TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS memories_user_idx ON memories (user_id, created_at);
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS memory_opt_out BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE user_rapport ADD COLUMN IF NOT EXISTS memory_notice_sent BOOLEAN NOT NULL DEFAULT false;

-- Stage 4: rule retrieval + curated/candidate FAQ
ALTER TABLE rules ADD COLUMN IF NOT EXISTS embedding vector(384);
ALTER TABLE faq ADD COLUMN IF NOT EXISTS answer_styled TEXT;           -- the answer in Oracle's voice
ALTER TABLE faq ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'approved';
ALTER TABLE faq ADD COLUMN IF NOT EXISTS created_by BIGINT;
DO $$ BEGIN
    ALTER TABLE faq ADD CONSTRAINT faq_status_check CHECK (status IN ('approved', 'candidate'));
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- Migrate databases created before pgvector (REAL[] columns) to vector(384).
DO $$
DECLARE t TEXT;
BEGIN
    FOREACH t IN ARRAY ARRAY['flag_patterns', 'faq'] LOOP
        IF EXISTS (SELECT 1 FROM information_schema.columns
                   WHERE table_name = t AND column_name = 'embedding' AND data_type = 'ARRAY') THEN
            EXECUTE format('ALTER TABLE %I ALTER COLUMN embedding TYPE vector(384) USING embedding::vector(384)', t);
        END IF;
    END LOOP;
END $$;

-- Cosine-distance indexes for similarity search.
CREATE INDEX IF NOT EXISTS flag_patterns_embedding_idx ON flag_patterns USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS faq_embedding_idx ON faq USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS images (
    image_id    BIGSERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    tags        TEXT[] NOT NULL DEFAULT '{}',
    kind        TEXT NOT NULL CHECK (kind IN ('stored', 'reference')),
    file_path   TEXT,                 -- kind = stored
    channel_id  BIGINT,               -- kind = reference: re-fetch a fresh URL
    message_id  BIGINT,
    created_by  BIGINT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((kind = 'stored' AND file_path IS NOT NULL)
        OR (kind = 'reference' AND channel_id IS NOT NULL AND message_id IS NOT NULL))
);
