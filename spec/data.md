# Data: Inbox (SMA-158; website chats SMA-174)

> **Naming.** The tables keep their `wa_` prefix for history; they now hold every channel (WhatsApp and website
> chats). A `channel` column tells them apart. Renaming them would be a risky migration on the shared database for no
> gain.

Only the entities this capability adds or touches. The rest of the database is unchanged (see `core/schema.py`).
All new tables are created idempotently by `inbox/schema.py::ensure_inbox_tables` (one step of the schema bootstrap,
the same `CREATE ... IF NOT EXISTS` / `ADD COLUMN IF NOT EXISTS` style as `core/schema.py`). Timestamps are
`TIMESTAMPTZ`. Every `updated_at` is written with `clock_timestamp()` (not `NOW()`), because the incremental fetch
(api.md, "Freshness") orders by it.

> **Assumed (PR #119 is in main):** `whatsapp_connections.waba_id`, the `whatsapp_outbound` table,
> `whatsapp/outreach.py`, `repository.update_outbound_status` and the `"status"` events of
> `whatsapp.service.iter_events` exist exactly as on branch `feature/wa-template-outreach`.

## wa_conversations: one row per chat (a WhatsApp number + customer, or a website chat session)

| Column | Type | Notes |
|---|---|---|
| id | BIGSERIAL PK | The conversation id used in URLs and the API. |
| channel | TEXT NOT NULL DEFAULT 'whatsapp' | `whatsapp` or `web` (CHECK, added `NOT VALID`: new rows are checked, old rows are not scanned). |
| session_id | TEXT UNIQUE NOT NULL | WhatsApp: `whatsapp.service.session_id_for(phone_number_id, wa_id)`. Web: the widget's chat session id (a UUID the visitor's browser made). Either way the same id as `chat_info.session_id` and the bot's history (`chat_table.session_id`, a UUID). |
| connection_id | TEXT NULL | `whatsapp_connections.id`. No foreign key (as `whatsapp_outbound`). NULL for web chats. |
| phone_number_id | TEXT NULL | The business number's Meta id. NULL for web chats. |
| wa_id | TEXT NULL | The customer's number, digits only, as Meta sends it. NULL for web chats. |
| tenant_id | INT NULL | Owner of `domain_key` (first `domains` row of the key, as `tenancy.repository.domain_key_tenant`). NULL: no tenant owns the key (admins only see it). Kept in sync, see "Tenant sync". |
| domain_key | TEXT NOT NULL | The site: the connection's domain key (WhatsApp) or the domain key of the page the widget runs on (web). |
| contact_name | TEXT NULL | WhatsApp: profile name from the latest inbound webhook. Web: `chat_info.contact_name` once lead capture learns it (copied on every recorded exchange). NULL: unknown. |
| mode | TEXT NOT NULL DEFAULT 'bot' | CHECK `mode IN ('bot','human')`. |
| mode_version | INT NOT NULL DEFAULT 0 | +1 on every mode change. The bot's send guard compares it (architecture.md, "Bot gate"). |
| mode_changed_at | TIMESTAMPTZ NULL | |
| mode_changed_by | INT NULL | `users.id` of who took over or handed back; NULL when the system paused the bot (bot loop). |
| handoff_requested_at | TIMESTAMPTZ NULL | Set when the customer asked for a person; cleared by a takeover, a hand back or any human send. |
| handoff_reminder_sent_at | TIMESTAMPTZ NULL | When the one "still waiting for a person" reminder of the current request was claimed (capabilities/person-request.md). NULL until then; set back to NULL when a new request sets `handoff_requested_at`. Added with `ADD COLUMN IF NOT EXISTS`, with the partial index `idx_wac_handoff_reminder (handoff_requested_at) WHERE handoff_requested_at IS NOT NULL AND handoff_reminder_sent_at IS NULL AND mode = 'bot'`. |
| suspected_bot_at | TIMESTAMPTZ NULL | Set when the system paused the bot because the chat looks automated (capabilities/bot-loop.md); cleared by a takeover, a hand back or any human send. Added with `ADD COLUMN IF NOT EXISTS`. |
| needs_reply | BOOLEAN NOT NULL DEFAULT FALSE | Maintained by every write, rule below. |
| archived_at, archived_by | TIMESTAMPTZ NULL, INT NULL | Archived (SMA-174 phase 1b): hidden from the default list and its counts, shown by the Archived view. `archived_by` is the `users.id`. A new customer or visitor message clears both (event line "Un-archived: new message"). |
| deleted_at, deleted_by | TIMESTAMPTZ NULL, INT NULL | Soft delete: hidden everywhere (list, `changes`, open, Leads), rows kept. No restore in the app: an admin clears the column. A new WhatsApp message in a deleted chat is still recorded and the bot still answers as before; the chat stays deleted. |
| last_inbound_at | TIMESTAMPTZ NULL | The customer's latest message: the 24-hour window closes at `last_inbound_at + 24h` (WhatsApp only; web chats have no window). |
| last_message_at | TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() | Latest customer, bot or human message (events do not count). List order. |
| last_message_preview | TEXT NULL | First 120 characters of that message (media: `[Photo]`, `[Document] name.pdf`, ...; template: the rendered text). |
| last_message_sender | TEXT NULL | `customer`, `bot`, `human` or `system`. |
| last_message_sender_name | TEXT NULL | The person's `sender_name` when `last_message_sender = 'human'`, else NULL. |
| last_outbound_failed | BOOLEAN NOT NULL DEFAULT FALSE | The latest bot/human message failed (Meta refused it or a `failed` status arrived). |
| live_since | TIMESTAMPTZ NULL | First write by the inbox code (`COALESCE(live_since, clock_timestamp())` on every write). Backfill boundary. |
| created_at | TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() | |
| updated_at | TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() | Every change. |

Constraints and indexes:

- `UNIQUE (phone_number_id, wa_id)` (NULLs never collide, so web rows are unaffected)
- `CHECK (channel <> 'whatsapp' OR (connection_id IS NOT NULL AND phone_number_id IS NOT NULL AND wa_id IS NOT NULL))`
  (`wa_conversations_whatsapp_keys_check`, `NOT VALID`; every existing row satisfies it)
- `idx_wac_channel_recent (channel, last_message_at DESC, id DESC)` and `idx_wac_tenant_channel_recent (tenant_id,
  channel, last_message_at DESC, id DESC)` (the channel filter)
- `idx_wac_tenant_recent (tenant_id, last_message_at DESC, id DESC)`
- `idx_wac_recent (last_message_at DESC, id DESC)` (admin "all tenants")
- `idx_wac_tenant_needs_reply (tenant_id, last_message_at DESC, id DESC) WHERE needs_reply`
- `idx_wac_needs_reply (last_message_at DESC, id DESC) WHERE needs_reply`
- `idx_wac_active_recent (last_message_at DESC, id DESC) WHERE deleted_at IS NULL AND archived_at IS NULL` and
  `idx_wac_tenant_active_recent (tenant_id, ...)` (the default list), `idx_wac_tenant_archived_recent (tenant_id,
  last_message_at DESC, id DESC) WHERE archived_at IS NOT NULL AND deleted_at IS NULL` (the Archived view). The list
  queries always filter `deleted_at IS NULL` and `archived_at IS [NOT] NULL`, so these partial indexes serve them.
- `idx_wac_connection_recent (connection_id, last_message_at DESC, id DESC)`
- `idx_wac_domain_recent (domain_key, last_message_at DESC, id DESC)`
- `idx_wac_tenant_updated (tenant_id, updated_at)` and `idx_wac_updated (updated_at)` (incremental fetch)
- Search, only when the `pg_trgm` extension exists: `idx_wac_name_trgm` GIN `(lower(contact_name) gin_trgm_ops)` and
  `idx_wac_waid_trgm` GIN `(wa_id gin_trgm_ops)`. The bootstrap tries `CREATE EXTENSION IF NOT EXISTS pg_trgm` inside a
  `DO` block that catches `insufficient_privilege`, `feature_not_supported` and `undefined_file`, then creates the two
  indexes only `IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')`. The search query is the same either
  way.

**needs_reply rule** (the only definition; every UPDATE of a conversation sets it with this expression, evaluated on
the new values):

```
needs_reply = (mode = 'human' AND last_message_sender = 'customer') OR handoff_requested_at IS NOT NULL
              OR suspected_bot_at IS NOT NULL
```

**Tenant sync.** `tenant_id` is denormalized for indexed, tenant-scoped lists. Two writes keep it right:
`tenancy.repository.move_domain(key, tenant_id)` also runs `UPDATE wa_conversations SET tenant_id = %s, updated_at =
clock_timestamp() WHERE domain_key = %s`; `whatsapp.repository.update_credentials(...)` with a new `domain_key` also
runs `UPDATE wa_conversations SET domain_key = %s, tenant_id = (owner of the new key), updated_at = clock_timestamp()
WHERE connection_id = %s`. Both in the same transaction as their existing statement.

**Migration (additive, idempotent, cheap).** `ADD COLUMN IF NOT EXISTS channel ... DEFAULT 'whatsapp'` (a constant
default: no table rewrite), `DROP NOT NULL` on the three WhatsApp keys (only when `wa_id` is still `NOT NULL`, so a
later start takes no lock), the two checks added `NOT VALID` when missing, and the two indexes. One advisory lock keeps
two instances starting together from racing.

**Organising columns (phase 1b).** Four `ADD COLUMN IF NOT EXISTS` (nullable, no default: no table rewrite) and the three
partial indexes above. Archive, restore and delete write `archived_*` / `deleted_*`, bump `updated_at` (so `changes`
reports the row, with `matches` false once it left the view) and add an event line to `wa_messages` (event `archived`,
`restored`, `deleted`; `unarchived` for the automatic one). Bulk does it for up to 100 ids in one transaction.

**Web conversations.** Created by `record_web_message` (`POST /chat`; `record_web_exchange` is the one-step form used for seeding, see architecture.md "Web chats in the inbox") or by
the web backfill. Mode, `mode_version`, `needs_reply` and the other fields follow the same rules as WhatsApp chats (a person can take a web
chat over). A web bot message and a person's web reply are stored with `status = 'sent'` (nothing is sent to Meta). `live_since` of a web chat created live is the moment its first request started: the
bot history older than that (the greeting, earlier messages from before the inbox) is imported, the exchange the
engine stored for the same request is not.

## wa_messages: the thread (every customer, bot and human message, and the mode-change lines)

| Column | Type | Notes |
|---|---|---|
| id | BIGSERIAL PK | Thread order and the "older messages" cursor. |
| conversation_id | BIGINT NOT NULL REFERENCES wa_conversations(id) ON DELETE CASCADE | |
| direction | TEXT NOT NULL | CHECK `IN ('in','out','event')`. |
| sender | TEXT NOT NULL | CHECK `IN ('customer','bot','human','system')`. `system`: event lines and sends from the PR #119 test panel. |
| sender_user_id | INT NULL | `users.id` for `human` messages and events caused by a person. |
| sender_name | TEXT NULL | Snapshot at write time: `users.display_name`, else `users.email`. |
| kind | TEXT NOT NULL | `text`, `template`, `image`, `document`, `audio`, `video`, `sticker`, `location`, `contacts`, `unsupported`, `event`. |
| body | TEXT NULL | Text, rendered template text, media caption, or the event line ("Asha took over"). |
| event | TEXT NULL | `takeover`, `handback`, `person_requested`, `bot_loop` (the system paused the bot: no `sender_user_id`), `chat_started` (phase 2: "<name> started this chat") (only on `direction = 'event'`). |
| template_name | TEXT NULL | Phase 2. |
| template_language | TEXT NULL | Phase 2. |
| wa_message_id | TEXT NULL | Meta's `wamid`. |
| status | TEXT NULL | `in`: `received`. `out`: `pending`, `accepted`, `sent`, `delivered`, `read`, `failed`. NULL: imported history, delivery unknown. |
| error | TEXT NULL | Meta's error text (max 500 chars), token replaced by `[token]`. |
| error_code | INT NULL | Meta's error code (e.g. 131047: outside the 24-hour window). |
| legacy_history_id | BIGINT NULL | `chat_table.id` this row was imported from (backfill only). |
| created_at | TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() | |
| updated_at | TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp() | Every change (status updates included). |

Phase 3 adds (via `ADD COLUMN IF NOT EXISTS` in `inbox/schema.py`): `media_id TEXT` (Meta media id), `media_mime
TEXT`, `media_filename TEXT`, `media_size BIGINT`, `media_object TEXT` (storage key), `media_status TEXT` (`pending`,
`stored`, `failed`, `too_large`).

Indexes:

- `idx_wam_thread (conversation_id, id DESC)`
- `idx_wam_changed (conversation_id, updated_at)`
- `UNIQUE idx_wam_wamid (wa_message_id) WHERE wa_message_id IS NOT NULL` (status updates; redelivered inbound)
- `UNIQUE idx_wam_legacy (legacy_history_id) WHERE legacy_history_id IS NOT NULL` (backfill idempotence)

**Status rank** (same as PR #119's `_STATUS_RANK`): `pending 0 < accepted 1 < sent 2 < delivered 3 < read 4`;
`failed` always wins; a status never moves backwards.

## wa_participants: who has worked a chat ("Mine")

| Column | Type | Notes |
|---|---|---|
| conversation_id | BIGINT NOT NULL REFERENCES wa_conversations(id) ON DELETE CASCADE | |
| user_id | INT NOT NULL | `users.id` |
| last_action_at | TIMESTAMPTZ NOT NULL | Latest takeover, hand back or send by this user. |

`PRIMARY KEY (conversation_id, user_id)`, `idx_wap_user (user_id, last_action_at DESC)`.
A user becomes a participant on take over, hand back, or any send. There is no owner: every user who may see a chat
may reply (shared inbox).

## inbox_backfill_state: high-water marks of the history import

One row, `id = 1`: `last_chat_info_id BIGINT NOT NULL DEFAULT 0`, `last_history_id BIGINT NOT NULL DEFAULT 0`,
`last_web_chat_info_id BIGINT NOT NULL DEFAULT 0` (the website chats' own mark, SMA-174), `updated_at TIMESTAMPTZ`.
See architecture.md, "Backfill".

## Changed existing tables

- `users.display_name TEXT NULL` (added in `inbox/schema.py`): the Zer0 `name` claim, set on every Zer0 sign-in.
  Shown as the sender of human messages and in event lines.
- `alert_throttle`: new keys `inbox-person:<conversation_id>` (30 min) and `inbox-waiting:<conversation_id>` (15 min). The reminder uses no key (`handoff_reminder_sent_at`).
- `chat_table` (the bot's memory, LangChain): unchanged schema. Human and template sends are added as AI messages
  with `additional_kwargs = {"chatbot0_sender": "human", "user_id": <id>}` (human) or `{"chatbot0_sender":
  "template"}`, so the bot has the context after a hand back.

- `chat_info` (SMA-245, added in `core/schema.py`): `summary_checked_at TIMESTAMPTZ NULL` (the last message the summary
  run looked at and skipped; the find query compares against the later of this and `summary_generated_at`),
  `summary_update TEXT NULL` (the one-line update of the latest summary, NULL for a first summary or a plain one) and
  `summary_update_at TIMESTAMPTZ NULL`. The leads list returns `summary_update` and `summary_update_at`.

- `chat_info` (Overview, PR B, `core/schema.py::_ensure_enquiry_columns`): `is_enquiry BOOLEAN NULL` (NULL = not decided),
  `enquiry_source TEXT` (`ai` | `contact` | `manual`), `enquiry_state TEXT DEFAULT 'open'` (`open` | `closed` |
  `archived`), `state_source TEXT` (`ai` | `manual` | `rule`), `action_needed TEXT` (at most 120 characters, empty =
  none), `action_at TIMESTAMPTZ`, `classified_at TIMESTAMPTZ` (the AI has looked), `deleted_at TIMESTAMPTZ` and
  `deleted_by INT` (soft delete; the row and its chat stay). `remarks` is the enquiry's one notes field.
  Indexes: `(domain, enquiry_state)` where not deleted, `(created_at DESC)` where `classified_at IS NULL`, `(domain)`
  where an action is set. One-time data migration `2026-12-17-enquiries-from-status-and-contact` (see
  [capabilities/enquiries.md](capabilities/enquiries.md)).
- `enquiry_events` (new): `id BIGSERIAL`, `session_id TEXT`, `kind TEXT`, `from_value TEXT`, `to_value TEXT`,
  `user_id INT NULL` (NULL = the AI or a rule), `created_at TIMESTAMPTZ`; index `(session_id, id DESC)`.

## Lifecycle

1. **Created** by the first inbound message of a sender (`record_inbound`), by a human-started chat (phase 2), by a
   PR #119 test-panel template send (phase 2), or by the backfill. Starts in `bot` mode, except a chat a person starts
   from the inbox (`human`).
2. **bot -> human**: the "Take over" button, the first keystroke in the reply box, or any human send.
3. **human -> bot**: only "Hand back to bot". Nothing else ever returns a chat to the bot.
4. Conversations and messages are never deleted by this capability.
5. A **web chat** is created by the visitor's first message that the bot answers (or the busy / limit line), or by the
   web backfill. Its messages are the visitor's text (`in`/`customer`/`received`) and the bot's (`out`/`bot`/`sent`,
   including the busy and trial/plan-limit lines the visitor saw).
