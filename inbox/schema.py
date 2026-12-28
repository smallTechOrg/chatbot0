"""
Tables of the inbox, WhatsApp and web (conversations, messages, participants, backfill state) and the
users.display_name column. Idempotent, in the same style as core/schema.py: safe on every start.
"""

import logging

logger = logging.getLogger(__name__)

# The search indexes need pg_trgm. Cloud SQL may refuse CREATE EXTENSION for the app user: then search still
# works (the query is the same), only unindexed.
_TRIGRAM_EXTENSION = """
DO $$
BEGIN
    BEGIN
        CREATE EXTENSION IF NOT EXISTS pg_trgm;
    EXCEPTION WHEN insufficient_privilege OR feature_not_supported OR undefined_file THEN
        RAISE NOTICE 'pg_trgm is not available: inbox search stays unindexed';
    END;
END $$;
"""

_TRIGRAM_INDEXES = """
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm') THEN
        CREATE INDEX IF NOT EXISTS idx_wac_name_trgm ON wa_conversations USING gin (lower(contact_name) gin_trgm_ops);
        CREATE INDEX IF NOT EXISTS idx_wac_waid_trgm ON wa_conversations USING gin (wa_id gin_trgm_ops);
    END IF;
END $$;
"""

_TABLES = """
CREATE TABLE IF NOT EXISTS wa_conversations (
    id BIGSERIAL PRIMARY KEY,
    session_id TEXT UNIQUE NOT NULL,
    connection_id TEXT NOT NULL,
    phone_number_id TEXT NOT NULL,
    wa_id TEXT NOT NULL,
    tenant_id INT,
    domain_key TEXT NOT NULL,
    contact_name TEXT,
    mode TEXT NOT NULL DEFAULT 'bot' CHECK (mode IN ('bot', 'human')),
    mode_version INT NOT NULL DEFAULT 0,
    mode_changed_at TIMESTAMPTZ,
    mode_changed_by INT,
    handoff_requested_at TIMESTAMPTZ,
    needs_reply BOOLEAN NOT NULL DEFAULT FALSE,
    last_inbound_at TIMESTAMPTZ,
    last_message_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    last_message_preview TEXT,
    last_message_sender TEXT,
    last_message_sender_name TEXT,
    last_outbound_failed BOOLEAN NOT NULL DEFAULT FALSE,
    live_since TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (phone_number_id, wa_id)
);
CREATE INDEX IF NOT EXISTS idx_wac_tenant_recent ON wa_conversations (tenant_id, last_message_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_wac_recent ON wa_conversations (last_message_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_wac_tenant_needs_reply
    ON wa_conversations (tenant_id, last_message_at DESC, id DESC) WHERE needs_reply;
CREATE INDEX IF NOT EXISTS idx_wac_needs_reply ON wa_conversations (last_message_at DESC, id DESC) WHERE needs_reply;
CREATE INDEX IF NOT EXISTS idx_wac_connection_recent ON wa_conversations (connection_id, last_message_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_wac_domain_recent ON wa_conversations (domain_key, last_message_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_wac_tenant_updated ON wa_conversations (tenant_id, updated_at);
CREATE INDEX IF NOT EXISTS idx_wac_updated ON wa_conversations (updated_at);

CREATE TABLE IF NOT EXISTS wa_messages (
    id BIGSERIAL PRIMARY KEY,
    conversation_id BIGINT NOT NULL REFERENCES wa_conversations(id) ON DELETE CASCADE,
    direction TEXT NOT NULL CHECK (direction IN ('in', 'out', 'event')),
    sender TEXT NOT NULL CHECK (sender IN ('customer', 'bot', 'human', 'system')),
    sender_user_id INT,
    sender_name TEXT,
    kind TEXT NOT NULL,
    body TEXT,
    event TEXT,
    template_name TEXT,
    template_language TEXT,
    wa_message_id TEXT,
    status TEXT,
    error TEXT,
    error_code INT,
    legacy_history_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS idx_wam_thread ON wa_messages (conversation_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_wam_changed ON wa_messages (conversation_id, updated_at);
CREATE UNIQUE INDEX IF NOT EXISTS idx_wam_wamid ON wa_messages (wa_message_id) WHERE wa_message_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS idx_wam_legacy ON wa_messages (legacy_history_id) WHERE legacy_history_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS wa_participants (
    conversation_id BIGINT NOT NULL REFERENCES wa_conversations(id) ON DELETE CASCADE,
    user_id INT NOT NULL,
    last_action_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (conversation_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_wap_user ON wa_participants (user_id, last_action_at DESC);

CREATE TABLE IF NOT EXISTS inbox_backfill_state (
    id INT PRIMARY KEY CHECK (id = 1),
    last_chat_info_id BIGINT NOT NULL DEFAULT 0,
    last_history_id BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ
);
INSERT INTO inbox_backfill_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

-- Images and files (phase 3): what Meta sent or we sent, where our private copy is, and how saving went.
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_id TEXT;
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_mime TEXT;
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_filename TEXT;
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_size BIGINT;
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_object TEXT;
ALTER TABLE wa_messages ADD COLUMN IF NOT EXISTS media_status TEXT;

-- Bot-loop protection: when the system paused the bot because the chat looks automated.
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS suspected_bot_at TIMESTAMPTZ;

-- Every channel in one list (SMA-174): a web chat is a row with channel 'web' and no WhatsApp keys, keyed by its chat
-- session id (already UNIQUE). NOT NULL / CHECK changes are guarded, so a start after the first changes nothing.
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS channel TEXT NOT NULL DEFAULT 'whatsapp';
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'wa_conversations' AND column_name = 'wa_id' AND is_nullable = 'NO') THEN
        ALTER TABLE wa_conversations ALTER COLUMN connection_id DROP NOT NULL;
        ALTER TABLE wa_conversations ALTER COLUMN phone_number_id DROP NOT NULL;
        ALTER TABLE wa_conversations ALTER COLUMN wa_id DROP NOT NULL;
    END IF;
    -- NOT VALID: new rows are checked, the existing rows (all WhatsApp, all with their keys) are not scanned again.
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'wa_conversations_channel_check') THEN
        ALTER TABLE wa_conversations ADD CONSTRAINT wa_conversations_channel_check
            CHECK (channel IN ('whatsapp', 'web')) NOT VALID;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'wa_conversations_whatsapp_keys_check') THEN
        ALTER TABLE wa_conversations ADD CONSTRAINT wa_conversations_whatsapp_keys_check
            CHECK (channel <> 'whatsapp'
                   OR (connection_id IS NOT NULL AND phone_number_id IS NOT NULL AND wa_id IS NOT NULL)) NOT VALID;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_wac_channel_recent ON wa_conversations (channel, last_message_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_wac_tenant_channel_recent
    ON wa_conversations (tenant_id, channel, last_message_at DESC, id DESC);

-- The web backfill's own high-water mark (the WhatsApp one is last_chat_info_id).
ALTER TABLE inbox_backfill_state ADD COLUMN IF NOT EXISTS last_web_chat_info_id BIGINT NOT NULL DEFAULT 0;

-- Organising (SMA-174 phase 1b): archive hides a chat from the default list (a new customer message brings it back);
-- soft delete hides it everywhere and keeps the rows. The partial indexes serve the default list and the Archived view.
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ;
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS archived_by INT;
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS deleted_by INT;
CREATE INDEX IF NOT EXISTS idx_wac_active_recent ON wa_conversations (last_message_at DESC, id DESC)
    WHERE deleted_at IS NULL AND archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_wac_tenant_active_recent ON wa_conversations (tenant_id, last_message_at DESC, id DESC)
    WHERE deleted_at IS NULL AND archived_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_wac_tenant_archived_recent ON wa_conversations (tenant_id, last_message_at DESC, id DESC)
    WHERE archived_at IS NOT NULL AND deleted_at IS NULL;

-- Person requests (SMA-276): when the one "still waiting" Slack reminder of the current request was claimed. NULL while
-- unsent; handoff_requested_at is set again by a fresh request, which also sets this back to NULL. The partial index
-- holds only chats waiting for that reminder, so the minute check reads a handful of rows.
ALTER TABLE wa_conversations ADD COLUMN IF NOT EXISTS handoff_reminder_sent_at TIMESTAMPTZ;
CREATE INDEX IF NOT EXISTS idx_wac_handoff_reminder ON wa_conversations (handoff_requested_at)
    WHERE handoff_requested_at IS NOT NULL AND handoff_reminder_sent_at IS NULL AND mode = 'bot';

-- The Zer0 `name` claim, shown as the sender of human messages.
ALTER TABLE users ADD COLUMN IF NOT EXISTS display_name TEXT;
"""


def ensure_inbox_tables(sync_connection):
    """Create the inbox tables, indexes and users.display_name; try pg_trgm for the search indexes."""
    with sync_connection.cursor() as cur:
        # Two instances starting together would race on CREATE ... IF NOT EXISTS: one waits for the other.
        cur.execute("SELECT pg_advisory_xact_lock(hashtext('inbox_schema'))")
        cur.execute(_TABLES)
        cur.execute(_TRIGRAM_EXTENSION)
        cur.execute(_TRIGRAM_INDEXES)
    logger.info("Inbox tables created/verified successfully.")
