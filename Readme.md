# chatbot0

chatbot0 is the AI chat agent for small-business websites, part of [Zer0](https://zer0.smalltech.in) by smallTech. This repository (formerly `Zer0-sales-agent`) is its backend: the chat API behind the embeddable widget, the lead and prompt storage, and the public pages at [chatbot0.smalltech.in](https://chatbot0.smalltech.in). It is a Flask app that calls the LLM through LangChain.

Prompts are stored per domain in the `prompts` table (`base-prompt`, `company`, `intro-message`); a visitor's site is matched to a domain key through the `domains` table. It runs on Cloud Run as `chatbot0` (staging: `chatbot0-staging`), from the image repository `chatbot0`, as the service account `chatbot0-run` (see `DEPLOYMENT.md`; until December 2026 these were named `zero-sales-agent`).

## Tech Stack

- [Flask](https://flask.palletsprojects.com/en/stable/) – For backend
- [Langchain](https://python.langchain.com/docs/introduction/) – Framework to build Chatbot

## Features

- Fast, production-ready backend (Flask)
- Every LLM call goes through [router0](https://router0.smalltech.in), smallTech's OpenAI-compatible LLM gateway, via LangChain
- Runs on Windows, Linux, and macOS


## Prerequisites

### Install Python 

   - [Windows](https://github.com/Madhyamakist/workspace-setup-windows) 
   - [macOS](https://github.com/Madhyamakist/workspace-setup-mac/blob/dev/python_installation.md)
   <!-- - [Linux](https://github.com/Madhyamakist/workspace-setup-windows/blob/dev/python_installation.md)   -->


### Python version control

#### macOS and Linux

<details>


The Python version needs to be the same as mentioned in the `.tool-versions` file.

Make sure the correct Python version has been set up using `asdf` before you work on this project.
```
python3 --version
```


</details>

#### Windows

<details>


- The Python version needs to be the same as mentioned in the `.python-version` file using pyenv-win.

- Make sure the correct Python version has been set by running `python --version`


</details>

---
### Get a router0 token


- Every LLM call goes through router0 (`https://api.router0.smalltech.in/v1`, OpenAI-compatible). No other provider is supported.
- Create a token on the [router0 dashboard](https://router0.smalltech.in) (Keys) and put it in `.env` as `CHATBOT0_ROUTER0_API_KEY`

---
### Setup PostgreSQL


- Install and setup PostgreSQL in you local
- Adjust your username and password in `.env` file

## Getting Started

### Clone the repository:

```bash
git clone https://github.com/Madhyamakist/ai-agent-boilerplate.git myproject
```

---

### Set up virtual environment
#### Windows
<details>
- To create a virtual environment called "venv", run

```bash
python -m venv venv
```
-  To activate the environment
```bash
venv\Scripts\activate
```
</details>

#### macOS
<details>

- Create a virtual environment named "venv", 

```bash
python3 -m venv venv
```
-  To activate the environment
```bash
source venv/bin/activate
```
</details>

---

### Install dependencies
After activating your virtual environment, install dependencies by

```bash
pip install -r requirements.txt
```

## Run Flask to render frontend

### Setup Env

Cope `.env.example` into `.env` (gitignored).
```
cp .env.example .env
```

Replace the values (get it from team members?)
```
CHATBOT0_ROUTER0_API_KEY=randomstring
CHATBOT0_DATABASE_URL=postgresql://username:password@localhost:5432/
```


### Run

If virtual environment is activated and dependencies are installed then run chatbot by:

```bash
python app.py
```
Now visit http://127.0.0.1:5000/ in your browser.
For newer APIs visit http://127.0.0.1:5001/api/docs.

## How prompts are chosen (domain hierarchy)

Every website is a row in `domains`; its `parent` column points at another website. The hierarchy is set by people,
never guessed from host names: a new website starts under `COMMON` (the default prompts), and its owner or an admin
can move it. For each prompt the bot needs (sales: `base-prompt`, `company`, `intro-message`, `fetch-contact-info`;
generic: `system`, `fetch-name`) the lookup is:

1. the website's own prompt, if it has one;
2. otherwise its parent's, then the parent's parent, and so on up the whole chain (at most 10 domains; a parent
   loop is cut at the first repeated domain);
3. if no domain in the chain has it, the prompt is empty. `COMMON` is only used when it is in the chain: a domain
   with no parent does not fall back to it by itself.

Each prompt type is resolved separately: a website can have its own `company` text and still inherit `base-prompt`
and `intro-message` from further up, and each one can come from a different ancestor.

**Who sets the parent**

- An enabled account sets the parent of its own websites on Websites (`PUT /api/domains/<key>/parent`,
  body `{"parent_key": "..."}`). The parent must be another website of the same account, or `COMMON`. It can never be
  another account's website, because the child would inherit that company's prompt.
- An admin sets any website's parent to any website on /admin/ (`PUT /api/admin/domains/<key>/parent`).
- Both refuse a website as its own parent, and any change that would make a loop (the check walks up from the
  proposed parent), with a 400 and a message.
- The parent belongs to the key, not to one row: a `www.` address shares its main row's key, so every row with the key
  changes together. Both calls return the new chain, and the prompt-chain view shows it straight away.

The dashboard's Websites page shows, for each website, its lookup order and where every prompt in effect comes from
("own", "inherited from X", "default (COMMON)"); admins can see this for any website on /admin/.
`GET /api/domains/<key>/prompt-chain` returns the same data.

**One-time data migrations.** `core/schema.py` runs each named entry of `DATA_MIGRATIONS` exactly once and records its
name in `data_migrations`, so a restart never undoes a later manual change. The first one,
`2026-11-24-smalltech-subdomains-under-smalltech`, moved the `*.smalltech.in` websites of the smallTech account that
were under `COMMON` to `SMALLTECH` (the `www.smalltech.in` row keeps the SMALLTECH key and is left alone). It logs each
re-parented key and address at INFO.

## Frontend (`frontend/`)

Everything a person sees on chatbot0 (the marketing pages, the login page, the
dashboard and the admin page) is a Next.js app in `frontend/` (App Router, TypeScript strict,
Tailwind 4), built as a static export. Flask serves the export (`web/`) for any
GET that no API route matched, at the root of every host; `/api/docs` is the
OpenAPI UI and `/api/legacy-docs` the old Swagger UI. `/chatbot0/<page>` 301s
to `/<page>`.

```bash
cd frontend
npm ci
npm run dev        # http://localhost:3001, API calls forwarded to Flask on :5001
npm run build      # writes frontend/out, which Flask serves (CHATBOT0_FRONTEND_DIR overrides)
npm test           # vitest;  npx tsc --noEmit  and  npm run lint  are CI checks too
```

Plans and industries live in `frontend/src/content/`, page styles in
`frontend/src/styles/site.css`, and all calls to the API in `frontend/src/lib/api.ts`.
The Docker image builds the frontend in a node stage and copies it to `/app/frontend_out`.

## Code layout

```
app.py          create_app(): wires blueprints, database bootstrap, scheduler
web/            serves the Next.js export (frontend/out) for paths no API route matched
frontend/       the Next.js app
core/           config (every env setting), db_pool, schema (table bootstrap), crypto, key_rotation, paths
chat/           the chat engine (engine, history, prompts, prompt_store, lead_capture, contact_validation)
leads/          lead queries and updates (repository)
summary/        periodic summary, Slack messages, scheduler
domains/        domains resource (schemas, service, repository)
whatsapp/       WhatsApp Cloud API (client, formatting, repository, service)
admin/          admin pages (to be replaced by the Next.js app)
api/            HTTP only: parse the request, call the code above, shape the response
test/           pytest suite (needs a local PostgreSQL)
```

## Accounts, tenants and the dashboard

Accounts live in **tenants** (`tenants`), with **users** (`users`; a signed session cookie, a CSRF header on every
state-changing call). A tenant owns many websites (`domains.tenant_id`; sub-domains still inherit prompts through
`domains.parent`). All domains that existed before accounts belong to one enabled `smallTech` tenant.

- **Sign-in is Google through Zer0 only** (below). There is no password login, no self-service sign-up, and no
  invite or reset links. New customers will be onboarded as Zer0 tenants (tracked separately). The old
  `users.password_hash` column and the `user_tokens` / `login_attempts` tables are dropped at startup.
- **Trial cap:** until a chatbot0 admin enables a tenant (`/admin/`), the widget answers up to
  `trial_conversation_limit` conversations (default 20) and then replies "This assistant isn't active yet."
  with no LLM call (`tenancy.conversation_allowed`, also checked for WhatsApp).
- **Pages** (`frontend/`): `/login/` ("Sign in with Google"), `/dashboard/` (leads), `/dashboard/sites/` (embed
  snippet, prompts, add a website), `/dashboard/whatsapp/`, `/admin/` (admins).
- **API:** `/api/auth/status|me|logout`, `/api/leads*`, `/api/domains*`, `/api/whatsapp/connections*`,
  `/api/admin/*` (see `/api/docs` for the older, documented ones). Code: `auth/`, `tenancy/`, `leads/`,
  `api/`. The public chat widget and visitor endpoints (`/chat`, `/history`, `/embed/`) need no sign-in.
- **Legacy endpoints** (`/chat-info*`, `/prompts`, `/prompt`, `/domains*`) stay public until the cutover; set
  `CHATBOT0_LOCK_LEGACY_API=true` to make them admin-only (see DEPLOYMENT.md).

### Sign in with Google through Zer0 (the only sign-in)

smallTech staff (the Zer0 tenant `smalltech`) sign in through **Zer0**, smallTech's identity hub ("Zer0 identity
contract v1"). `CHATBOT0_ZER0_ISSUER`, `CHATBOT0_ZER0_CLIENT_ID`, `CHATBOT0_ZER0_CLIENT_SECRET` and
`CHATBOT0_ZER0_TENANT` must all be set: production and staging **refuse to start** without them; locally, without
them, nobody can sign in. `/login/` shows only **"Sign in with Google"**. It is OIDC authorization code + PKCE
(S256) with `state` and `nonce` (`GET /auth/zer0/login` -> Zer0 -> `GET /auth/zer0/callback`, code exchange with
client_secret_basic, RS256 ID token verified against Zer0's JWKS: `iss`, `aud` = client id, `exp` with 60 s
skew, `nonce`, `tenant`, `email_verified`). Then chatbot0 starts its **own** session (cookie, CSRF token and
session version). A session is valid only for a user linked to Zer0 (`users.zer0_sub`), so sessions from the old
password sign-in have ended. Code: `auth/zer0.py` (tokens and keys), `auth/staff.py` (who gets what),
`api/zer0_login.py`.

| Zer0 role for chatbot0 | chatbot0 account (smallTech tenant, found by Zer0 `sub`, else email, else created) |
|---|---|
| `admin` | admin (`is_admin`): every tenant, `/admin/` |
| `editor` | staff, not admin: the dashboard of smallTech's own websites, their leads, statuses and remarks |
| `viewer` | no web sign-in: the dashboard is a list of leads (personal data), which needs editor, as on MCP |
| none | refused ("Ask a Zer0 admin") |

The role is set again on every sign-in; a change of admin ends the user's other sessions. People are added in
Zer0, not on chatbot0's `/admin/` page; they appear there after their first sign-in. A Zer0 sign-in never takes
over an account of another tenant with the same email (refused), nor an account linked to another Zer0 user.
Logout ends chatbot0's session only (Zer0's own `/logout` signs out everywhere). Register the redirect URI
`<CHATBOT0_PUBLIC_URL>/auth/zer0/callback` in Zer0 (base: `CHATBOT0_PUBLIC_URL`, else the scheme and host of
`CHATBOT0_DASHBOARD_URL`), e.g. `https://chatbot0.smalltech.in/auth/zer0/callback`.

## MCP server (for Zer0)

`POST /mcp` is an MCP server (Streamable HTTP, stateless, JSON responses, no sessions; `GET` is 405) so the Zer0
master agent can ask about leads, chat activity and prompt configuration, and make a few confirmed changes (lead
status and notes, a site's company info and intro message). Code: `mcp_server/`.
It needs `Authorization: Bearer <token>`, compared in constant time with `CHATBOT0_MCP_TOKEN` (comma-separated
for rotation). Unset or empty: the endpoint is disabled and answers 401 to everyone. It ignores the login
session and `CHATBOT0_LOCK_LEGACY_API`, and never skips the bearer check.

| Tool | Purpose |
|---|---|
| `list_recent_leads` | Newest leads first (`limit`, default 20, max 50), by `domain`, `status`, `from`, `to`; `total` and `truncated`. Personal data: bounded list only. |
| `count_leads` | Total and per domain, status and day, same filters. No personal data. |
| `get_lead_conversation` | One lead's stored transcript by `session_id`: lead details, stored summary, message count, messages oldest first (as the dashboard shows them), cut at `max_chars` (default 6000, max 30000) and 200 messages. Personal data. |
| `get_chat_activity` | Per domain and in total (`totals`), for conversations started in [`from`, `to`): conversations, messages, visitor messages, leads with a stored email or phone, conversion rate. Busiest domains first (`limit`, default 20, max 50); `total` (domains) and `truncated`. No personal data. |
| `list_prompt_domains` | Domain keys that have prompts, with counts (`limit`, default 20, max 50; `total`, `truncated`). |
| `get_domain_prompts` | The prompts (agent type, type, text) of one domain key. |
| `prepare_sales0_handover` | One lead as a sales0 prospect payload (`handover`: name, email, phone, company (always null: not captured), country, summary as notes, `source` with session_id, domain and admin link). Sends nothing: chatbot0 has no connection to sales0, so Zer0 passes the payload to sales0 itself. Read-only. Personal data. |
| `preview_prompt_change` | Step 1 of a prompt change: `domain`, `prompt` (`company` or `intro-message`), `text`. Returns the unified diff before -> after, sizes, whether the text is now inherited from a parent, `base_hash` and `you_can_apply`. Changes nothing. |
| `set_lead_status` | **Write.** `session_id`, `status` (OPEN, CLOSED, QUALIFYING). Same service as the dashboard's status change. |
| `add_lead_note` | **Write.** `session_id`, `note` (max 2000). Appended to the lead's remarks as `[date, via Zer0, <name>] note`; earlier remarks are kept; the remarks stay within the dashboard's 5000 characters. |
| `update_prompt` | **Write.** Step 2: `domain`, `prompt`, `text` and `base_hash` from the preview (refused if the prompt changed since). Saves for that site only, through the dashboard's prompt service (1 to 20000 characters, trimmed). |

**Who is asking (Zer0 identity).** Zer0 also sends `X-Zer0-Identity: <JWT>` (RS256; keys from
`CHATBOT0_ZER0_ISSUER`'s discovery and JWKS, cached for an hour and fetched again once on an unknown `kid`; `iss`,
`aud` = `chatbot0`, `exp`/`iat` with 60 s skew, `typ` = `zer0-identity`, at most 300 s, `tenant` =
`CHATBOT0_ZER0_TENANT`). `count_leads`, `get_chat_activity`, `list_prompt_domains`, `get_domain_prompts` and
`preview_prompt_change` need the chatbot0 role `viewer` or higher; `list_recent_leads`, `get_lead_conversation`
and `prepare_sales0_handover` (personal data) and the lead changes `set_lead_status` and `add_lead_note` need
`editor`; `update_prompt` needs `admin`. A refusal is an `isError` tool result with a plain reason. **Every tool call needs a valid header**: a
call without one is refused. The log has `sub`, tenant, tool and decision, never the token. `initialize`, `ping` and `tools/list` need only the bearer.

**Writes.** Read tools carry `annotations.readOnlyHint: true`; the three write tools carry none, so Zer0 shows a
Confirm/Cancel card in Slack and calls them only after the person confirmed. Write tools declare `asker_slack_id`
(Zer0 fills it in). They use the dashboard's services (`leads.service`, `tenancy.sites`) with every tenant in reach,
like the read tools; the Zer0 role is the gate. Each result says what changed and has `url` (the lead or the
site's account on the admin page). Every write attempt logs one `[MCP-AUDIT]` line: tool, Zer0 `sub`, tenant,
`asker_slack_id`, the ids it touched (session_id and status, or domain and prompt) and the outcome (`changed`,
`unchanged`, `refused`, `failed`); never the token, the note or prompt text, or contact details.

**Conventions** (smallTech's agent standard, `zer0/spec/agent-standard.md`). Date filters are `from` and `to`: an
ISO 8601 date (midnight UTC) or date-time (UTC without an offset); `from` is inclusive, `to` exclusive. List tools
take `limit` (default 20, max 50) and return `total` (all matches) and `truncated`. An argument a tool does not
declare (e.g. the old `since`/`until`) is refused, not ignored.

Tools never call an LLM; API keys and secrets are not exposed. Errors in a tool are `isError`
results. Try it: `curl -s -X POST $URL/mcp -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json'
-d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'`. Spec: `tools0/spec/mcp.md`.

**Admin links.** Every lead carries `url` (`<base>/dashboard/?lead=<session_id>`, the leads dashboard) and
`domain_url`; every domain carries a link to the account that owns its key (`<base>/admin/#tenant-<id>`, as `url`,
or in `domain_urls` for `count_leads`). `<base>` is `CHATBOT0_PUBLIC_URL`, else the scheme and host of `CHATBOT0_DASHBOARD_URL`
(its path and query are dropped: an old value carries a secret in `?h=`). A link is left out when neither gives a
base URL, and a domain link also when no account owns the key. The dashboard does not read `?lead=` yet: the link
opens the lead list, and the lead's row opens the conversation. `/admin/` is for admins.

**What the data does not hold.** A conversation is a `chat_info` row whose visitor wrote at least once, dated by
`chat_info.created_at`. Widget opens without a message, page views and the page a chat started on are not stored,
so there is no source-page filter and the conversion rate is "conversations with a stored email or phone /
conversations" (WhatsApp chats always have a phone number). "Top questions" would need an LLM or text clustering,
so it is not offered. Leads hidden on the dashboard (`is_active = false`) are left out everywhere.

**Privacy.** Leads and transcripts are personal data. Lists are bounded and newest first (50 leads); a transcript
is one lead per call, capped in characters and messages; the count and activity tools return numbers only. Staff
remarks and the capture `metadata` (which holds the visitor's raw message) are never returned, nor are sessions
that are not leads. Nothing a tool returns is logged.

## WhatsApp

chatbot0 also answers on WhatsApp (Meta Cloud API), with the same prompts,
history, lead capture and Slack summaries as the web widget; WhatsApp chats are
tagged `channel = whatsapp` in `chat_info`. Replies are pull-only: the customer
writes first.

1. Set `CHATBOT0_SECRET_KEY` and the Zer0 settings in `.env`. To change the key later without losing the stored
   tokens, see "Rotating CHATBOT0_SECRET_KEY" in DEPLOYMENT.md (`CHATBOT0_SECRET_KEY_PREVIOUS`).
2. Sign in at `/login/` with Google (a Zer0 admin role for chatbot0) and connect a number under WhatsApp (phone number ID, domain,
   access token, app secret).
3. Paste the shown webhook URL and verify token into the Meta app (WhatsApp >
   Configuration), subscribe to `messages`, and message the number.

Code: `whatsapp/` (client, formatting, repository, service),
`api/whatsapp.py` (webhook), `whatsapp/management.py` and `api/whatsapp_connections.py` (the
connection APIs behind the dashboard's WhatsApp page).

### Template outreach

Outside the 24-hour window only an approved message template may be sent. `whatsapp.outreach.send_template(connection,
to_wa_id, template_name, language, body_params, header_params=None)` sends one, records it in `whatsapp_outbound`
(Meta's delivery statuses from the webhook update the row), makes the lead row and adds the rendered text to the chat
history, so the bot has the context when the person replies. The dashboard's "Send a template" panel is a manual test
send to one number; automation can call the same function later. Templates are read from Meta
(`GET /{waba_id}/message_templates`), cached in memory for 60 seconds and never stored. Only APPROVED templates with
numbered text placeholders (no media header, no variable button link) can be sent. The WhatsApp Business Account ID
(`waba_id`) is found from the token with `GET /debug_token` (`granular_scopes` of `whatsapp_business_management`) when
a connection is created or checked, and can be entered by hand. APIs: `GET .../<id>/templates`,
`POST .../<id>/send-template`, `GET .../<id>/outbound`; Zer0 admins for any connection, Zer0 editors for the smallTech tenant's own
(while it is enabled).

## Inbox (WhatsApp chats and human takeover)

Signed-in users read their WhatsApp chats at `/dashboard/inbox/` (the **Inbox** link in the dashboard), see the
bot's replies with their delivery status, and can take a chat over and answer as a person. Every user sees their
tenant's chats; a Zer0 admin sees all of them. The page lists chats newest first (tabs: All, Needs reply, Mine;
search by name or the last digits of a number; filter by WhatsApp number and site), refreshes by itself (list every
4 s, open thread every 3 s) and works on a phone: list, then chat, with a back arrow.

**Endpoints** (`api/inbox.py`, session cookie, `X-CSRF-Token` on every POST, tenant-scoped):

| Method and path | What it does |
|---|---|
| `GET /api/inbox/conversations` | the chat list (`view`, `q`, `connection_id`, `domain`, `cursor`, `limit`) |
| `GET /api/inbox/conversations/changes?since=` | chats changed since a cursor (the list poll) |
| `GET /api/inbox/conversations/<id>` | one chat with its latest messages |
| `GET /api/inbox/conversations/<id>/messages?before=` | earlier messages |
| `GET /api/inbox/conversations/<id>/changes?since=` | new and updated messages (the thread poll) |
| `POST /api/inbox/conversations/<id>/takeover` | `{"reason": "button" or "typing"}`: a person takes the chat |
| `POST /api/inbox/conversations/<id>/handback` | the bot takes the chat back |
| `POST /api/inbox/conversations/<id>/messages` | `{"text"}`: send a text as a person (201) |
| `POST /api/inbox/conversations/<id>/template` | `{"template", "language", "body_params", "header_params"}`: send an approved template as a person, in or outside the 24-hour window; takes the chat over (201) |
| `POST /api/inbox/conversations` | `{"connection_id", "to", "template", "language", "body_params", "header_params"}`: start a chat with a template (201), or send into the existing chat with that number (200) |
| `POST /api/inbox/conversations/<id>/media` | multipart `file` + optional `caption`: send an image or document as a person (201) |
| `GET /api/inbox/media/<message id>` | the file of a message, streamed (signed in, same tenant rule as the chat; 404 otherwise) |
| `GET /api/inbox/filters` | the numbers and sites for the filter boxes |

**Settings** (`core/config.py`, all optional):

| Variable | Default | Meaning |
|---|---|---|
| `CHATBOT0_HANDOFF_MODEL` | `CHATBOT0_LLM_MODEL` | the small, fast router0 model that decides whether a customer asks for a person |
| `CHATBOT0_HANDOFF_TIMEOUT_SECONDS` | `15` | how long that check may take; on a timeout or a bad answer the check says "no" and the chat goes on |
| `CHATBOT0_WHATSAPP_GRAPH_BASE_URL` | `https://graph.facebook.com` | where WhatsApp sends go; tests point it at a fake |

**How it works**

- **Takeover.** A chat is in `bot` or `human` mode. **Take over** (or typing a character in the reply box of a bot
  chat) switches it to `human`: the timeline gets "<name> took over" and the bot stops answering. While a person has
  the chat, a customer message is only recorded (no LLM call, no classifier, no send), the chat shows **Needs
  reply**, and Slack is alerted (at most once per 15 minutes per chat). **Hand back to bot** switches back; the bot
  then reads the whole chat, including what the person wrote.
- **The bot gate.** Before the bot sends, the message is claimed under the chat's current mode version in the
  database. A takeover that commits first wins: the bot's reply is dropped, never sent after the takeover line.
- **Person requests.** For each customer message the classifier (`inbox/handoff.py`) runs next to the bot's draft.
  When the customer asks for a person, the draft is replaced by a fixed reply (`prompts/handoff_reply.txt`: someone
  from the team will reply), the chat shows **Asked for a person** and **Needs reply**, and Slack gets an alert with
  a link to `/dashboard/inbox/?c=<id>` (to the tenant's Slack webhook if set, and to `CHATBOT0_SLACK_WEBHOOK_URL`; at most
  once per 30 minutes per chat). The chat stays in bot mode until a person takes over.
- **Delivery status.** Each message from the bot or a person shows its status in words: Sending, Accepted by
  WhatsApp, Sent, Delivered, Read, or Not delivered with Meta's reason and code. Statuses come from Meta's webhook.
- **24-hour window.** WhatsApp allows free text only within 24 hours of the customer's last message. After that the
  reply box is replaced by a "window closed" panel, and the API answers 409 to a text send.
- **Past chats.** At every start `inbox/backfill.py` imports the WhatsApp chats and bot history that existed before the
  inbox (idempotent, bounded). Those bot messages have no delivery status line.
- **Nothing is stubbed any more:** New chat, templates, and images and files (below) are all real.

**Templates (phase 2).** When the 24-hour window is closed the composer offers the template picker; **New chat**
(top of the list) starts a chat with a number by template, in human mode. Sends from the WhatsApp page's "Send a
template" panel also show in the inbox thread, as system messages, without changing the mode. When Meta refuses a send
the thread says why in plain words (`whatsapp/input.py` `SEND_HINTS`), for example 131049: "Meta did not deliver this
marketing message: it limits how many marketing messages a person gets. It usually works once the customer has
written to you in the last 24 hours, or with a Utility template." Also explained: 131047 (window closed), 131026 (not
reachable on WhatsApp), 131051 and the 132000-series (template value problems). Live test:
`test/live/test_template_journey.py`.

**Images and files (phase 3).** What a customer sends (photo, voice note, video, document, sticker) is saved in our
own private storage and shown in the thread: images inline (tap for full size), voice notes and videos in a player,
documents as a chip with a download link. Staff attach an image or document (paper clip) with an optional caption;
sending takes the chat over like a text. Files are stored under
`media/<tenant id or 0>/<chat id>/<message id>/<safe file name>` and are reachable only through
`GET /api/inbox/media/<message id>` (signed in, same tenant rule as the chat, `nosniff`, images inline only for
JPEG/PNG/GIF/WebP, everything else as a download; no public or signed URLs).

| Variable | Default | Meaning |
|---|---|---|
| `CHATBOT0_MEDIA_BUCKET` | unset | private Cloud Storage bucket (`deploy.yml` sets it per environment; the infra repository creates it). Unset: the local folder |
| `CHATBOT0_MEDIA_LOCAL_DIR` | `.media` | local folder for development and tests (git-ignored) |
| `CHATBOT0_MEDIA_MAX_BYTES` | 100 MiB | largest customer file kept; larger shows "File too large to keep" |
| `CHATBOT0_MEDIA_UPLOAD_MAX_BYTES` | 16 MiB | largest file staff can send (images: 5 MiB, Meta's limit) |

- **Sendable files:** `.jpg`/`.jpeg`/`.png` as images; `.pdf`, `.txt`, `.doc`/`.docx`, `.xls`/`.xlsx`, `.ppt`/`.pptx` as
  documents. The type comes from the file name and is checked against the file's own first bytes; anything else is
  a 400 "This file type can't be sent on WhatsApp.", and over the limit a 413, both before anything is sent.
- **Failures never touch text chat.** A customer file that could not be saved (Meta or storage trouble) shows
  "Couldn't save this file"; opening it fetches it from Meta once more. A send of a file whose storage fails answers
  502 and nothing goes to the customer.
- **Memory.** Files move in 1 MiB chunks; an upload (max 16 MiB) is spooled by the web framework and streamed to
  storage; the call to Meta (`requests`) builds its body in memory, about two copies (at most about 32 MiB per send). A download or view occupies one gunicorn thread meanwhile.
- **Local dev:** with `CHATBOT0_MEDIA_BUCKET` unset, files are written to `.media/`. Live test: `test/live/test_media_journey.py`.

Code: `inbox/` (schema, repository, service, handoff, alerts, backfill, media_store, media, media_rules), `api/inbox.py`, and the page in
`frontend/src/components/inbox/`.

### Live end-to-end tests

`test/live/test_inbox_journey.py` (HTTP) and `test/live/test_inbox_browser.py` (Playwright, at 1280x800 and 390x844)
run the real app on a local socket with the **real router0**, a fake Graph API (records every send) and a fake Slack
(`test/live/harness.py`), so no WhatsApp message is sent. They skip without `CHATBOT0_ROUTER0_API_KEY`; `REQUIRE_LIVE=1` makes
them fail instead. The browser tests need the built frontend (`npm run build` in `frontend/`).

```bash
pip install -r requirements-e2e.txt && python -m playwright install chromium
REQUIRE_LIVE=1 python -m pytest test/live --timeout=120 -p no:cacheprovider -q -rs
```

## Test Flask APIs 

If flask is rendered successfully, then test APIs by:

```bash
cd test
pytest --html=test_report.html --self-contained-html -v
```


## For Linting

Using ruff (example inside ``)
```
ruff check app.py --fix
```

## Health

`GET /health` is public (no login) and cheap, for Cloud Run, the deploy's smoke test and Zer0:
`{"status": "ok", "version": "<short sha>", "database": "connected"}`, or HTTP 503 with `"status": "error"` and
`"database": "disconnected"` when the database does not answer. `version` is `CHATBOT0_VERSION` (the deploy sets
the commit's short SHA; `dev` when unset).

## Deployment

Pushes to `staging` and `main` deploy to Cloud Run through GitHub Actions.
See [DEPLOYMENT.md](DEPLOYMENT.md).
