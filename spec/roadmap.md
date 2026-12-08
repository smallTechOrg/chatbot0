# Roadmap: Human in the loop on WhatsApp (Linear SMA-158)

## What

A WhatsApp-like inbox inside the chatbot0 dashboard where staff see every WhatsApp chat (past and new), take a chat
over from the bot, reply as themselves, and hand it back; the bot never talks over a person. The bot recognises a
customer asking for a person, tells them someone will reply, and alerts Slack with a link to the chat. Later phases
add templates (outside the 24-hour window and to start chats) and images/files.

## Who

smallTech staff signing in with Google through Zer0 (chatbot0 `admin`: every tenant's chats; `editor`: the smallTech
tenant's chats). The data model is tenant-scoped for customer tenants; customer sign-in is not built.

## Success criteria (whole capability)

- A staff member on a phone browser or desktop sees a new customer message within a few seconds, takes over, replies,
  and hands back; the customer sees the person's reply and then the bot again.
- No bot message is sent in a chat after its takeover is committed (tested, architecture.md "Bot gate").
- Every message shows who sent it (customer, bot, named person); takeover and hand-back lines are in the thread;
  delivery status is shown in words and failures in red with Meta's reason.
- "Can I talk to a person?" (any language) gets the fixed reply, flags the chat and posts a Slack alert with a link.
- Lists and threads stay index-bound at high volume (architecture.md, "Decisions that limit scale").

## Out of scope

Web widget takeover; customer-tenant sign-in; private notes; AI drafts or summaries for the replier; opt-out,
consent and send-limit safeguards (user's choice — Meta quality-rating risk accepted); websockets/SSE; exclusive
assignment of chats; inbox tools on the MCP server; editing, deleting or reacting to messages; sending audio, video,
stickers, locations or contacts; browser push notifications; read receipts or typing indicators sent to the customer;
per-site text for the "someone will reply" message.

## Phases of Development

Ground rules for every phase:

- Work on branch `feature/human-takeover-20261209`, which must contain PR #119 from `main`. Agents never send a real
  WhatsApp message and never call the real Graph API (fake servers in `test/live/harness.py`).
- Slices in one wave own disjoint files and run in parallel; a wave starts when the previous wave is merged into the
  branch. Every slice follows architecture.md "Conventions" and builds against "Interfaces".
- Each phase is merged to `staging`, then `main`; `deploy.yml` deploys both automatically. The user then tests on
  production with the number **+91 91878 78068**.

**Gate commands** (from the repo root, venv active, local PostgreSQL 16 running, `.env` with `APP_ENV=local`,
`DB_NAME=chatdb`, `DATABASE_URL`, `DASHBOARD_URL` and a live `ROUTER0_API_KEY`):

```bash
# G1 lint
ruff check . && ruff format --check .
# G2 frontend
(cd frontend && npm ci && npx tsc --noEmit && npm run lint && npm test && npm run build)
# G3 full suite on real Postgres (live tests also run here when the key is set)
pytest -q test
# G4 live: real router0, fake Graph + Slack, headless browser (fails instead of skipping)
pip install -r requirements-e2e.txt && python -m playwright install chromium
REQUIRE_LIVE=1 pytest -q test/live
# G5 boot via the documented run command (start in the background with the tool's background mechanism)
PORT=5055 python app.py
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:5055/health          # 200
curl -s http://127.0.0.1:5055/dashboard/inbox/ | grep -o '<title>[^<]*'        # <title>Inbox, chatbot0
# G6 observability: the G4 run printed [INBOX] action=... and [HANDOFF] ... lines (asserted in test/live)
```

### Phase 0: Baseline check (scaffold gate for an existing app)

- **Goal:** prove the starting point before any slice: PR #119 is in, the suite is green, the app boots, router0
  answers.
- **Gate:** `python -c "import whatsapp.outreach, whatsapp.repository as r; assert hasattr(r, 'update_outbound_status')"`;
  G1, G2, G3 green; G5 health 200; `python -c "from core.llm import get_chat_model; print(get_chat_model().invoke('Reply with OK').content)"`
  prints a non-empty answer (key alive, `LLM_MODEL` slug answers).

### Phase 1: Text takeover — inbox, take over, reply, hand back, "asks for a person", Slack, past chats

- **Goal:** a staff member works real WhatsApp chats by text from the inbox, on desktop or phone.
- **Capabilities:** whatsapp-inbox, human-takeover, person-request.
- **Wave A (parallel):**

| Slice | Owns | Delivers |
|---|---|---|
| 1A Data | `inbox/__init__.py`, `inbox/schema.py`, `inbox/repository.py`, `core/schema.py` (add the `ensure_inbox_tables` step after `ensure_tenancy_tables_exist`), `tenancy/repository.py` (`move_domain` sync), `test/inbox/__init__.py`, `test/inbox/conftest.py` (connection/conversation builders, cleanup), `test/inbox/test_repository.py` | data.md tables and indexes; every repository function of "Interfaces"; needs_reply rule; status rank; keyset + `since` queries; search escaping |
| 1B Person-request AI | `inbox/handoff.py`, `prompts/handoff_detect.txt`, `prompts/handoff_reply.txt`, `core/llm.py` (`get_classifier_model`), `core/config.py` (`HANDOFF_MODEL`, `HANDOFF_TIMEOUT_SECONDS`, `WHATSAPP_GRAPH_BASE_URL`), `.env.example`, `test/inbox/test_handoff.py`, `test/live/__init__.py`, `test/live/conftest.py` (skip unless key; `REQUIRE_LIVE=1` fails instead), `test/live/test_handoff_eval.py` | agent.md in full, eval set of 16 |
| 1C Alerts | `inbox/alerts.py`, `test/inbox/test_alerts.py` | architecture.md "Alerts": both destinations, throttles, masking, link |
| 1D Staff names | `auth/repository.py` (`display_name` in user rows, `set_display_name`), `auth/staff.py` (store Zer0 `name` on sign-in), `auth/service.py` (`public_user` adds `display_name`), `test/auth/test_display_name.py` | sender names. **Dependency:** its tests need 1A's `users.display_name` column (write in parallel, run tests after 1A lands) |
| 1E Engine | `chat/engine.py` (`draft_reply`), `test/chat/test_draft_reply.py` | generate from history without writing it; lead capture concurrent; outage path |
| 1F Frontend data | `frontend/src/lib/api.ts` (`inbox` client + `InboxConversation`, `InboxMessage`, `User.display_name`), `frontend/src/lib/inbox.ts`, `frontend/src/lib/inbox.test.ts`, `frontend/src/hooks/usePoll.ts`, `frontend/src/hooks/usePoll.test.ts` | api.md shapes; helpers `windowState`, `statusLabel`, `mergeById`, `applyListChanges`, `displayName`, `previewText`, `formatListTime`; polling hook (interval, pause when hidden, backoff to 30 s) |

- **Wave B (after wave A):**

| Slice | Owns | Delivers |
|---|---|---|
| 1G Webhook + bot gate | `whatsapp/service.py`, `whatsapp/client.py` (base URL from `WHATSAPP_GRAPH_BASE_URL`), `whatsapp/repository.py` (`update_credentials` calls the domain sync), `test/whatsapp/test_whatsapp.py` (updated: stubs now patch `draft_reply`), `test/inbox/test_bot_gate.py` | architecture.md data flows 1–2; all race criteria of human-takeover.md |
| 1H Inbox API | `inbox/service.py`, `api/inbox.py`, `api/__init__.py`, `api/guard.py` (`code` in error JSON), `test/inbox/test_inbox_api.py` | api.md phase 1; access rule; window rule; human send; logging |
| 1I Backfill | `inbox/backfill.py`, `core/schema.py` (register `import_legacy_whatsapp` after `ensure_inbox_tables`), `test/inbox/test_backfill.py` | architecture.md "Backfill" |
| 1J Inbox screen | `frontend/src/app/dashboard/inbox/page.tsx` (title "Inbox, chatbot0", `Suspense` around `useSearchParams`), `frontend/src/components/inbox/*.tsx` + `*.test.tsx`, `frontend/src/components/app/AppShell.tsx` ("Inbox" nav item; `layout="app"`: full width, no padding, fills `100dvh` below the header) | ui.md phase 1 incl. the labelled stubs |

- **Wave C (after wave B):**

| Slice | Owns | Delivers |
|---|---|---|
| 1K Live E2E + docs | `test/live/harness.py` (fake Graph: records sends, returns `wamid.fake-<n>`, can answer an error code; fake Slack; live server via `werkzeug.serving.make_server` on 127.0.0.1:0 in a thread with `config.WHATSAPP_GRAPH_BASE_URL` and `SLACK_WEBHOOK_URL` pointed at the fakes; signed webhook helper; session cookie minted with `app.session_interface.get_signing_serializer(app)` for a `make_user` admin), `test/live/test_inbox_journey.py`, `test/live/test_inbox_browser.py`, `requirements-e2e.txt`, `Readme.md` (Inbox section: page, endpoints, settings, how takeover works) | the journeys below, asserting content |

  `test_inbox_journey.py` (HTTP, real router0): (1) "Hi, what do you do?" -> fake Graph got a non-empty text that
  is not `FALLBACK_REPLY`/`BUSY_REPLY`, thread shows customer + bot message `accepted`; (2) "Can I talk to a real
  person please?" -> fake Graph got `HANDOFF_REPLY`, fake Slack one post containing `/dashboard/inbox/?c=`, chat
  `needs_reply`; (3) takeover via API, customer writes -> no Graph send, no LLM call; (4) reply via API -> fake
  Graph got that text; (5) `delivered` status webhook -> message `delivered`; (6) hand back, customer writes -> bot
  reply sent; (7) captured logs contain `[INBOX] action=takeover` and `[HANDOFF]`.
  `test_inbox_browser.py` (Playwright, 1280x800 and 390x844): open `/dashboard/inbox/`, the chat from a signed
  webhook is listed; open it; post another webhook message, it appears within 8 s; type one character -> "A person
  is replying"; send "Hello from the team" -> bubble with "You" and a status line; click "Hand back to bot" -> event
  line; on 390 px the back arrow returns to the list; the stubs show their "coming" labels.
- **Gate:** G1–G6 all green.
- **How the user tests it (production, after deploy):**
  1. Sign in at https://chatbot0.smalltech.in/login/ and open **Inbox**. Past WhatsApp chats are there with their
     history (bot messages from before have no status line).
  2. From your phone, WhatsApp **+91 91878 78068** "Hi". Within a few seconds the chat moves to the top; the thread
     shows your message and the bot's reply labelled "Bot", with its status going Accepted -> Delivered -> Read.
  3. Send "Can I talk to a real person?". The bot answers that someone from the team will reply; the chat shows
     **Asked for a person** and **Needs reply**; Slack (the tenant's channel if set, and the chatbot0 channel) gets
     an alert; its link opens this chat.
  4. Click **Take over** ("<you> took over" line). Write from the phone: the bot stays silent, the chat shows Needs
     reply. Reply from the inbox: it arrives on the phone; the bubble shows your name and status.
  5. Ask a colleague to reply in the same chat: both names show. Check **Mine** lists it for both.
  6. Click **Hand back to bot**; write from the phone: the bot answers again.
  7. In another bot chat, start typing in the reply box: it switches to "A person is replying" at once.
  8. Race check: send a question from the phone and click **Take over** right away: the bot's answer either appears
     above the takeover line or not at all, never after it.
  9. Open the inbox on a phone browser: list -> chat -> back arrow; reply from the phone browser.
  10. Search by name and by the last digits of a number; filter by WhatsApp number and by site.
  11. Open a chat whose last customer message is older than 24 h: the reply box is replaced by the "window closed"
      panel.
  - **Labelled stubs:** "New chat" (coming next), "Choose a template" in the window-closed panel (coming next), the
    paper clip and "[Photo]"-style chips for media ("Images and files — coming soon").

### Phase 2: Templates in the inbox and starting new chats

- **Goal:** reach customers outside the 24-hour window and start chats, from the inbox.
- **Capabilities:** template reply in a chat; start a new chat with a template; PR #119 test-panel sends recorded in
  the inbox (capabilities/template-chats.md).
- **Wave A (parallel):**

| Slice | Owns | Delivers |
|---|---|---|
| 2A Recording | `whatsapp/outreach.py` (`sender`, `conversation_id` parameters; records in the inbox), `inbox/repository.py` (`get_or_create_conversation`, `record_template`), `test/inbox/test_template_recording.py`, `test/api/test_whatsapp_outreach.py` (adjusted) | the recording rules of template-chats.md |
| 2B Template API | `inbox/service.py` (`send_template`, `start_chat`), `api/inbox.py` (two POSTs of api.md phase 2), `test/inbox/test_template_api.py`. **Dependency:** tests need 2A | api.md phase 2 |
| 2C Template UI | `frontend/src/lib/api.ts` (`inbox.sendTemplate`, `inbox.startChat`, `whatsapp.templates`), `frontend/src/lib/inbox.ts` (`renderTemplate`, `paramCount`) + tests, `frontend/src/components/inbox/TemplatePicker.tsx`, `NewChatDialog.tsx`, `Composer.tsx`, `ConversationList.tsx`, `InboxPage.tsx`, their tests | ui.md picker + dialog; stubs replaced |

- **Wave B:** 2D Live E2E + docs — `test/live/harness.py` (fake `GET /{waba_id}/message_templates` with one approved
  template `order_update` en, body "Hi {{1}}, your order is ready."), `test/live/test_template_journey.py` (send a
  template into a closed-window chat; start a new chat; assert fake Graph payloads and the rendered text in the
  thread), new cases in `test/live/test_inbox_browser.py` (New chat flow on both viewports), `Readme.md`.
- **Gate:** G1–G6 all green.
- **How the user tests it:**
  1. **New chat**: From = +91 91878 78068, To = your own number, pick an approved template (e.g. `hello_world`),
     fill its values, **Send template**. Your phone receives it; the inbox opens the chat (human mode, "<you>
     started this chat", status in words).
  2. Reply from the phone; answer from the inbox as free text (the window is open now).
  3. Open a chat older than 24 h: the template picker replaces the reply box; send a template; it arrives.
  4. Send a template from the WhatsApp page's "Send a template" panel: it shows up in the inbox thread as a system
     message, and the chat stays with the bot.
  - **Labelled stubs:** media (paper clip, "[Photo]" chips) until phase 3.

### Phase 3: Images and files

- **Goal:** see what customers send (photos, voice notes, videos, documents) and send images and documents.
- **Capabilities:** inbound media stored privately; media in the thread; sending images and documents
  (capabilities/media.md).
- **Prerequisite (not a build slice; separate repo):** the infra PR in `smallTechOrg/infra` with the buckets and
  IAM bindings of architecture.md "Infrastructure", reviewed and applied before this phase merges to `staging`. The
  chatbot0 PR links it. Never `gcloud`.
- **Wave A (parallel):**

| Slice | Owns | Delivers |
|---|---|---|
| 3A Storage | `inbox/media_store.py` (`put_stream(key, chunks, content_type, max_bytes) -> int`, `open_stream(key) -> Iterator[bytes]`, `exists(key) -> bool`, `TooLarge`, `StorageUnavailable`; Cloud Storage when `MEDIA_BUCKET`, else `MEDIA_LOCAL_DIR`), `core/config.py` (`MEDIA_*`), `.env.example`, `.gitignore` (`.media/`), `requirements.txt` (`google-cloud-storage`), `.github/workflows/deploy.yml` (`MEDIA_BUCKET` line), `DEPLOYMENT.md` (Media storage section), `test/inbox/test_media_store.py` | private storage, both backends |
| 3B Graph media | `whatsapp/client.py` (`media_info(media_id, token)`, `download_media(url, token) -> tuple[GraphResult, Iterator[bytes] \| None]`, `upload_media(phone_number_id, token, filename, content_type, data) -> GraphResult`, `send_media(phone_number_id, token, to, kind, media_id, caption=None, filename=None) -> GraphResult`), `test/whatsapp/test_client_media.py` | Graph media calls |
| 3C Media UI | `frontend/src/lib/api.ts` (`inbox.sendMedia` with `FormData`, CSRF header), `frontend/src/components/inbox/MediaView.tsx`, `AttachButton.tsx`, `MessageBubble.tsx`, `Composer.tsx`, tests | ui.md media; stubs removed |

- **Wave B (after wave A):**

| Slice | Owns | Delivers |
|---|---|---|
| 3D Inbound media | `whatsapp/service.py` (media events: record, then download + store), `inbox/schema.py` (media columns), `inbox/repository.py` (`set_media(message_id, media_id, mime, filename, size, object_key, status)`, media in message rows, preview texts), `test/inbox/test_inbound_media.py` | media.md inbound rules |
| 3E Media API | `inbox/service.py` (`send_media`, `media_stream` with lazy re-fetch), `api/inbox.py` (two endpoints of api.md phase 3), `test/inbox/test_media_api.py`. **Dependency:** tests need 3D's repository functions | api.md phase 3 |

- **Wave C:** 3F Live E2E + docs — `test/live/harness.py` (fake media endpoints serving fixed JPEG/PDF bytes;
  upload endpoint returning an id), `test/live/test_media_journey.py`, browser cases (inline image loads; PDF
  attach and send), `Readme.md`.
- **Gate:** G1–G6 all green.
- **How the user tests it:**
  1. From your phone send a photo, a voice note and a PDF to +91 91878 78068. In the inbox: the photo inline (tap
     for full size), the voice note playable, the PDF as a chip that downloads.
  2. Take over and attach an image with a caption, then a PDF, from desktop and from a phone browser. Both arrive on
     the phone; statuses show in words.
  3. Try a file over 16 MB or a `.zip`: a clear error, nothing sent.
