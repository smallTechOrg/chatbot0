"""
Every setting this app reads from the environment is declared here. Each is named CHATBOT0_<NAME> (the agent
standard); the Python name is the part after the prefix. PORT and WERKZEUG_RUN_MAIN, set by Cloud Run and Flask,
keep their names.

Nothing else calls ``os.getenv``. Modules import the name they need from this
module, so there is one place to see what is configurable, what its default is,
and what belongs in ``.env`` -- which carries values only, never definitions.
"""

import os
import re
from enum import Enum
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


def _required(name: str) -> str:
    """
    A setting with no default: .env sets it locally, and a deploy sets it from
    its GitHub environment. Startup stops when it is missing, instead of
    guessing which deployment this is.
    """
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set (see .env.example)")
    return value


def _setting(name: str) -> str:
    """The setting `name` (CHATBOT0_<NAME>, the agent standard's naming), trimmed; "" when unset."""
    return os.getenv(name, "").strip()


# ---------------------------------------------------------------------------
# Environment
# ---------------------------------------------------------------------------
# Which deployment this is: production, staging or local.
APP_ENV = _required("CHATBOT0_APP_ENV").lower()
if APP_ENV not in ("production", "staging", "local"):
    raise RuntimeError(f"CHATBOT0_APP_ENV={APP_ENV!r} is not one of production, staging, local")


def environment_label():
    """
    "Staging" or "Local" for a non-production deployment, None for production.
    Used to mark Slack messages.
    """
    return None if APP_ENV == "production" else APP_ENV.capitalize()


# The deployed commit (short SHA), set by the deploy; reported by GET /health. "dev" when unset.
CHATBOT0_VERSION = _setting("CHATBOT0_VERSION") or "dev"

# ---------------------------------------------------------------------------
# Flask
# ---------------------------------------------------------------------------
DEBUG = os.getenv("CHATBOT0_DEBUG", "False").lower() == "true"

# Only used by `python app.py`. Cloud Run runs gunicorn on $PORT (see the
# Dockerfile).
PORT = int(os.getenv("PORT", "5001"))

# Set by Werkzeug in the process that serves requests when the debug reloader
# is on. The watcher parent does not have it. See the __main__ block in app.py.
WERKZEUG_RUN_MAIN = os.getenv("WERKZEUG_RUN_MAIN") == "true"

# ---------------------------------------------------------------------------
# Frontend (the Next.js static export, see web/)
# ---------------------------------------------------------------------------
_ROOT = Path(__file__).resolve().parent.parent


def _frontend_dir() -> Path:
    """
    Where Flask finds the exported frontend. FRONTEND_DIR wins (relative paths
    start at the repo root). Otherwise frontend_out, which the Docker image
    fills, then frontend/out, which `npm run build` writes for local runs.
    """
    configured = os.getenv("CHATBOT0_FRONTEND_DIR", "").strip()
    if configured:
        path = Path(configured)
        return path if path.is_absolute() else _ROOT / path
    for candidate in ("frontend_out", "frontend/out"):
        if (_ROOT / candidate).is_dir():
            return _ROOT / candidate
    return _ROOT / "frontend_out"


FRONTEND_DIR = _frontend_dir()

# ---------------------------------------------------------------------------
# LLM (router0, see core/llm.py)
# ---------------------------------------------------------------------------
# Every LLM call goes through router0, smallTech's OpenAI-compatible LLM gateway. No other provider is supported.
ROUTER0_BASE_URL = os.getenv("CHATBOT0_ROUTER0_BASE_URL", "https://api.router0.smalltech.in/v1").strip().rstrip("/")
# This deployment's router0 token (Secret Manager chatbot0-router0-api-key / chatbot0-staging-router0-api-key).
# Unset: every LLM call fails as an outage (the visitor gets the busy reply, Slack gets one alert an hour).
ROUTER0_API_KEY = os.getenv("CHATBOT0_ROUTER0_API_KEY", "").strip()
# Model names as router0 knows them. The backup (optional) answers when the primary fails.
LLM_MODEL = os.getenv("CHATBOT0_LLM_MODEL", "").strip() or "claude-haiku-5-5"
LLM_BACKUP_MODEL = os.getenv("CHATBOT0_LLM_BACKUP_MODEL", "").strip() or None
# Seconds to wait for one LLM call.
LLM_TIMEOUT_SECONDS = float(os.getenv("CHATBOT0_LLM_TIMEOUT_SECONDS", "60"))

# Person-request detection (inbox/handoff.py): the model that decides "does this customer want a person", and the
# seconds one call may take. A slow call counts as "no", so the customer's reply is never held up for long.
HANDOFF_MODEL = os.getenv("CHATBOT0_HANDOFF_MODEL", "").strip() or LLM_MODEL
HANDOFF_TIMEOUT_SECONDS = float(os.getenv("CHATBOT0_HANDOFF_TIMEOUT_SECONDS", "15"))
# When a customer asks for a person, the bot writes its reply again with an instruction to say a team member was asked
# to join (inbox/person_request.py). Seconds that second call may take before the fixed reply is sent instead.
PERSON_REDRAFT_TIMEOUT_SECONDS = float(os.getenv("CHATBOT0_PERSON_REDRAFT_TIMEOUT_SECONDS", "20"))
# Seconds after a person request, with nobody having taken the chat over, before Slack gets ONE reminder (@channel).
PERSON_REMINDER_SECONDS = int(os.getenv("CHATBOT0_PERSON_REMINDER_SECONDS", "120"))
# How often the reminder check runs on the in-process scheduler (on Cloud Run: Cloud Scheduler calls
# POST /jobs/person-reminders instead).
PERSON_REMINDER_CHECK_SECONDS = int(os.getenv("CHATBOT0_PERSON_REMINDER_CHECK_SECONDS", "30"))
# Requests older than this never get a reminder: a reminder is only useful soon after the request, and old requests
# that were never taken over (e.g. from before reminders existed) must not all fire at once.
PERSON_REMINDER_MAX_AGE_SECONDS = int(os.getenv("CHATBOT0_PERSON_REMINDER_MAX_AGE_SECONDS", "1800"))

# Bot-loop protection (inbox/bot_loop.py): a chat that looks like two bots talking is paused. Plain counts and
# seconds, checked on the recent messages of one chat. BOT_LOOP_ENABLED=false turns the check off.
BOT_LOOP_ENABLED = os.getenv("CHATBOT0_BOT_LOOP_ENABLED", "true").lower() == "true"
# The same customer text this many times within this many minutes.
BOT_LOOP_REPEAT_COUNT = int(os.getenv("CHATBOT0_BOT_LOOP_REPEAT_COUNT", "3"))
BOT_LOOP_REPEAT_MINUTES = int(os.getenv("CHATBOT0_BOT_LOOP_REPEAT_MINUTES", "10"))
# Shorter texts never count as repeats: a waiting customer may send "hi" or "ok" several times; auto-replies are long.
BOT_LOOP_REPEAT_MIN_CHARS = int(os.getenv("CHATBOT0_BOT_LOOP_REPEAT_MIN_CHARS", "20"))
# More than this many customer messages within this many seconds.
BOT_LOOP_BURST_COUNT = int(os.getenv("CHATBOT0_BOT_LOOP_BURST_COUNT", "10"))
BOT_LOOP_BURST_SECONDS = int(os.getenv("CHATBOT0_BOT_LOOP_BURST_SECONDS", "120"))
# This many bot replies in a row, each answered by the customer within this many seconds.
BOT_LOOP_FAST_REPLIES = int(os.getenv("CHATBOT0_BOT_LOOP_FAST_REPLIES", "4"))
BOT_LOOP_FAST_SECONDS = int(os.getenv("CHATBOT0_BOT_LOOP_FAST_SECONDS", "3"))

# ---------------------------------------------------------------------------
# Chat
# ---------------------------------------------------------------------------
max_input_length = int(os.getenv("CHATBOT0_MAX_INPUT_LENGTH", "10000"))
DEFAULT_DOMAIN = os.getenv("CHATBOT0_DEFAULT_DOMAIN", "COMMON")

# ---------------------------------------------------------------------------
# Legacy public endpoints (cutover to accounts)
# ---------------------------------------------------------------------------
# When true, the old unauthenticated endpoints (GET/PATCH /chat-info, PATCH /chat-info/contact, GET /prompts,
# POST /prompt, GET/POST /domains/, GET /domains/<id>) need an admin session (401 without one, 403 for a
# non-admin). /chat, /history, the webhooks and /jobs/* are never affected. Default false: turn it on once the
# new dashboard is live and the zer0 dashboard has been retired.
LOCK_LEGACY_API = os.getenv("CHATBOT0_LOCK_LEGACY_API", "false").lower() == "true"

# Bearer token(s) for the MCP endpoint POST /mcp (Zer0 reads leads, transcripts, chat activity and
# prompts through it).
# Comma-separated to allow rotation. Unset or empty: the endpoint is disabled and answers 401 to everyone.
CHATBOT0_MCP_TOKEN = os.getenv("CHATBOT0_MCP_TOKEN", "").strip()

# ---------------------------------------------------------------------------
# Zer0 identity (auth/zer0.py; the contract is "Zer0 identity contract v1")
# ---------------------------------------------------------------------------
# Zer0 is the only sign-in: staff sign in with Google through Zer0 (/auth/zer0/login), and every MCP tool call
# needs a valid X-Zer0-Identity header. There is no password login.
# Zer0's public base URL (the token issuer `iss`, no trailing slash). Unset (allowed only when APP_ENV=local):
# nobody can sign in and every MCP tool call is refused.
CHATBOT0_ZER0_ISSUER = os.getenv("CHATBOT0_ZER0_ISSUER", "").strip().rstrip("/")
# The Zer0 tenant this deployment serves. Tokens for any other tenant are refused.
CHATBOT0_ZER0_TENANT = os.getenv("CHATBOT0_ZER0_TENANT", "smalltech").strip()
# chatbot0's OIDC client at Zer0 (client_secret_basic). /login/ offers "Sign in with Google" once the issuer,
# tenant, id and secret are all set.
CHATBOT0_ZER0_CLIENT_ID = os.getenv("CHATBOT0_ZER0_CLIENT_ID", "chatbot0").strip()
CHATBOT0_ZER0_CLIENT_SECRET = os.getenv("CHATBOT0_ZER0_CLIENT_SECRET", "").strip()


def missing_zer0_settings() -> list[str]:
    """The Zer0 settings that are unset. Sign-in and MCP identity need all of them."""
    settings = {
        "CHATBOT0_ZER0_ISSUER": CHATBOT0_ZER0_ISSUER,
        "CHATBOT0_ZER0_TENANT": CHATBOT0_ZER0_TENANT,
        "CHATBOT0_ZER0_CLIENT_ID": CHATBOT0_ZER0_CLIENT_ID,
        "CHATBOT0_ZER0_CLIENT_SECRET": CHATBOT0_ZER0_CLIENT_SECRET,
    }
    return [name for name, value in settings.items() if not value]


# A deployed chatbot0 (production, staging) does not start without Zer0: it would have no sign-in at all.
if APP_ENV != "local" and missing_zer0_settings():
    raise RuntimeError(f"{', '.join(missing_zer0_settings())} not set: Zer0 is the only sign-in (see .env.example)")

# ---------------------------------------------------------------------------
# Secrets for stored credentials and sessions
# ---------------------------------------------------------------------------
# Encrypts the credentials kept in the database (WhatsApp tokens, tenant Slack
# webhooks, the AI provider key) and signs the session cookie. Unset: nobody
# can sign in and the WhatsApp webhooks are off.
CHATBOT0_SECRET_KEY = os.getenv("CHATBOT0_SECRET_KEY", "").strip()
# Only while rotating CHATBOT0_SECRET_KEY: the old key. Stored values still
# encrypted with it stay readable, and at startup every one is re-encrypted with
# the new key (core/key_rotation.py). Remove it once that pass reports nothing
# left on the old key. Sessions are signed with the new key only.
CHATBOT0_SECRET_KEY_PREVIOUS = os.getenv("CHATBOT0_SECRET_KEY_PREVIOUS", "").strip()

# ---------------------------------------------------------------------------
# WhatsApp (Cloud API, see whatsapp/)
# ---------------------------------------------------------------------------
# Numbers, tokens and app secrets are per connection, in the database (added on
# the admin page), not here.
WHATSAPP_GRAPH_VERSION = os.getenv("CHATBOT0_WHATSAPP_GRAPH_VERSION", "v25.0").strip()
# Seconds to wait for one Graph API call.
WHATSAPP_TIMEOUT = float(os.getenv("CHATBOT0_WHATSAPP_TIMEOUT", "10"))
# Base URL of the Graph API (no trailing slash). Only tests and local runs against a fake Graph server change it.
WHATSAPP_GRAPH_BASE_URL = (
    os.getenv("CHATBOT0_WHATSAPP_GRAPH_BASE_URL", "https://graph.facebook.com").strip().rstrip("/")
)
# This service's public base URL (e.g. https://chatbot0.smalltech.in), used for every link it gives out: webhook
# URLs on the admin page (unset: the URL the page was requested on), the Zer0 sign-in redirect URI and the links in
# MCP results (mcp_server/links.py; unset there: the scheme and host of CHATBOT0_DASHBOARD_URL).
CHATBOT0_PUBLIC_URL = _setting("CHATBOT0_PUBLIC_URL").rstrip("/")

# Images and files (inbox/media_store.py). MEDIA_BUCKET names a private Cloud Storage bucket (deploy.yml sets it per
# environment; the bucket comes from the infra repository). Unset: files go to MEDIA_LOCAL_DIR (dev and tests).
MEDIA_BUCKET = os.getenv("CHATBOT0_MEDIA_BUCKET", "").strip()
MEDIA_LOCAL_DIR = os.getenv("CHATBOT0_MEDIA_LOCAL_DIR", ".media").strip() or ".media"
# Largest file kept from a customer (Meta's document limit, 100 MiB) and largest upload from staff (16 MiB, under
# Cloud Run's 32 MiB request limit).
MEDIA_MAX_BYTES = int(os.getenv("CHATBOT0_MEDIA_MAX_BYTES", str(100 * 1024 * 1024)))
MEDIA_UPLOAD_MAX_BYTES = int(os.getenv("CHATBOT0_MEDIA_UPLOAD_MAX_BYTES", str(16 * 1024 * 1024)))

# ---------------------------------------------------------------------------
# Slack (periodic summary)
# ---------------------------------------------------------------------------
# Incoming webhook for the channel that receives the periodic chat summary.
# Unset: the summary job runs and saves to the database, and skips Slack.
SLACK_WEBHOOK_URL = os.getenv("CHATBOT0_SLACK_WEBHOOK_URL")
# Seconds to wait for one webhook POST.
SLACK_TIMEOUT = float(os.getenv("CHATBOT0_SLACK_TIMEOUT", "10"))
# The dashboard the Slack message header links to. Unset: CHATBOT0_PUBLIC_URL + /dashboard/; with neither set,
# startup stops.
CHATBOT0_DASHBOARD_URL = _setting("CHATBOT0_DASHBOARD_URL") or (
    f"{CHATBOT0_PUBLIC_URL}/dashboard/" if CHATBOT0_PUBLIC_URL else ""
)
if not CHATBOT0_DASHBOARD_URL:
    raise RuntimeError("CHATBOT0_DASHBOARD_URL is not set (see .env.example)")
# How many days back the summary job looks for sessions without a summary.
# Only a cap on retries: a session is summarised once and then left alone, so
# the first run after a long outage does not go through the whole history.
SUMMARY_WINDOW_DAYS = int(os.getenv("CHATBOT0_SUMMARY_WINDOW_DAYS", "7"))

# ---------------------------------------------------------------------------
# Scheduler (see summary/scheduler.py)
# ---------------------------------------------------------------------------
# When the periodic summary job runs, as a five-field cron pattern
# (minute hour day month weekday). Default: at the start of every hour.
PERIODIC_SUMMARY_CRON = os.getenv("CHATBOT0_PERIODIC_SUMMARY_CRON", "0 * * * *")
# How many older chats (from before enquiries) one summary run classifies, one LLM call each, newest first.
SUMMARY_CLASSIFY_BATCH = int(os.getenv("CHATBOT0_SUMMARY_CLASSIFY_BATCH", "60"))
# Timezone the pattern is read in. Without this a server running in UTC
# would fire at the wrong local time.
PERIODIC_SUMMARY_TIMEZONE = os.getenv("CHATBOT0_PERIODIC_SUMMARY_TIMEZONE", "Asia/Kolkata")
# Run the job on the in-process scheduler. Keep it on for local runs. Turn it
# off on Cloud Run: an instance gets CPU only while it serves a
# request and can be stopped at any time, so a background timer there is not
# reliable. Cloud Scheduler calls POST /jobs/periodic-summary instead.
SCHEDULER_ENABLED = os.getenv("CHATBOT0_SCHEDULER_ENABLED", "true").lower() == "true"

# ---------------------------------------------------------------------------
# Job endpoints (see api/jobs.py)
# ---------------------------------------------------------------------------
# A job call must carry a Google-signed OIDC token with this audience, issued
# to one of the service accounts in JOBS_ALLOWED_INVOKERS (comma-separated).
# Leave either unset and every job call is refused.
JOBS_OIDC_AUDIENCE = os.getenv("CHATBOT0_JOBS_OIDC_AUDIENCE", "").strip()
JOBS_ALLOWED_INVOKERS = frozenset(
    e.strip().lower() for e in os.getenv("CHATBOT0_JOBS_ALLOWED_INVOKERS", "").split(",") if e.strip()
)

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
# The database on the server in DATABASE_URL, which must end with a slash.
db_name = _required("CHATBOT0_DB_NAME")
table_name = os.getenv("CHATBOT0_DB_TABLE_NAME", "chat_table")
DATABASE_URL = _required("CHATBOT0_DATABASE_URL") + db_name


def _redact_password(url: str) -> str:
    """The URL with its password replaced, for logs."""
    return re.sub(r"(://[^:/@]+:)[^/]*@", r"\1***@", url)


print("Connecting to:", _redact_password(DATABASE_URL))

# ---------------------------------------------------------------------------
# Database connection pool (see core/db_pool.py)
# ---------------------------------------------------------------------------

# The database is a small shared instance. Keep the pool small. Do not set the
# maximum to 1: one slow query then blocks all requests. Three: an open inbox
# polls the list and the thread at the same time, so with two a send or a
# webhook queued behind the polls whenever the database was slow. Two stay
# open: a new backend on the busy shared instance is the slowest thing of all.
# 3 instances x 3 = 9 of the instance's connections at most.
DB_POOL_MIN_SIZE = int(os.getenv("CHATBOT0_DB_POOL_MIN_SIZE", "2"))
DB_POOL_MAX_SIZE = int(os.getenv("CHATBOT0_DB_POOL_MAX_SIZE", "3"))

# Seconds that one attempt waits for a connection. The pool retries the connect
# in this time, so a request can wait for a database restart.
DB_POOL_TIMEOUT = float(os.getenv("CHATBOT0_DB_POOL_TIMEOUT", "5"))

# Replace old connections. A firewall or the server can close one without
# telling the client.
DB_POOL_MAX_IDLE = float(os.getenv("CHATBOT0_DB_POOL_MAX_IDLE", "300"))
DB_POOL_MAX_LIFETIME = float(os.getenv("CHATBOT0_DB_POOL_MAX_LIFETIME", "3600"))

DB_CONNECT_TIMEOUT = int(os.getenv("CHATBOT0_DB_CONNECT_TIMEOUT", "10"))

# Maximum time for one query. A busy database can accept a connection and then
# not answer. Without this limit the request waits forever.
DB_STATEMENT_TIMEOUT_MS = int(os.getenv("CHATBOT0_DB_STATEMENT_TIMEOUT_MS", "10000"))

# Maximum time to wait for a lock. Another process can hold a lock during a
# migration. Fail before the statement timeout.
DB_LOCK_TIMEOUT_MS = int(os.getenv("CHATBOT0_DB_LOCK_TIMEOUT_MS", "3000"))

# Close a transaction that stays open. get_connection usually does this.
DB_IDLE_TX_TIMEOUT_MS = int(os.getenv("CHATBOT0_DB_IDLE_TX_TIMEOUT_MS", "30000"))

# Find a server that stopped to answer. The server applies the statement
# timeout, so it cannot help here. Linux applies tcp_user_timeout. Windows
# ignores it.
DB_TCP_USER_TIMEOUT_MS = int(os.getenv("CHATBOT0_DB_TCP_USER_TIMEOUT_MS", "20000"))
DB_KEEPALIVES_IDLE = int(os.getenv("CHATBOT0_DB_KEEPALIVES_IDLE", "10"))
DB_KEEPALIVES_INTERVAL = int(os.getenv("CHATBOT0_DB_KEEPALIVES_INTERVAL", "5"))
DB_KEEPALIVES_COUNT = int(os.getenv("CHATBOT0_DB_KEEPALIVES_COUNT", "3"))

# Maximum time the pool waits between reconnect attempts. The psycopg default
# is 300s, which keeps the app down after the database comes back.
DB_RECONNECT_TIMEOUT = float(os.getenv("CHATBOT0_DB_RECONNECT_TIMEOUT", "10"))

# Retries for connection failures. The longest wait is approximately
# DB_RETRY_ATTEMPTS x DB_POOL_TIMEOUT plus the delays.
DB_RETRY_ATTEMPTS = int(os.getenv("CHATBOT0_DB_RETRY_ATTEMPTS", "3"))
DB_RETRY_BASE_DELAY = float(os.getenv("CHATBOT0_DB_RETRY_BASE_DELAY", "0.5"))
DB_RETRY_MAX_DELAY = float(os.getenv("CHATBOT0_DB_RETRY_MAX_DELAY", "4"))

# Budget for the /health probe. One attempt.
DB_HEALTH_TIMEOUT = float(os.getenv("CHATBOT0_DB_HEALTH_TIMEOUT", str(DB_POOL_TIMEOUT)))

# Shows in pg_stat_activity. It identifies this app on the shared server.
DB_APPLICATION_NAME = os.getenv("CHATBOT0_DB_APPLICATION_NAME", "chatbot0")

# Seconds that startup waits for the schema, then the number of retries.
DB_STARTUP_WAIT = float(os.getenv("CHATBOT0_DB_STARTUP_WAIT", "5"))
DB_BOOTSTRAP_ATTEMPTS = int(os.getenv("CHATBOT0_DB_BOOTSTRAP_ATTEMPTS", "600"))


class agent_type(str, Enum):
    SALES = "sales"
    GENERIC = "generic"


# Allowed statuses in dashboard
class status_type(str, Enum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"
    QUALIFYING = "QUALIFYING"
