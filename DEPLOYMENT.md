# Deployment Guide

How the Zer0 sales agent is deployed, monitored and debugged.

## Table of Contents
1. [How Deployment Works](#how-deployment-works)
2. [One-time Setup](#one-time-setup)
3. [Periodic Summary Job](#periodic-summary-job)
4. [Load Balancer](#load-balancer)
5. [Monitoring](#monitoring)
6. [Rollback](#rollback)
7. [Debugging](#debugging)
8. [Database Connections](#database-connections)
9. [Accounts, the first admin and the cutover](#accounts-the-first-admin-and-the-cutover)

## How Deployment Works

**Stack**: Flask app in a container on **Cloud Run**, served by gunicorn,
talking to the shared PostgreSQL. GitHub Actions builds and deploys it.

| Branch | Cloud Run service | GitHub environment | `APP_ENV` | `DB_NAME` | `DASHBOARD_URL` |
|---|---|---|---|---|---|
| `staging` | `zero-sales-agent-staging` | `staging` | `staging` | `staging_chat_db` | `https://zero-staging.smalltech.in/dashboard?h=...` |
| `main` | `zero-sales-agent` | `production` | `production` | `prod_chat_db` | `https://zer0.smalltech.in/dashboard?h=...` |

`APP_ENV`, `DB_NAME` and `DASHBOARD_URL` are variables of the GitHub
environment and have no default: the deploy stops before building if one is
unset, and the app does not start without them. Locally they go in
`.env` (`APP_ENV=local`, `DB_NAME=chatdb`). Slack messages from staging
and local runs start with `[Staging]` / `[Local]`; production has no marker.

**Flow** (`.github/workflows/deploy.yml`), on every push to `staging` or `main`:

1. **test** - runs `pytest` against a throwaway PostgreSQL. A red test stops the deploy.
2. **build** - `docker build` from the root `Dockerfile`, pushed to Artifact
   Registry as `<region>-docker.pkg.dev/<project>/zero-sales-agent/zero-sales-agent:<commit sha>`.
3. **deploy** - `gcloud run deploy` of a new revision **with no traffic**, tagged `candidate`.
4. **smoke test** - `GET /health` on the candidate URL must return 200
   (app up *and* database reachable). If not, the job fails and users stay on
   the previous revision.
5. **promote** - all traffic moves to the new revision.
6. **schedule** - the Cloud Scheduler job for the periodic summary is created
   or updated to point at the service (see below).

The first deploy of a service has nothing to protect, so it goes straight to
100% traffic; steps 3 and 5 apply from the second deploy on.

You can re-run a deploy by hand: Actions → *Deploy to Cloud Run* → *Run workflow*, pick the branch.

**Configuration**

- **Secrets** come from Secret Manager, mounted as environment variables by
  Cloud Run - nothing is written to disk and there is no `.env` in the image:

  | Env var | Secret Manager secret |
  |---|---|
  | `ROUTER0_API_KEY` | `chatbot0-router0-api-key` (production) / `chatbot0-staging-router0-api-key` (staging); mounted only once the secret has a version |
  | `DATABASE_URL` | `POSTGRES_URL` |
  | `SLACK_WEBHOOK_URL` | `SLACK_WEBHOOK_URL` |
  | `CHATBOT0_SECRET_KEY` | `CHATBOT0_SECRET_KEY` |
  | `CHATBOT0_ADMIN_PASSWORD` | `CHATBOT0_ADMIN_PASSWORD` |
  | `CHATBOT0_MCP_TOKEN` | `CHATBOT0_MCP_TOKEN` |
  | `CHATBOT0_ZER0_CLIENT_SECRET` | `CHATBOT0_ZER0_CLIENT_SECRET` (only when `CHATBOT0_ZER0_ISSUER` is set) |

  `CHATBOT0_SECRET_KEY` encrypts the WhatsApp tokens stored in the database
  and signs the admin login. **Do not rotate it casually**: stored tokens
  become unreadable and must be re-entered on the admin page.
  `CHATBOT0_ADMIN_PASSWORD` is the one-time setup password for the first admin account (`/login/`, "First-time setup"); read it with
  `gcloud secrets versions access latest --secret CHATBOT0_ADMIN_PASSWORD`.

  `CHATBOT0_MCP_TOKEN` is the bearer token(s) (comma-separated, for rotation) Zer0 sends to `POST /mcp`. Create the
  secret in each project **before** the first deploy that mounts it (`openssl rand -hex 32 | gcloud secrets create
  CHATBOT0_MCP_TOKEN --data-file=-`), and grant the runtime service account `secretAccessor`
  (`scripts/gcp_setup.sh` grants it, once the secret exists). With an empty value the endpoint is off and answers 401.

  The admin links in MCP results use the scheme and host of `DASHBOARD_URL` (path and query are dropped) with the
  routes `/dashboard/` and `/admin/`, so they are right only when `DASHBOARD_URL` points at the chatbot0 host
  (`https://chatbot0.smalltech.in/dashboard/`, see "Slack links" below). While it still points at the zer0 host,
  set `PUBLIC_BASE_URL` (the deploy does not set it today), which wins.

  A new secret version is picked up by the next deploy (or new instance).
- **Plain settings** (`APP_ENV`, `DB_NAME`, `DASHBOARD_URL`, `SCHEDULER_ENABLED=false`, the job auth
  settings, `ROUTER0_BASE_URL`, `LLM_MODEL`, ...) are written by the *Write service
  environment* step of the workflow. Every setting and its default is
  declared in `core/config.py`; `.env.example` lists them.
- **Sizing**: 1 vCPU, 1 GiB, 8 concurrent requests per instance (= gunicorn's
  8 threads; `CLOUD_RUN_CONCURRENCY` to change it), 900s request timeout. Instances kept warm come from the
  environment's `CLOUD_RUN_MIN_INSTANCES`; both are `0`, so the first request
  after a quiet spell waits for a cold start.
  `max-instances` is 3 (`CLOUD_RUN_MAX_INSTANCES` to change it): every
  instance opens up to `DB_POOL_MAX_SIZE` (2) connections, so the shared
  database sees at most 6 from each service.

**GitHub settings used by the workflow**

| Where | Name | Notes |
|---|---|---|
| Variable in the `staging` and `production` environments | `GCP_PROJECT` | `ai-agent-boilerplate0` |
| Secret (preferred) or variable in the `staging` and `production` environments | `GCP_SA_KEY` | JSON key of `github-deployer@`. The workflow uses the secret when it exists, and the variable otherwise (see below) |
| Variable in the `staging` and `production` environments | `APP_ENV` | `staging` / `production` |
| Variable in the `staging` and `production` environments | `DB_NAME` | `staging_chat_db` / `prod_chat_db` |
| Variable in the `staging` and `production` environments | `DASHBOARD_URL` | the dashboard the Slack summary links to |
| Repository variable (optional) | `GCP_REGION` | default `us-central1` |
| Variable in the `staging` and `production` environments | `CLOUD_RUN_MIN_INSTANCES` | `0` on both: scale to zero when idle |
| Repository variable (optional) | `CLOUD_RUN_MAX_INSTANCES` | default `3` |
| Repository variable (optional) | `VPC_NETWORK`, `VPC_SUBNET` | default `default`; `none` turns VPC egress off |
| Repository variable (optional) | `PERIODIC_SUMMARY_CRON` | default `0 * * * *` (Asia/Kolkata) |
| Repository variable (optional) | `CLOUD_RUN_CONCURRENCY` | default `8`; keep it equal to gunicorn's `--threads` |
| Repository variable | `CLOUD_SCHEDULER_ENABLED` | the summary job runs only when this is `true`; paused otherwise |
| Repository or environment variable (optional) | `LLM_MODEL`, `LLM_BACKUP_MODEL` | router0 model names; default `claude-haiku-5-5`, no backup |
| Repository variable (optional) | `ROUTER0_BASE_URL` | default `https://api.router0.smalltech.in/v1` |

**Moving `GCP_SA_KEY` from a variable to a secret (owner step).** A variable is shown in plain text to anyone
with access to the repository settings; a secret is not. The workflow reads `secrets.GCP_SA_KEY || vars.GCP_SA_KEY`
(for the credentials and for the "is it set" check), so nothing changes until the secret exists, and nothing
breaks when it does. For each of the `staging` and `production` environments:

1. Settings > Environments > *environment* > Environment secrets > Add secret, name `GCP_SA_KEY`, value the same JSON key.
2. Push to `staging` and watch the deploy go green (the secret now wins over the variable).
3. Only then delete the `GCP_SA_KEY` variable from that environment.

Agents never create or delete these.

**LLM: router0 only.** Every LLM call (chat reply, lead capture, summaries) goes through router0, smallTech's
OpenAI-compatible LLM gateway (`ROUTER0_BASE_URL`, default `https://api.router0.smalltech.in/v1`), with the
deployment's router0 token (`ROUTER0_API_KEY`) and the models `LLM_MODEL` / `LLM_BACKUP_MODEL` (router0 names).
router0 picks the upstream provider and keeps the cost ledger. There is no other provider (Groq, OpenAI, Gemini and
OpenRouter were removed, SMA-120) and no per-app provider setting (the old /admin/ "AI provider" form is gone; the
`ai_provider_settings` table, if present, is no longer read).

The token is created by a person on the router0 dashboard (Keys) and added as a version of
`chatbot0-router0-api-key` (production) or `chatbot0-staging-router0-api-key` (staging), never printed:
`gcloud secrets versions add chatbot0-router0-api-key --data-file=-`. The deploy mounts it only once the secret has an
enabled version; redeploy after adding one. Without a token every LLM call fails as an outage: the visitor gets the
busy reply and Slack gets one alert an hour.

## One-time Setup

Run once per GCP project, as a project Owner:

```bash
PROJECT_ID=ai-agent-boilerplate0 REGION=us-central1 \
DEPLOY_SA=github-deployer@ai-agent-boilerplate0.iam.gserviceaccount.com \
./scripts/gcp_setup.sh
```

(Done for `ai-agent-boilerplate0` on 4 Nov 2026.)

It enables the Cloud Run, Artifact Registry, Cloud Scheduler and Secret
Manager APIs, creates the `zero-sales-agent` image repository, and creates two
service accounts:

- `zero-sales-agent-run@` - what the service runs as. Can read the app secrets, nothing else.
- `zero-scheduler@` - what Cloud Scheduler signs its calls as. Has no roles at all;
  the app trusts it by email.

and gives the deploy account `run.admin`, `artifactregistry.writer`,
`cloudscheduler.admin`, and *act as* on those two accounts. The script is
safe to run again.

`staging` deploys with the `staging` GitHub environment and `main` with
`production`. A variable set on an environment overrides the repository
variable of the same name. To gate production deploys behind an approval, add
*required reviewers* to `production`.

### Database access

The database is the Cloud SQL instance `ai-agent-db`, on a private IP only.
The service reaches it through Direct VPC egress on the `default`
network/subnet (private ranges only; router0 and Slack go out directly), the same
way the project's other Cloud Run services do. `POSTGRES_URL` holds the
private IP. If the database cannot be reached, the deploy fails at the smoke
test and no traffic moves.

## Periodic Summary Job

Cloud Run only gives an instance CPU while it serves a request and can stop
it at any time, so an in-process timer is not reliable there. Instead:

```
Cloud Scheduler ──(hourly, OIDC token)──▶ POST /jobs/periodic-summary ──▶ periodic_summary()
```

- `SCHEDULER_ENABLED=false` on Cloud Run turns the in-process timer off.
  Locally it is still on by default, so `python app.py` behaves as before.
- The job is `zero-sales-agent[-staging]-periodic-summary`, in the same
  region, cron `0 * * * *` in Asia/Kolkata. The workflow creates or updates it
  on every deploy, so the schedule lives in the repo, not in the console.
- **Paused by default**: the job runs only if the repository variable
  `CLOUD_SCHEDULER_ENABLED` is `true`. Each deploy pauses or resumes it to
  match, and fails if it cannot. Pausing or resuming by hand in the console
  is undone by the next deploy.
- **Auth**: the service is public (the chat widget calls it from browsers), so
  the endpoint checks the token itself (`api/jobs.py`): a Google-signed
  OIDC token, audience `JOBS_OIDC_AUDIENCE` (`<service>-jobs`), email in
  `JOBS_ALLOWED_INVOKERS` (`zero-scheduler@`). Anything else gets 401.
  With either setting unset, every call is refused.
- **One run at a time**: the run holds a PostgreSQL advisory lock on a
  dedicated connection, so a manual run or a second instance cannot overlap
  it; an overlapping call answers 409 and does nothing.
- **Responses**: 200 with counts only (no visitor data), 409 already
  running, 500 the run failed, 503 database unreachable. Failed sessions are
  retried on the next run anyway.

Run it now, without waiting for the hour:

```bash
gcloud scheduler jobs run zero-sales-agent-staging-periodic-summary --location us-central1
```

## Load Balancer

The browser calls the API on `api.smalltech.in` / `api-staging.smalltech.in`
(also under `/zero/`). The shared HTTPS load balancer `staging-lb` (url map
`https-staging`) routes them to the Cloud Run services through the serverless
NEGs `zero-sales-agent-neg` / `zero-sales-agent-staging-neg` and the backend
services `zero-sales-agent-bes` / `zero-sales-agent-staging-bes`. The load
balancer also serves other apps (webscraper, hashtaglocal, ir-agent): change
only the Zer0 backend services. `zer0.smalltech.in` /
`zero-staging.smalltech.in` are the dashboards (GitHub Pages / Vercel).

## Monitoring

**GitHub Actions**: Actions tab → *Deploy to Cloud Run*. Each run's summary
shows the service URL and the image.

**Health check**:
```bash
curl https://<service-url>/health
# the frontend (built into the image): expect 200 and a <title>
curl -s https://<service-url>/pricing/ | grep -o '<title>[^<]*'
curl -s -o /dev/null -w '%{http_code}\n' https://<service-url>/embed.js
# 200 when the database is reachable, 503 when it is not:
# {"message":"Hello World","database":"connected","pool":{...}}
```

The probe runs through the same connection pool the chat and prompt endpoints
use, so a green health check means those endpoints can reach the database too.
`database: disconnected` with the app still answering is the expected state
during a database outage - the app stays up and reconnects by itself.

**Logs** (everything the app prints goes to Cloud Logging):
```bash
gcloud run services logs tail zero-sales-agent --region us-central1        # live
gcloud run services logs read zero-sales-agent --region us-central1 --limit 200
```
Or Cloud Console → Cloud Run → service → *Logs*. Metrics (requests, latency,
instances, memory) are on the *Metrics* tab.

**Summary job**: Cloud Console → Cloud Scheduler shows the last run and its
HTTP status; the details are in the service logs under `[JOBS]` and
`[PERIODIC_SUMMARY]`.

## Rollback

Every deploy is a revision, and the previous ones stay available:

```bash
gcloud run revisions list --service zero-sales-agent --region us-central1
gcloud run services update-traffic zero-sales-agent --region us-central1 \
  --to-revisions <revision-name>=100
```

The next push to the branch deploys normally again and moves traffic to it.
Or revert the commit and let the workflow deploy the revert.

## Debugging

**Deploy fails**

| Step | Usual cause |
|---|---|
| test | A real test failure - run `pytest` locally |
| Build and push image | Artifact Registry repo missing (run `gcp_setup.sh`) or `artifactregistry.writer` missing |
| Deploy to Cloud Run | `run.admin` / *act as* on `zero-sales-agent-run@` missing; a secret missing or not readable by the runtime account |
| Smoke test | The revision starts but `/health` is not 200: almost always the database is not reachable from Cloud Run (see *Database access*). The step prints the `/health` body |
| Cloud Scheduler | `cloudscheduler.admin` or *act as* on `zero-scheduler@` missing |

**App not starting** - the revision's logs show the traceback:
```bash
gcloud run services logs read zero-sales-agent-staging --region us-central1 --limit 100
```

**Run the production image locally**
```bash
docker build -t zero .
docker run --rm -p 8080:8080 \
  -e APP_ENV=local -e DB_NAME=chatdb -e SCHEDULER_ENABLED=false \
  -e DASHBOARD_URL=http://localhost:3001/dashboard \
  -e DATABASE_URL=postgresql://postgres:postgres@host.docker.internal:5432/ \
  -e ROUTER0_API_KEY=... zero
curl localhost:8080/health
```

**Summary job returns 401** - the scheduler job's audience or service account
does not match the service's `JOBS_OIDC_AUDIENCE` / `JOBS_ALLOWED_INVOKERS`.
Re-running the deploy sets both sides again. The log line `[JOBS] periodic
summary refused: ...` says which check failed.

## Database Connections

The app does not need a restart after a PostgreSQL restart. All database access
goes through a connection pool that validates connections before use and
retries on failure, so the API recovers on its own within a few seconds. If it
does not, the database is still unreachable - check the server, not the app.

The pool tests each connection as it hands it out, so the `/health` probe
already replaces what a restart closed - it goes through the pool like any
other request. A background thread also calls the pool's `check()` every
`DB_CHECK_INTERVAL` seconds, as a backstop for when no probe is running. At
300s it costs about 576 empty statements a day.

**The app also starts when the database is down.** Startup waits
`DB_STARTUP_WAIT` seconds for the schema, then serves regardless, so `/health`
answers 503 within seconds rather than the process hanging. A background thread
keeps retrying and creates the schema as soon as the database appears - watch
for `Database schema ready` in the logs.

Measured behaviour during a full outage:

| | Database down | After it returns |
|---|---|---|
| `/health` | 503 in ~5s, `"database":"disconnected"` | green ~10s later |
| Other endpoints | 500 in ~16s (the retry budget) | normal, single-digit ms |
| The process | stays up and answering | no restart needed |

```bash
# What the app itself thinks:
curl -s https://<service-url>/health | python3 -m json.tool
gcloud logging read 'resource.type="cloud_run_revision"
  AND resource.labels.service_name="zero-sales-agent"
  AND textPayload=~"Database unreachable|lost connection|reconnect"' \
  --limit 50 --freshness 1h
```

**Connection pool settings.** Every environment-driven setting in this app is
declared in `core/config.py` with its default; `.env` carries values only. See
`.env.example` for the full list. The ones that matter most:

| Variable | Default | Purpose |
|---|---|---|
| `DB_POOL_MIN_SIZE` | 1 | Connections kept open |
| `DB_POOL_MAX_SIZE` | 2 | Ceiling on concurrent connections |
| `DB_POOL_TIMEOUT` | 5 | Seconds one attempt waits for a working connection |
| `DB_RETRY_ATTEMPTS` | 3 | Attempts before a request gives up |
| `DB_RECONNECT_TIMEOUT` | 10 | Caps the pool's background reconnect backoff |
| `DB_POOL_MAX_IDLE` | 300 | Recycle connections idle this long |
| `DB_POOL_MAX_LIFETIME` | 3600 | Recycle connections older than this |
| `DB_HEALTH_TIMEOUT` | 5 | Budget for the `/health` probe |
| `DB_CHECK_INTERVAL` | 300 | Seconds between pool checks; 0 disables them |
| `DB_STARTUP_WAIT` | 5 | Seconds startup waits for the schema before serving anyway |
| `DB_STATEMENT_TIMEOUT_MS` | 10000 | Ceiling on one query, so an overloaded DB cannot park a request |
| `DB_LOCK_TIMEOUT_MS` | 3000 | Fail fast when another process holds a lock |
| `DB_IDLE_TX_TIMEOUT_MS` | 30000 | Backstop against a transaction pinning a connection |
| `DB_TCP_USER_TIMEOUT_MS` | 20000 | Detects a server that went silent (Linux only) |

Worst case a request waits during a full outage is roughly
`DB_RETRY_ATTEMPTS x DB_POOL_TIMEOUT` plus backoff (about 16s by default).

`DB_POOL_MAX_SIZE` is 2 on purpose: the database is a shared cloud instance, so
the app stays a light tenant rather than sizing for its own peak. Two is enough
because no request holds a connection across the LLM call - every borrow is one
query lasting milliseconds. Measured on this app, 50 simultaneous visitors
(350 requests) complete in about 1s against 2 connections, and extra callers
queue rather than fail.

**If another process holds a lock** (a migration, a manual `ALTER TABLE`, or
another app), the app's own queries block on it. With only two pooled
connections, two blocked queries take the whole app out. `DB_LOCK_TIMEOUT_MS`
caps that at 3s rather than letting it consume the full 10s statement budget.

A lock timeout raises `LockNotAvailable` (SQLSTATE 55P03), which is excluded
from retries along with `QueryCanceled` (57014): retrying would wait again on a
lock someone else still holds, costing the full retry budget instead of the
timeout. Measured against an `ACCESS EXCLUSIVE` lock, a blocked query fails
after 3.1s on one attempt, and the pool recovers as soon as the lock is
released.

**If the database is reachable but not answering** (an overloaded shared
instance: connections succeed, queries do not return), `DB_STATEMENT_TIMEOUT_MS`
caps each query at 10s and the request fails rather than parking forever. A
statement that hits that ceiling is deliberately **not** retried - re-running a
query against a database that is already struggling is how a slow database
becomes a down one. Look for `canceling statement due to statement timeout` in
the logs; it means the database needs attention, not the app.

**Before raising or lowering it**, note the constraint that makes 2 safe: no
request may hold two connections at once. Two such requests would take one
connection each and then wait on each other. `test_db_pool.py` enforces this,
and `db_pool` logs a warning with a stack trace if it ever happens at runtime.
Lowering to 1 is not advised - a queued request would then sit behind any slow
query with nothing else to run on.

---
*Last Updated: Nov 2026*

## Accounts, the first admin and the cutover

Accounts need `CHATBOT0_SECRET_KEY` (it signs the session cookie and encrypts WhatsApp credentials; never
rotate it, stored tokens become unreadable). Without it sign-in answers 503.

**First admin (once per environment):** open `<service URL>/login/`, choose "First-time setup", enter
`CHATBOT0_ADMIN_PASSWORD` (the Secret Manager value), your email and a new password (10+ characters).
That creates an admin in the smallTech tenant, and only works while no admin exists. Then sign in, open
`/admin/` and enable the accounts that should be live. New sign-ups stay on a trial (default 20
conversations) until enabled; Slack's sign-up message tells you when one arrives.

**Invites and resets:** `/admin/` creates one-time links (`/accept/?token=...`) to send by hand. A reset
signs the user out everywhere.

**Slack links:** the summary's header links to `DASHBOARD_URL`. Set it to
`https://chatbot0.smalltech.in/dashboard/` (staging: `<staging URL>/dashboard/`):
`gh variable set DASHBOARD_URL --env production --body https://chatbot0.smalltech.in/dashboard/`.

**Cutover order (production):**
1. Create the admin and enable the accounts above; check `/dashboard/` shows your leads.
2. Set `DASHBOARD_URL` as above.
3. Merge the zer0-frontend-web PR that turns zer0's `/embed.js` into a stub loader and forwards its
   `/dashboard` and `/embed` to chatbot0. Only after production serves `/embed.js` and `/embed/` and the
   new dashboard works (live customer widgets load from that repo).
4. `gh variable set LOCK_LEGACY_API --env production --body true`, then re-run the deploy. The old public
   endpoints (`/chat-info*`, `/prompts`, `/prompt`, `/domains*`) then need an admin session (401/403);
   `/chat`, `/history`, the webhooks and `/jobs/*` are unaffected. Set it back to `false` to undo.

## Zer0 identity (staff sign-in and MCP identity)

Off until `CHATBOT0_ZER0_ISSUER` is set; with it unset the deploy and the app behave exactly as before. To turn
it on for an environment (staging first):

1. In Zer0, register the OIDC client `chatbot0` with the redirect URI `<PUBLIC_BASE_URL>/auth/zer0/callback`
   (production: `https://chatbot0.smalltech.in/auth/zer0/callback`; staging: `<staging URL>/auth/zer0/callback`)
   and give smallTech staff their chatbot0 roles (admin, editor; viewer has no web access).
2. Store the client secret **before** the variable below, or the deploy fails mounting it:
   `printf %s "$SECRET" | gcloud secrets create CHATBOT0_ZER0_CLIENT_SECRET --data-file=-`, then run
   `scripts/gcp_setup.sh` again (it grants the runtime account `secretAccessor`; it skips the secret until it
   exists).
3. Set the GitHub environment variables and re-run the deploy:
   `gh variable set CHATBOT0_ZER0_ISSUER --env staging --body https://zer0-870371939888.us-central1.run.app`
   (no trailing slash). Optional: `CHATBOT0_ZER0_TENANT` (default `smalltech`), `CHATBOT0_ZER0_CLIENT_ID`
   (default `chatbot0`), `CHATBOT0_REQUIRE_IDENTITY` (default `false`; `true` refuses MCP tool calls without a
   valid `X-Zer0-Identity`), `CHATBOT0_LEGACY_LOGIN` (default `false`; `true` lets smallTech staff use passwords
   again, break-glass). Set `PUBLIC_BASE_URL` so the redirect URI matches what Zer0 has registered.
4. Check: `/login/` shows "Sign in with Google (smallTech staff)"; a staff sign-in lands on `/admin/` (Zer0 admin)
   or `/dashboard/` (editor). Customer accounts still sign in with email + password.

Rollback: unset `CHATBOT0_ZER0_ISSUER` and re-run the deploy (staff passwords work again), or set
`CHATBOT0_LEGACY_LOGIN=true` to keep both.

## WhatsApp

Each WhatsApp business number is a *connection* added on
`<service URL>/dashboard/whatsapp/`: phone number ID, domain, access
token and app secret (both stored encrypted). The page then shows the
connection's own webhook URL (`/whatsapp/webhook/<id>`) and verify token to
paste into Meta (WhatsApp > Configuration > Webhook; subscribe to `messages`).
Nothing is configured at deploy time, so adding or changing a number needs no
deploy or restart. Prompts come from the connection's domain, inheriting from
its parent domain as on the web.
