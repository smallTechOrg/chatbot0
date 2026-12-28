# Architecture: human takeover of WhatsApp chats (SMA-158)

Scope: the additions to the existing chatbot0 app (Flask, Postgres, Next.js static export served by Flask, Cloud
Run). Everything not named here stays as it is. Product behaviour: `capabilities/`; tables: `data.md`; HTTP:
`api.md`; screens: `ui.md`; the one AI addition: `agent.md`.

## System overview

```
Meta webhook ──POST /whatsapp/webhook/<id>──> whatsapp/service.py ──> inbox/repository.py (record, gate, status)
                                                │      │                    │
                                                │      ├─ chat/engine.draft_reply (router0)       Postgres:
                                                │      ├─ inbox/handoff.detect (router0)          wa_conversations
                                                │      └─ inbox/alerts (Slack)                    wa_messages
                                                └─ whatsapp/client (Graph API send)               wa_participants
Browser /dashboard/inbox/ ──poll /api/inbox/*──> api/inbox.py ──> inbox/service.py ──> inbox/repository.py
                                                                         └─ whatsapp/client (human send)
Website visitor ──POST /chat──> api/chat.py ──> inbox/web (record, bot loop, gate) ──> chat/engine (router0)
Widget (open) ──GET /chat/updates (3 s)──> api/chat.py ──> inbox/repository.web_updates (one read)
Startup ──> core/schema.py steps ──> inbox/schema.ensure_inbox_tables, inbox/backfill.import_legacy_whatsapp,
                                     inbox/backfill.import_legacy_web
```

The inbox keeps its **own** thread store (`wa_messages`): sender attribution, delivery status, events, media and
cursor pagination cannot live in LangChain's `chat_table`, which stays the bot's memory only.

## Components (new or changed)

| Component | Role |
|---|---|
| `inbox/schema.py` | `ensure_inbox_tables(sync_connection)`: tables, indexes, `pg_trgm` attempt, `users.display_name`. |
| `inbox/repository.py` | All SQL of the inbox (conversations, messages, participants, gate, statuses, lists). |
| `inbox/service.py` | Who may see/do what, takeover/hand back, human send, list/thread shaping, cursors. |
| `inbox/handoff.py` | AI: "does the customer ask for a person?" (agent.md). |
| `inbox/alerts.py` | Slack alerts with a link to the chat. |
| `inbox/backfill.py` | Imports existing WhatsApp conversations and their history; runs at every start, bounded. |
| `inbox/media_store.py` | Phase 3: private object storage (Cloud Storage; local folder for dev/tests). |
| `api/inbox.py` | Blueprint `/api/inbox`: HTTP only. |
| `whatsapp/service.py` | Webhook flow now records every message and goes through the bot gate. |
| `whatsapp/client.py` | Graph base URL from config (fake Graph in tests); phase 3 media calls. |
| `whatsapp/outreach.py` | Phase 2: template sends are recorded in the inbox thread. |
| `chat/engine.py` | New `draft_reply`: generate without writing history. `get_bot_response` (web) unchanged; its reply goes through the bot gate before it is shown. |
| `auth/staff.py`, `auth/repository.py` | Store the Zer0 `name` as `users.display_name`. |
| `frontend/src/app/dashboard/inbox/page.tsx` + `frontend/src/components/inbox/*` | The inbox screen. |

## Data flows

### 1. Inbound customer message (webhook, `whatsapp.service.handle_payload`)

Unchanged first: signature check, `mark_inbound`, `claim_message` (redelivery drop). Then for a text event:

1. `inbound = inbox_repo.record_inbound(conn, wa_id, name, wamid, "text", text)` — one transaction: upsert the
   conversation (`SELECT ... FOR UPDATE` on the row), insert the `in` message (`status = 'received'`), set
   `last_inbound_at`, `last_message_*`, `contact_name`, `live_since`, `needs_reply`; return mode and `mode_version`
   read under that lock. A conversation created here first imports the session's older `chat_table` history
   (see Backfill, step 5).
2. `get_session_history(session_id).add_user_message(text)` (both modes: the bot needs it after a hand back).
3. **Human mode:** `alerts.customer_waiting(conversation, text)`; stop. No LLM call, no send.
4. **Bot mode, loop check first:** one query on the chat's recent `wa_messages` (`inbox_repo.recent_for_loop`),
   judged by `inbox.bot_loop.check` (no LLM). On a loop: the fixed closing line goes through the gate (step 6),
   `inbox_repo.pause_for_bot_loop` switches to human mode with the system as actor, `alerts.bot_loop` posts once;
   stop (capabilities/bot-loop.md). Otherwise continue: `tenancy.block_reply(domain, session_id)` exactly as today; when blocked, the fixed reply goes
   through the gate (step 6) and nothing else happens. Otherwise `ensure_chat_info(...)` as today, then in parallel
   (`ThreadPoolExecutor(max_workers=2)`): `chat.engine.draft_reply(session_id, "sales", domain, text)` and
   `inbox.handoff.detect(text, context)` where `context` = the 4 messages before this one from `wa_messages`
   (`inbox_repo.recent_context(conversation_id, before_id, 4)`).
5. If `detect` says yes: `inbox_repo.flag_handoff(conversation_id)` (event line "Customer asked for a person"),
   `alerts.person_requested(conversation, text)` (@channel), and, when the chat had no open request, the draft is
   written again with `handoff.PERSON_REQUESTED_NOTE` (`draft_reply(..., note=..., capture_lead=False)`, on another
   thread with the connection released, bounded by `PERSON_REDRAFT_TIMEOUT_SECONDS`); on failure the bodies are
   `[handoff.HANDOFF_REPLY]`. A chat with an open request drafts with `PERSON_PENDING_NOTE` instead. Else bodies =
   `split_message(to_whatsapp(draft))`. `LLMUnavailable` -> `[BUSY_REPLY]`; other error -> `[FALLBACK_REPLY]`
   (as today). Website chats do the same in `api/chat.py` + `inbox/web.py` (`PersonCheck`, `person_requested_reply`,
   `flag_person_request`): the flag and alert come after the reply passed the bot gate, and the replaced draft in the chat
   memory is swapped with `chat.history.replace_last_ai_message`.
6. **Bot gate**, for each body in order: `msg_id = inbox_repo.claim_bot_message(conversation_id, mode_version,
   body)`; `None` -> stop sending, log `[INBOX] action=bot_suppressed`; else `send_text(...)` then
   `inbox_repo.mark_sent(msg_id, ...)`. Meta errors still go through `_record_failure` as today.
7. Only when at least one part was claimed and the bodies came from the LLM draft or `HANDOFF_REPLY`:
   `add_ai_message("\n\n".join(claimed parts))` to the bot's history. Busy/fallback/blocked texts are never stored
   (as today).

Media event (phase 1): `record_inbound(..., kind=<type>, body=caption or None)`; bot mode -> gate + `TEXT_ONLY_REPLY`
(as today); human mode -> `customer_waiting` only. Phase 3 adds the download (capabilities/media.md).

Status event: PR #119's `repository.update_outbound_status(...)` and then `inbox_repo.apply_status(wamid, status,
error, code)`.

### 2. Bot gate (the "never talk over a human" guarantee)

`claim_bot_message` runs in one transaction: `SELECT mode, mode_version FROM wa_conversations WHERE id = %s FOR
UPDATE`; when `mode <> 'bot'` or `mode_version <> %s` it returns `None`; otherwise it inserts the `out`/`bot`
message with `status = 'pending'`, updates `last_message_*` and `needs_reply`, and returns the id. Takeover
(`set_mode`) and the human claim lock the same row. The row lock serializes them, so:

- takeover commits first -> every later bot part is suppressed (including a reply the LLM was still generating,
  and the remaining parts of a split reply);
- a bot part was claimed first -> it was already committed to be sent before the takeover and appears **above** the
  takeover line in the thread;
- a message that arrives during the switch reads the mode under the same lock in `record_inbound`;
- a takeover followed by a quick hand back still suppresses the old in-flight reply (`mode_version` changed).

No database connection is held during the LLM, Graph or Slack calls (the pool rule in DEPLOYMENT.md).

### 3. Human actions (`inbox/service.py`)

- **Take over** (`POST .../takeover`, reason `button` or `typing`): `set_mode(id, "human", user, reason)` — lock,
  `mode_version + 1`, `mode_changed_*`, clear `handoff_requested_at`, insert event "<name> took over", upsert
  participant. Idempotent: already human -> no new line, 200.
- **Hand back** (`POST .../handback`): `set_mode(id, "bot", ...)` — event "<name> handed the chat back to the bot",
  clears `handoff_requested_at`. Hand back does not make the bot answer; it answers the next customer message.
- **Send text** (`POST .../messages`): check the 24-hour window (refuse with `window_closed` when `now >=
  last_inbound_at + 24h - 60s` or `last_inbound_at` is NULL); `claim_human_message(id, user, "text", text)` — one
  transaction: lock, take over first when in bot mode (event, `mode_version + 1`), insert `out`/`human`/`pending`,
  upsert participant, clear `handoff_requested_at`; then `whatsapp.client.send_text` with the connection's
  credentials; `mark_sent`; token errors -> `whatsapp.repository.mark_error(..., needs_attention=True)`; on success
  add to the bot history as an AI message tagged `chatbot0_sender: human`. A Meta refusal is **not** an HTTP error:
  the message is stored `failed` with error and code and shown in red.

### 4. Freshness (polling, incremental, replaceable)

The browser polls: the list every 4 s, the open thread every 3 s, paused while the tab is hidden, backing off to
30 s on errors (`frontend/src/hooks/usePoll.ts`). Every list/thread response carries `since`, an opaque cursor
(base64url of the database time of the query). A `changes` call returns rows with `updated_at > since - 15 s`
(the overlap covers transactions that committed after a later one; clients merge by `id`, so repeats are
harmless). Replacing polling later (SSE) only replaces `usePoll` and the two `changes` endpoints' transport.

### 5. Backfill (`inbox/backfill.import_legacy_whatsapp`, every start, bounded)

Runs as a schema-bootstrap step after `ensure_inbox_tables`, holding `pg_advisory_xact_lock(hashtext('inbox_backfill'))`
and `SET LOCAL statement_timeout = '300s'`:

1. Conversations: `chat_info` rows with `channel = 'whatsapp'` and `id > last_chat_info_id`, without a
   `wa_conversations` row. For each, `digits = re.sub(r"\D", "", mobile or "")`; for each connection, if
   `session_id_for(conn.phone_number_id, digits) == session_id` it is that sender: insert the conversation (mode
   `bot`, `contact_name` from `chat_info.contact_name`, tenant from the domain key). Otherwise (the lead's mobile
   was overwritten by lead capture, often a 10-digit national number) the country code is tried: when `digits` is
   exactly 10 long and a connection's `display_number` has 11-13 digits, its leading digits (all but the last 10)
   are the country calling code and `code + digits` is tried as the sender. It is accepted only when exactly one
   connection yields this session id (never a guess); the conversation's `wa_id` is then the prefixed number. No
   match: count as `unmatched`, skip (step 5 below still imports its history if the sender writes later).
2. Messages: one set-based `INSERT INTO wa_messages ... SELECT` from `chat_table` rows with `id > last_history_id`
   joined to `wa_conversations` on `h.session_id = c.session_id::uuid` and `(c.live_since IS NULL OR h.created_at <
   c.live_since)`: `human` -> `in`/`customer`/`received`, else `out`/`bot`/status NULL (`chatbot0_sender` human or
   template rows are skipped — the inbox wrote those itself); `legacy_history_id = h.id`, `created_at = updated_at
   = h.created_at`; `ON CONFLICT (legacy_history_id) WHERE legacy_history_id IS NOT NULL DO NOTHING`.
3. Recompute `last_message_*`, `last_inbound_at`, `needs_reply` of the conversations touched (one `UPDATE ... FROM
   (SELECT DISTINCT ON (conversation_id) ...)`), FORWARD only: a newer existing `last_message_at` (live messages)
   keeps its preview, sender, `last_message_sender_name` and `last_inbound_at` (`GREATEST`); the sender name is set
   only when the new last message is human (imported rows never are), else kept.
4. Move both high-water marks to the maxima read at the start of the run; log `[INBOX] backfill
   conversations_created=.. unmatched=.. messages_imported=.. duration_ms=..`.

5. `record_inbound` creating a NEW conversation (the sender was unmatched at backfill time, or is new) imports that
   session's legacy history at once, in the same transaction, regardless of the marks: `live_since` is set to
   `clock_timestamp()` first, then `inbox.backfill.import_session_history` runs the same `INSERT ... SELECT`
   (shared SQL, scope `c.id = %s`, same cut-off and skips, `legacy_history_id` idempotence), then the live `in`
   message is inserted (higher id) and sets `last_message_*` as usual. `whatsapp.service` adds the user message to
   `chat_table` only after `record_inbound` returns, so all history found is older than `live_since`.

Why every start: during a deploy the old revision keeps answering until traffic moves, and a sender whose mobile
could not be matched is created later by `record_inbound`; the next instance start imports what was missed, and
`live_since` keeps the inbox's own writes from being imported twice.

### 5b. Web chats in the inbox (SMA-174 phase 1a, takeover SMA-276 part 2)

A web chat is a `wa_conversations` row with `channel = 'web'`, so mode, `mode_version`, the bot gate, take over, hand back,
`needs_reply` and the alerts are the WhatsApp ones. Only the transport differs: nothing is sent to Meta; the visitor's
widget gets a reply by polling.

**One `POST /chat`** (`api/chat.py`, `inbox/web.py`), in the same order as a WhatsApp message:

1. `repository.record_web_message` (one short transaction, about 7 round trips, one pooled connection): `INSERT ... ON
   CONFLICT (session_id) DO UPDATE ... WHERE channel = 'web' RETURNING id, (xmax = 0)` finds or creates the chat and
   locks the row in one statement (the `WHERE` means a visitor who sends a WhatsApp chat's session id can never write
   into it: nothing is recorded, a warning is logged). Tenant is the owner of the domain key, `contact_name` comes from
   `chat_info`. A new chat imports the bot history older than `live_since` (the greeting). An archived chat is
   un-archived with an event line; the enquiry is reopened; the visitor's message is inserted (`in`/`customer`/`received`);
   `last_message_*`, `last_inbound_at` and `needs_reply` move by the one `_needs_reply` rule. It returns an `Inbound`:
   the chat's mode and `mode_version` under the lock. A failure is logged and swallowed (the visitor is then answered
   without the gate, as before).
2. **Human mode** (a person has the chat): `inbox/web.visitor_waits`: the message is added to the chat memory (so the bot
   has the context after a hand back), Slack gets the throttled "customer waiting" alert, and the response is
   `{"response": null, "human": true}`. No model call, no classifier, no bot-loop check.
3. **Bot mode**: `inbox/web.stopped_for_bot_loop` (below); then the limit check (`tenancy.block_reply`); then the engine
   (`get_bot_response`, with the person-request classifier beside it), with no connection held.
4. **The bot gate**: `inbox/web.deliver` -> `repository.claim_bot_message(conversation_id, mode_version, body,
   status="sent")` (the WhatsApp gate, one transaction, row lock). `None` (a person took over or handed back since step
   1): the visitor is not shown the reply, it is removed from the chat memory (`chat.history.remove_last_ai_message`:
   the engine stored it while drafting), `[INBOX] action=bot_suppressed` is logged, the response is the `human` one
   above, and no person-request flag is raised. Otherwise the response is `{"response": "...", "message_id": <wa_messages id>}`.
5. A person-request verdict flags the chat and alerts after the gate passed (`flag_person_request`).

**Bot loop on the web**: `inbox/web.stopped_for_bot_loop` runs `repository.recent_for_loop` + `bot_loop.check` (the same
signals and limits as WhatsApp) with the visitor's message already recorded. On a loop the closing line goes through the
gate (and into the chat memory), `pause_for_bot_loop` switches the chat to human mode with the system as actor
(`suspected_bot_at`), and `alerts.bot_loop` tags the channel. The visitor sees the closing line; later messages are in
human mode.

**Team replies and hand back**: `inbox/service.send_text` on a web chat claims the person's message under the row lock
(`claim_human_message(..., status="sent")`, taking over first when the bot has the chat), adds it to the chat memory tagged
like WhatsApp (`chat/handover.tag`), and returns; there is no 24-hour window and no Meta call. `hand_back` on a web chat
with the visitor's message last runs `inbox/web.reply_after_handback`: `draft_reply` on another thread with the connection
released, then `deliver` through the gate with the new `mode_version`; the widget gets the reply on its next poll.

**The widget's poll** `GET /chat/updates?session_id=&after=&origin=` (`repository.web_updates`): one statement on one
connection, the chat by its unique `session_id` joined to the thread index `(conversation_id, id)` and to `users` for the
name of the person who has it. Origin and session are validated like `/history` and the chat must belong to the site of
the origin. The widget starts from `last_id` of `GET /history` (the newest bot or person message id) and then from the
`last_id` of each answer or the `message_id` of its own reply. It polls only while the widget is open (embed.js tells the
iframe), the tab is visible and no message is in flight; every 3 s (a frontend constant), backing off to 30 s on errors.
The interval is a constant in the frontend, not `CHATBOT0_*` config: the widget is a static export with no runtime
config, and the server's protection is the one-statement read, not the interval.

**Recording of an exchange without the gate** (`repository.record_web_exchange`, one transaction for the visitor's message
and the bot's answer) stays for seeding and backfill-style callers; `POST /chat` no longer uses it.

**Backfill of web chats** (`inbox/backfill.import_legacy_web`, a bootstrap step after the WhatsApp import). Small
committed batches (100 `chat_info` rows each, `statement_timeout` 60 s, advisory lock per batch) with their own mark
`inbox_backfill_state.last_web_chat_info_id`, within a 60 s budget per start; what is left waits for the next start.
Per batch: `chat_info` rows with `channel = 'web'` (or NULL) after the mark; those with a site, a UUID session id and a
visitor (`human`) message within `SUMMARY_WINDOW_DAYS` in `chat_table` and without a conversation become web
conversations (greeting-only sessions are skipped); their history is imported with the same `INSERT ... SELECT` as
the WhatsApp import (`legacy_history_id`, so it never doubles), then `last_message_*` are recomputed; then the mark
moves. A failed batch is rolled back and logged. Known small race: a live exchange stored in `chat_table` just before the
backfill reads it but recorded just after could appear twice; it needs the first message of an old chat to land in the
same second as the one-off start-up import.

### 6. Alerts (`inbox/alerts.py`)

Posted inline (never raises, 10 s timeout as `CHATBOT0_SLACK_TIMEOUT`) to the tenant's own webhook when set and on
(`tenancy.repository.slack_routes([domain_key])` + `tenancy.slack_settings.webhook_for`) **and** to the global
`CHATBOT0_SLACK_WEBHOOK_URL` (which already receives every tenant's summaries). Text (environment label as in
`summary/slack.py`):

`*[Staging]* *Customer asked for a person* - SMALLTECH (WhatsApp, Asha, ...7890): "can I talk to someone?" - <URL|Open the chat>`

URL = `mcp_server.links.base_url() + "/dashboard/inbox/?c=<id>"`; without a base URL the link is left out. The bot-loop alert
starts with `<!channel>` (Slack's @channel) and reads "Possible bot: the bot stopped replying". The person-request alert
and the reminder ("Still waiting for a person (2 min)", `inbox/reminders.py`) tag `<!channel>` too. The who-part is
"WhatsApp, name, ...1234" or "Website, name" (digits only when a number is known). Number:
last 4 digits only; customer text clipped to 200 characters and Slack-escaped.

## Interfaces (the contract parallel slices build against)

```python
# inbox/repository.py  (every function is @with_connection unless noted; none holds a connection across I/O)
@dataclass(frozen=True)
class Inbound:
    conversation_id: int; session_id: str; tenant_id: int | None; domain_key: str
    mode: str; mode_version: int; handoff_requested_at: datetime | None; message_id: int; created: bool

@dataclass(frozen=True)
class Filters:
    view: str = "all"            # "all" | "needs_reply" | "mine"
    user_id: int | None = None   # required for "mine"
    q: str = ""                  # name or number
    connection_id: str | None = None
    domain_key: str | None = None
    channel: str | None = None   # "whatsapp" | "web" | None (both); part of the scope of `changes`

def record_web_exchange(session_id: str, domain_key: str, visitor_text: str, bot_text: str,
                        elapsed_seconds: float) -> int | None   # one-step form (seeding); None: another channel's session
def record_web_message(session_id: str, domain_key: str, visitor_text: str) -> Inbound | None   # POST /chat, step 1
def web_updates(session_id: str, domain_key: str, after_id: int) -> dict | None   # GET /chat/updates
def web_last_out_id(session_id: str) -> int   # GET /history `last_id`
def record_inbound(connection: dict, wa_id: str, profile_name: str | None, wa_message_id: str,
                   kind: str, body: str | None) -> Inbound
def recent_context(conversation_id: int, before_id: int, limit: int = 4) -> list[dict]   # [{sender, body}] oldest first
def claim_bot_message(conversation_id: int, mode_version: int, body: str, status: str = "pending") -> int | None
def claim_human_message(conversation_id: int, user: dict, kind: str, body: str,
                        template_name: str | None = None, template_language: str | None = None) -> tuple[int, bool]
def mark_sent(message_id: int, ok: bool, wa_message_id: str | None, error: str | None, error_code: int | None) -> None
def apply_status(wa_message_id: str, status: str, error: str | None, error_code: int | None) -> bool
def flag_handoff(conversation_id: int) -> bool          # True when newly flagged
def set_mode(conversation_id: int, mode: str, user: dict, reason: str) -> bool   # True when changed
def get_conversation(conversation_id: int) -> dict | None
def list_conversations(tenant_id: int | None, filters: Filters,
                       after: tuple[datetime, int] | None, limit: int) -> list[dict]
def changed_conversations(tenant_id: int | None, filters: Filters, since: datetime, limit: int) -> list[dict]  # each has "matches"
def thread(conversation_id: int, before_id: int | None, limit: int) -> list[dict]   # newest first
def changed_messages(conversation_id: int, since: datetime, limit: int = 200) -> list[dict]
def filter_options(tenant_id: int | None) -> dict       # {"connections": [...], "domain_keys": [...]}
def db_now() -> datetime
# Tenant sync is inline SQL in tenancy.repository.move_domain and whatsapp.repository.update_credentials (data.md).
# tenant_id None = every tenant (admins). Rows are dicts with the columns of data.md (+ tenant_name for lists).

# inbox/handoff.py
@dataclass(frozen=True)
class Verdict: wants_human: bool; latency_ms: int; error: str | None
HANDOFF_REPLY: str                                         # prompts/handoff_reply.txt
def detect(text: str, context: list[dict]) -> Verdict      # never raises; error -> wants_human False

# inbox/alerts.py  (never raise; return whether anything was posted)
def conversation_url(conversation_id: int) -> str | None
def person_requested(conversation: dict, customer_text: str) -> bool   # throttle inbox-person:<id>, 1800 s
def bot_loop(conversation: dict, customer_text: str) -> bool           # throttle inbox-bot-loop:<id>, 1800 s; text starts "<!channel> "
def customer_waiting(conversation: dict, customer_text: str) -> bool   # throttle inbox-waiting:<id>, 900 s
def person_reminder(conversation: dict, customer_text: str) -> bool    # "<!channel> ", no throttle (claimed in the db)

# inbox/reminders.py
def send_due_reminders() -> int      # claim_person_reminders(config.PERSON_REMINDER_SECONDS) then alerts.person_reminder

# chat/engine.py
def draft_reply(session_id: str, request_type: str, domain: str, input_text: str,
                note: str | None = None, capture_lead: bool = True, without_last_reply: bool = False) -> str
#   The history already ends with input_text. Prompt = system + history; runs lead capture on input_text
#   concurrently (as get_bot_response); never writes the history; outage -> outage.report + raise LLMUnavailable.

# inbox/service.py  (InboxError(ServiceError) with an optional .code, e.g. "window_closed")
def list_conversations(user: dict, params: Mapping[str, str]) -> dict
def conversation_changes(user: dict, params: Mapping[str, str]) -> dict
def open_conversation(user: dict, conversation_id: int) -> dict
def older_messages(user: dict, conversation_id: int, before_id: int) -> dict
def thread_changes(user: dict, conversation_id: int, since: str) -> dict
def take_over(user: dict, conversation_id: int, reason: str) -> dict
def hand_back(user: dict, conversation_id: int) -> dict
def send_text(user: dict, conversation_id: int, text: str) -> dict
def filters(user: dict) -> dict
```

Access rule (one place, `inbox/service.py`): a user sees conversations with `tenant_id = user.tenant_id`; an admin
sees all (optional `tenant_id` filter). Writes also need an enabled tenant or an admin (the rule of
`whatsapp.management._require_active`). A conversation of another tenant answers 404 (not 403), so ids leak nothing.

## Stack

Binding (intake): Flask, Postgres, the Next.js static export served by Flask, LLM only through router0, Cloud Run,
all infrastructure through `smallTechOrg/infra`. No new framework.

| Choice | Rationale |
|---|---|
| Postgres tables + keyset pagination | Indexed list and thread reads stay O(page) at high volume; no new datastore. |
| Polling with opaque `since` cursors | Intake: "a few seconds, by polling, replaceable later"; works through Cloud Run with no sticky sessions. |
| Row lock + `mode_version` | The only race-free "never talk over a human" guarantee across instances without a broker. |
| `pg_trgm` when available | Contains-search on name/number without a search service; same query without it. > **Assumed:** Cloud SQL allows `CREATE EXTENSION pg_trgm` for the app user; if not, search still works, unindexed. |
| Separate classifier call via router0 (`CHATBOT0_HANDOFF_MODEL`, default `CHATBOT0_LLM_MODEL`) | Detecting the request must not depend on each tenant's editable sales prompt. agent.md. |
| Cloud Storage via `google-cloud-storage` (phase 3), local folder backend for dev/tests | Intake: our own private copy per environment. > **Assumed:** pin the newest 3.x release `==` at build time. |
| Media served through an authenticated Flask endpoint (phase 3) | No signing permission (`iam.serviceAccountTokenCreator`) needed; tenant check stays in one place. |
| Playwright (Python) for the browser smoke, in `requirements-e2e.txt` | The inbox is JS-driven; the gate needs a real browser (desktop and phone viewport). Not installed in the image or CI. > **Assumed:** `playwright>=1.49,<2`. |
| No new frontend dependency | Tailwind + React suffice for a WhatsApp-like layout. |

New settings (`core/config.py`, `.env.example`):

| Name | Default | Phase |
|---|---|---|
| `CHATBOT0_HANDOFF_MODEL` | `CHATBOT0_LLM_MODEL` | 1 |
| `CHATBOT0_HANDOFF_TIMEOUT_SECONDS` | `15` | 1 |
| `CHATBOT0_WHATSAPP_GRAPH_BASE_URL` | `https://graph.facebook.com` | 1 (tests point it at a fake) |
| `CHATBOT0_MEDIA_BUCKET` | unset: local folder | 3 |
| `CHATBOT0_MEDIA_LOCAL_DIR` | `.media` (gitignored) | 3 |
| `CHATBOT0_MEDIA_MAX_BYTES` | `104857600` (100 MiB, Meta's document limit) | 3 |
| `CHATBOT0_MEDIA_UPLOAD_MAX_BYTES` | `16777216` (16 MiB, under Cloud Run's 32 MiB request limit) | 3 |

## Layout (additions only)

```
inbox/
  __init__.py
  schema.py            ensure_inbox_tables
  repository.py        all inbox SQL
  service.py           rules + shaping for api/inbox.py
  handoff.py           AI person-request classifier
  alerts.py            Slack alerts
  backfill.py          legacy import
  media_store.py       (phase 3)
api/inbox.py           /api/inbox blueprint
prompts/
  handoff_detect.txt   classifier prompt ({context}, {message})
  handoff_reply.txt    the fixed reply to the customer
frontend/src/
  app/dashboard/inbox/page.tsx
  components/inbox/    InboxPage, ConversationList, ConversationItem, Thread, MessageBubble, EventLine,
                       DeliveryStatus, Composer, WindowTimer, ModeBar, FiltersBar,
                       TemplatePicker (2), NewChatDialog (2), MediaView (3), AttachButton (3)
  lib/inbox.ts         pure helpers (window, status labels, merging, display names)
  hooks/usePoll.ts
test/inbox/            unit + integration (real Postgres, Graph/Slack/LLM stubbed)
test/live/             conftest (skip/require), harness (fake Graph, fake Slack, live server, session cookie),
                       handoff eval, webhook journey, browser journey  (real router0 key)
requirements-e2e.txt   playwright (gate only)
```

## Conventions (as in the codebase; binding for every slice)

- Python 3.12, `ruff check .` and `ruff format --check .` clean (line 120). Every module starts with a docstring
  saying what it is for, in plain words.
- SQL only in `*/repository.py` (plus `inbox/schema.py`, `inbox/backfill.py`), through `@with_connection` /
  `run_with_retry`. **Never borrow a second connection while holding one; never hold one across an LLM, Graph,
  Slack or storage call.**
- `api/` is HTTP only. Errors: raise a `ServiceError` subclass; responses `{"success": false, "error": "<safe
  message>", "code": "<optional machine code>"}` (`api/guard.py` adds `code` when the exception has one). Session
  auth with `login_required` (CSRF header on writes).
- Settings only in `core/config.py`.
- Logging: `logger = logging.getLogger(__name__)`; one INFO line per inbox write and per bot-gate decision,
  `key=value` fields: `[INBOX] action=<takeover|handback|send|bot_sent|bot_suppressed|status|record_inbound>
  conversation=<id> tenant=<id> user=<id|-> outcome=<...> latency_ms=<n>`; classifier: `[HANDOFF] conversation=<id>
  wants_human=<bool> latency_ms=<n> model=<name> error=<type|->`. Never log message text, names, numbers, tokens.
  Poll GETs are not logged at INFO.
- Tests: pytest against the local Postgres (`CHATBOT0_DATABASE_URL`, db `chatdb`, as `test/conftest.py`), `TenantWorld` and
  `sign_in` fixtures; Graph, Slack and the LLM stubbed with `monkeypatch` in `test/inbox` and `test/whatsapp`.
  `test/live/*` use the real router0 key from `.env` and fake Graph/Slack servers; they skip when
  `CHATBOT0_ROUTER0_API_KEY` is empty unless `REQUIRE_LIVE=1`, which turns a skip into a failure. **No test or agent ever
  calls the real Graph API or sends a real WhatsApp message.**
- Frontend: TypeScript strict, Tailwind classes from `components/app/classes.ts`, every HTTP call in
  `src/lib/api.ts`, pure logic in `src/lib/*.ts` with vitest tests, components tested with Testing Library.
  `npx tsc --noEmit`, `npm run lint`, `npm test`, `npm run build` clean.
- Docs: each phase updates `Readme.md` (Inbox section, endpoints, settings) and, for phase 3, `DEPLOYMENT.md`.

## Infrastructure

Phases 1 and 2 need **no** new cloud resource. Phase 3 needs two private buckets and one IAM binding each, added
in `smallTechOrg/infra` (`gcp/ai-agent-boilerplate0/product_chatbot0.tf`) by an infra PR that is applied
**before** the phase 3 chatbot0 PR merges (the chatbot0 PR links it). Never `gcloud` by hand. This spec does not
edit the infra repo.

```hcl
locals {
  chatbot0_media_buckets = {
    production = "ai-agent-boilerplate0-chatbot0-media"
    staging    = "ai-agent-boilerplate0-chatbot0-media-staging"
  }
}
resource "google_storage_bucket" "chatbot0_media" {
  for_each                    = local.chatbot0_media_buckets
  name                        = each.value
  project                     = local.project
  location                    = "US-CENTRAL1"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  labels = { product = "chatbot0", env = each.key }
}
resource "google_storage_bucket_iam_member" "chatbot0_media_run" {
  for_each = local.chatbot0_media_buckets
  bucket   = google_storage_bucket.chatbot0_media[each.key].name
  role     = "roles/storage.objectAdmin"
  member   = "serviceAccount:chatbot0-run@ai-agent-boilerplate0.iam.gserviceaccount.com"
}
```

`.github/workflows/deploy.yml` (this repo) writes `CHATBOT0_MEDIA_BUCKET: "${{ github.ref_name == 'main' &&
'ai-agent-boilerplate0-chatbot0-media' || 'ai-agent-boilerplate0-chatbot0-media-staging' }}"` into `env.yaml`.

> **Assumed:** no lifecycle rule (files are kept); staging and production share the runtime service account
> `chatbot0-run@`, so the separation is by bucket name, not by permission (a per-environment service
> account is an infra follow-up).

## Decisions that limit scale (explicit list)

1. **Webhook work is synchronous** (existing decision: Cloud Run gives CPU only during a request). LLM reply,
   classifier, sends, Slack alerts and (phase 3) media download all run inside Meta's webhook request. Throughput is
   bounded by `max-instances 3 x concurrency 8 = 24` concurrent deliveries; each holds a thread for the LLM time.
   Raising `CLOUD_RUN_MAX_INSTANCES` is the lever (DB connections grow with it).
2. **One extra LLM call per bot-mode customer message** (the classifier), run in parallel with the reply: no added
   latency, roughly +1 small call of cost per message.
3. **DB pool 2 per instance** (6 per service). Polls, webhooks and sends share them; every inbox query is a
   millisecond index read.
4. **Polling cost grows with open tabs**: about 0.6 requests/s per open inbox tab (list 4 s + thread 3 s), paused
   when hidden. Fine for tens of staff; hundreds need more instances or the SSE replacement.
5. **15 s overlap** in incremental fetch: rows changed in the last 15 s are re-sent each poll (bounded by activity,
   capped at 200 rows per call).
6. **Search** is a contains-match; indexed only when `pg_trgm` exists, otherwise a tenant-bounded scan.
7. **"Mine"** reads the user's participations and sorts them; bounded by one person's chats, not indexed by recency
   of the chat.
8. **Write amplification**: each message updates the conversation row and its 8+ indexes (no HOT updates). Fine to
   tens of messages per second.
9. **Row lock per conversation** for the gate: contention only within one chat.
10. **Backfill** runs at every start, bounded by two high-water marks; its first run imports all WhatsApp history in
    one transaction on one pooled connection (statement timeout raised to 300 s for it). A history of several
    million rows would need a batched job instead.
11. **The bot's memory** (`chat_table`) is read in full on each LLM call (unchanged); long chats grow the prompt.
12. **Template list** is cached per instance for 60 s (PR #119).
13. **Media** (phase 3) is downloaded inside the webhook request and served through Flask: each download/view
    occupies a gunicorn thread. Signed URLs (needs `iam.serviceAccountTokenCreator` via infra) are the later fix.
14. **Denormalized `tenant_id`**: moving a domain key updates all its conversations in one statement.
