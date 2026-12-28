# Deployment Guide

How the Zer0 sales agent is deployed, monitored and debugged.

## Table of Contents
1. [How Deployment Works](#how-deployment-works)
2. [One-time Setup](#one-time-setup)
3. [Periodic Summary Job](#periodic-summary-job)
4. [Load Balancer](#load-balancer)
5. [Monitoring](#monitoring)
6. [Rollback](#rollback)
7. [Rotating CHATBOT0_SECRET_KEY](#rotating-chatbot0_secret_key)
8. [Debugging](#debugging)
9. [Database Connections](#database-connections)
10. [Accounts and the cutover](#accounts-and-the-cutover)

## How Deployment Works

**Stack**: Flask app in a container on **Cloud Run**, served by gunicorn,
talking to the shared PostgreSQL. GitHub Actions builds and deploys it.

| Branch | Cloud Run service | GitHub environment | `APP_ENV` | `DB_NAME` | `DASHBOARD_URL` |
|---|---|---|---|---|---|
| `staging` | `chatbot0-staging` | `staging` | `staging` | `staging_chat_db` | `https://zero-staging.smalltech.in/dashboard?h=...` |
| `main` | `chatbot0` | `production` | `production` | `prod_chat_db` | `https://chatbot0.smalltech.in/dashboard/` |

`APP_ENV`, `DB_NAME` and `DASHBOARD_URL` (or `PUBLIC_BASE_URL`) are settings of the GitHub
environment and have no default: the deploy stops before building if one is
unset, and the app does not start without them. The deploy hands the URLs to the app under the agent standard's
names: `PUBLIC_BASE_URL` (or the variable `CHATBOT0_PUBLIC_URL`, which wins) becomes `CHATBOT0_PUBLIC_URL`, the
secret `DASHBOARD_URL` becomes `CHATBOT0_DASHBOARD_URL` (empty: `CHATBOT0_PUBLIC_URL` + `/dashboard/`), and
`CHATBOT0_VERSION` is the commit's short SHA. Every setting the app reads is named `CHATBOT0_<NAME>`; the GitHub
variable and secret names in this page keep their short names (`APP_ENV` becomes `CHATBOT0_APP_ENV`, `DB_NAME`
becomes `CHATBOT0_DB_NAME`, and so on). Locally they go in
`.env` (`CHATBOT0_APP_ENV=local`, `CHATBOT0_DB_NAME=chatdb`). Slack messages from staging
and local runs start with `[Staging]` / `[Local]`; production has no marker.

**Flow** (`.github/workflows/deploy.yml`), on every push to `staging` or `main`:

1. **test** - runs `pytest` against a throwaway PostgreSQL. A red test stops the deploy.
2. **build** - `docker build` from the root `Dockerfile`, pushed to Artifact
   Registry as `<region>-docker.pkg.dev/<project>/chatbot0/chatbot0:<commit sha>`.
3. **deploy** - `gcloud run deploy` of a new revision **with no traffic**, tagged `candidate`.
4. **smoke test** - `GET /health` on the candidate URL must return 200 with this commit's `version`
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
  | `CHATBOT0_ROUTER0_API_KEY` | `chatbot0-router0-api-key` (production) / `chatbot0-staging-router0-api-key` (staging); mounted only once the secret has a version |
  | `CHATBOT0_DATABASE_URL` | `POSTGRES_URL` |
  | `CHATBOT0_SLACK_WEBHOOK_URL` | `CHATBOT0_SLACK_WEBHOOK_URL` |
  | `CHATBOT0_SECRET_KEY` | `CHATBOT0_SECRET_KEY` |
  | `CHATBOT0_MCP_TOKEN` | `CHATBOT0_MCP_TOKEN` |
  | `CHATBOT0_ZER0_CLIENT_SECRET` | `CHATBOT0_ZER0_CLIENT_SECRET` (required: Zer0 is the only sign-in) |
  | `CHATBOT0_SECRET_KEY_PREVIOUS` | `CHATBOT0_SECRET_KEY_PREVIOUS` (only while rotating; mounted only when the secret exists) |

  `CHATBOT0_SECRET_KEY` encrypts the credentials stored in the database (WhatsApp tokens and tenant Slack webhooks) and signs the session cookie. **Never just replace it**: values encrypted with the old key
  become unreadable. Follow [Rotating CHATBOT0_SECRET_KEY](#rotating-chatbot0_secret_key), which keeps them
  readable and moves them to the new key.
  There is no admin password: sign-in is Google through Zer0 only (see "Zer0 identity" below).

  `CHATBOT0_MCP_TOKEN` is the bearer token(s) (comma-separated, for rotation) Zer0 sends to `POST /mcp`. Create the
  secret in each project **before** the first deploy that mounts it (`openssl rand -hex 32 | gcloud secrets create
  CHATBOT0_MCP_TOKEN --data-file=-`), and grant the runtime service account `secretAccessor`
  (`scripts/gcp_setup.sh` grants it, once the secret exists). With an empty value the endpoint is off and answers 401.

  The admin links in MCP results use `CHATBOT0_PUBLIC_URL` (from the `PUBLIC_BASE_URL` variable; production:
  `https://chatbot0.smalltech.in`) with the routes `/dashboard/` and `/admin/`; without it, the scheme and host of
  `CHATBOT0_DASHBOARD_URL` (path and query are dropped).

  A new secret version is picked up by the next deploy (or new instance).
- **Plain settings** (`CHATBOT0_APP_ENV`, `CHATBOT0_DB_NAME`, `CHATBOT0_PUBLIC_URL`, `CHATBOT0_DASHBOARD_URL`, `CHATBOT0_VERSION`,
  `CHATBOT0_SCHEDULER_ENABLED=false`, the job auth
  settings, `CHATBOT0_ROUTER0_BASE_URL`, `CHATBOT0_LLM_MODEL`, ...) are written by the *Write service
  environment* step of the workflow. Every setting and its default is
  declared in `core/config.py`; `.env.example` lists them.
- **Sizing**: 1 vCPU, 1 GiB, 8 concurrent requests per instance (= gunicorn's
  8 threads; `CLOUD_RUN_CONCURRENCY` to change it), 900s request timeout. Instances kept warm come from the
  environment's `CLOUD_RUN_MIN_INSTANCES`; both are `0`, so the first request
  after a quiet spell waits for a cold start.
  `max-instances` is 3 (`CLOUD_RUN_MAX_INSTANCES` to change it): every
  instance opens up to `CHATBOT0_DB_POOL_MAX_SIZE` (3) connections, so the shared
  database sees at most 9 from each service.

**GitHub settings used by the workflow**

| Where | Name | Notes |
|---|---|---|
| Variable in the `staging` and `production` environments | `GCP_PROJECT` | `ai-agent-boilerplate0` |
| Variable in the `staging` and `production` environments | `APP_ENV` | `staging` / `production` |
| Variable in the `staging` and `production` environments | `DB_NAME` | `staging_chat_db` / `prod_chat_db` |
| Variable in the `staging` and `production` environments | `PUBLIC_BASE_URL` | the public base URL (production `https://chatbot0.smalltech.in`); the app gets it as `CHATBOT0_PUBLIC_URL`. A `CHATBOT0_PUBLIC_URL` variable wins when set |
| Secret in the `staging` and `production` environments | `DASHBOARD_URL` | the dashboard the Slack summary links to (a secret: it carries an access query string); the app gets it as `CHATBOT0_DASHBOARD_URL`. Optional when the public URL is set |
| Repository variable (optional) | `GCP_REGION` | default `us-central1` |
| Variable in the `staging` and `production` environments | `CLOUD_RUN_MIN_INSTANCES` | `0` on both: scale to zero when idle |
| Repository variable (optional) | `CLOUD_RUN_MAX_INSTANCES` | default `3` |
| Repository variable (optional) | `VPC_NETWORK`, `VPC_SUBNET` | default `default`; `none` turns VPC egress off |
| Repository variable (optional) | `PERIODIC_SUMMARY_CRON` | default `0 * * * *` (Asia/Kolkata) |
| Repository variable (optional) | `CLOUD_RUN_CONCURRENCY` | default `8`; keep it equal to gunicorn's `--threads` |
| Repository variable | `CLOUD_SCHEDULER_ENABLED` | the summary job runs only when this is `true`; paused otherwise |
| Repository or environment variable (optional) | `LLM_MODEL`, `LLM_BACKUP_MODEL` | router0 model names; default `claude-haiku-5-5`, no backup |
| Repository variable (optional) | `ROUTER0_BASE_URL` | default `https://api.router0.smalltech.in/v1` |

**Google Cloud access is keyless.** The workflow signs in through Workload Identity Federation (provider
`chatbot0-github` in the infra repo, allowed for pushes and manual runs on `main` and `staging`) as
`zer0-deployer@`. No key is stored in GitHub. This repository is public and so are its Actions logs: never put a
credential in a GitHub *variable* (variables are printed in logs), and never print `env.yaml` (the deploy prints only
its names).

Agents never create or delete these.

**LLM: router0 only.** Every LLM call (chat reply, lead capture, summaries) goes through router0, smallTech's
OpenAI-compatible LLM gateway (`CHATBOT0_ROUTER0_BASE_URL`, default `https://api.router0.smalltech.in/v1`), with the
deployment's router0 token (`CHATBOT0_ROUTER0_API_KEY`) and the models `CHATBOT0_LLM_MODEL` / `CHATBOT0_LLM_BACKUP_MODEL` (router0 names).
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
DEPLOY_SA=zer0-deployer@ai-agent-boilerplate0.iam.gserviceaccount.com \
./scripts/gcp_setup.sh
```

(Done for `ai-agent-boilerplate0` on 4 Nov 2026.)

It enables the Cloud Run, Artifact Registry, Cloud Scheduler and Secret
Manager APIs, creates the `chatbot0` image repository, and creates two
service accounts:

- `chatbot0-run@` - what the service runs as. Can read the app secrets, nothing else.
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

- `CHATBOT0_SCHEDULER_ENABLED=false` on Cloud Run turns the in-process timer off.
  Locally it is still on by default, so `python app.py` behaves as before.
- The job is `chatbot0[-staging]-periodic-summary`, in the same
  region, cron `0 * * * *` in Asia/Kolkata. The workflow creates or updates it
  on every deploy, so the schedule lives in the repo, not in the console.
- **Paused by default**: the job runs only if the repository variable
  `CLOUD_SCHEDULER_ENABLED` is `true`. Each deploy pauses or resumes it to
  match, and fails if it cannot. Pausing or resuming by hand in the console
  is undone by the next deploy.
- **Auth**: the service is public (the chat widget calls it from browsers), so
  the endpoint checks the token itself (`api/jobs.py`): a Google-signed
  OIDC token, audience `CHATBOT0_JOBS_OIDC_AUDIENCE` (`<service>-jobs`), email in
  `CHATBOT0_JOBS_ALLOWED_INVOKERS` (`zero-scheduler@`). Anything else gets 401.
  With either setting unset, every call is refused.
- **One run at a time**: the run holds a PostgreSQL advisory lock on a
  dedicated connection, so a manual run or a second instance cannot overlap
  it; an overlapping call answers 409 and does nothing.
- **Responses**: 200 with counts only (no visitor data), 409 already
  running, 500 the run failed, 503 database unreachable. Failed sessions are
  retried on the next run anyway.

Run it now, without waiting for the hour:

```bash
gcloud scheduler jobs run chatbot0-staging-periodic-summary --location us-central1
```

### Person-request reminder job

`POST /jobs/person-reminders` (same OIDC audience and invokers) sends the one "still waiting for a person" Slack
reminder (`CHATBOT0_PERSON_REMINDER_SECONDS`, default 120). With `SCHEDULER_ENABLED=false` (Cloud Run) a Cloud Scheduler
job must call it every minute, defined in smallTechOrg/infra like the periodic summary. Without that job the reminder
does not run on Cloud Run (the other person-request behaviour does not depend on it).

## Load Balancer

The browser calls the API on `api.smalltech.in` / `api-staging.smalltech.in`
(also under `/zero/`). The shared HTTPS load balancer `staging-lb` (url map
`https-staging`) routes them to the Cloud Run services through the serverless
NEGs `chatbot0-neg` / `chatbot0-staging-neg` and the backend
services `chatbot0-bes` / `chatbot0-staging-bes`. The load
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
# {"status":"ok","version":"<short sha>","database":"connected"}  (503: "status":"error")
```

The probe runs through the same connection pool the chat and prompt endpoints
use, so a green health check means those endpoints can reach the database too.
`database: disconnected` with the app still answering is the expected state
during a database outage - the app stays up and reconnects by itself.

**Logs** (everything the app prints goes to Cloud Logging):
```bash
gcloud run services logs tail chatbot0 --region us-central1        # live
gcloud run services logs read chatbot0 --region us-central1 --limit 200
```
Or Cloud Console → Cloud Run → service → *Logs*. Metrics (requests, latency,
instances, memory) are on the *Metrics* tab.

**Summary job**: Cloud Console → Cloud Scheduler shows the last run and its
HTTP status; the details are in the service logs under `[JOBS]` and
`[PERIODIC_SUMMARY]`.

## Rollback

Every deploy is a revision, and the previous ones stay available:

```bash
gcloud run revisions list --service chatbot0 --region us-central1
gcloud run services update-traffic chatbot0 --region us-central1 \
  --to-revisions <revision-name>=100
```

The next push to the branch deploys normally again and moves traffic to it.
Or revert the commit and let the workflow deploy the revert.

## Rotating CHATBOT0_SECRET_KEY

`CHATBOT0_SECRET_KEY` encrypts every credential stored in the database:

| Table | Column |
|---|---|
| `whatsapp_connections` | `access_token_enc`, `app_secret_enc` |
| `tenants` | `slack_webhook_enc` |

While `CHATBOT0_SECRET_KEY_PREVIOUS` holds the old key, the app decrypts with the current key or else the old
one, and always encrypts with the current one. At every start it re-encrypts each value still on the old key
(`core/key_rotation.py`): values already on the current key are left alone, values neither key opens are left as
they are and counted. It logs counts only, never a value, one line per column:

```
[KEYS] tenants.slack_webhook_enc: re-encrypted=3 already-current=0 undecryptable=0
```

The session cookie is signed with the current key only, so everyone signs in again after the switch.

Secret Manager is per project; do the steps in each project, staging first. Never echo a key: pipe it.

1. **PREVIOUS = the old key.** Copy the current value into a new secret, let the runtime account read it and
   the deploy account see that it exists (`gcp_setup.sh` is safe to re-run), and deploy. The deploy log says
   `Mounting CHATBOT0_SECRET_KEY_PREVIOUS`; with both keys equal nothing changes yet. This deploy matters:
   secrets are mounted as `latest`, so after step 2 every new instance gets the new key, and it must also have
   the old one. If the deploy warns that it could not check for the secret, `gcp_setup.sh` was not run.

   ```bash
   gcloud secrets versions access latest --secret CHATBOT0_SECRET_KEY \
     | gcloud secrets create CHATBOT0_SECRET_KEY_PREVIOUS --data-file=-
   PROJECT_ID=... DEPLOY_SA=... ./scripts/gcp_setup.sh
   ```

2. **KEY = the new key.**

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48), end='')" \
     | gcloud secrets versions add CHATBOT0_SECRET_KEY --data-file=-
   ```

3. **Deploy.** Re-run *Deploy to Cloud Run* for the branch (staging, then main), so every instance restarts
   with the new key and the startup pass re-encrypts the stored values.

4. **Check the counts.** Every column should show `undecryptable=0`, and a later start `re-encrypted=0`:

   ```bash
   gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="chatbot0"
     AND textPayload:"[KEYS]"' --limit 20 --format 'value(timestamp,textPayload)'
   ```

   Or run the same pass by hand, with the service's environment: `python scripts/reencrypt_secrets.py` (counts
   only; exit 1 when a value could not be decrypted). An `undecryptable` value was already unreadable before the
   rotation (an older key); it has to be entered again on the admin page.

5. **Remove PREVIOUS.** Take it off each service that mounts it first, then delete the secret, so no instance
   starts with a missing secret. Later deploys no longer mount it:

   ```bash
   gcloud run services update chatbot0 --region us-central1 --remove-secrets CHATBOT0_SECRET_KEY_PREVIOUS
   gcloud secrets delete CHATBOT0_SECRET_KEY_PREVIOUS
   ```

   (Staging: `chatbot0-staging`.)

Every revision mounts `CHATBOT0_SECRET_KEY` as `latest`, so a rollback target also starts with the new key and,
once step 4 shows nothing left on the old key, reads every value. To undo a rotation, rotate back the same way
(PREVIOUS = the new key, KEY = the old one).

Locally, set both in `.env` and restart the app.

## Debugging

**Deploy fails**

| Step | Usual cause |
|---|---|
| test | A real test failure - run `pytest` locally |
| Build and push image | Artifact Registry repo missing (run `gcp_setup.sh`) or `artifactregistry.writer` missing |
| Deploy to Cloud Run | `run.admin` / *act as* on `chatbot0-run@` missing; a secret missing or not readable by the runtime account |
| Smoke test | The revision starts but `/health` is not 200: almost always the database is not reachable from Cloud Run (see *Database access*). The step prints the `/health` body |
| Cloud Scheduler | `cloudscheduler.admin` or *act as* on `zero-scheduler@` missing |

**App not starting** - the revision's logs show the traceback:
```bash
gcloud run services logs read chatbot0-staging --region us-central1 --limit 100
```

**Run the production image locally**
```bash
docker build -t zero .
docker run --rm -p 8080:8080 \
  -e CHATBOT0_APP_ENV=local -e CHATBOT0_DB_NAME=chatdb -e CHATBOT0_SCHEDULER_ENABLED=false \
  -e CHATBOT0_PUBLIC_URL=http://localhost:8080 \
  -e CHATBOT0_DATABASE_URL=postgresql://postgres:postgres@host.docker.internal:5432/ \
  -e CHATBOT0_ROUTER0_API_KEY=... zero
curl localhost:8080/health
```

**Summary job returns 401** - the scheduler job's audience or service account
does not match the service's `CHATBOT0_JOBS_OIDC_AUDIENCE` / `CHATBOT0_JOBS_ALLOWED_INVOKERS`.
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
`CHATBOT0_DB_STARTUP_WAIT` seconds for the schema, then serves regardless, so `/health`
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
  AND resource.labels.service_name="chatbot0"
  AND textPayload=~"Database unreachable|lost connection|reconnect"' \
  --limit 50 --freshness 1h
```

**Connection pool settings.** Every environment-driven setting in this app is
declared in `core/config.py` with its default; `.env` carries values only. See
`.env.example` for the full list. The ones that matter most:

| Variable | Default | Purpose |
|---|---|---|
| `CHATBOT0_DB_POOL_MIN_SIZE` | 2 | Connections kept open |
| `CHATBOT0_DB_POOL_MAX_SIZE` | 3 | Ceiling on concurrent connections |
| `CHATBOT0_DB_POOL_TIMEOUT` | 5 | Seconds one attempt waits for a working connection |
| `CHATBOT0_DB_RETRY_ATTEMPTS` | 3 | Attempts before a request gives up |
| `CHATBOT0_DB_RECONNECT_TIMEOUT` | 10 | Caps the pool's background reconnect backoff |
| `CHATBOT0_DB_POOL_MAX_IDLE` | 300 | Recycle connections idle this long |
| `CHATBOT0_DB_POOL_MAX_LIFETIME` | 3600 | Recycle connections older than this |
| `CHATBOT0_DB_HEALTH_TIMEOUT` | 5 | Budget for the `/health` probe |
| `DB_CHECK_INTERVAL` | 300 | Seconds between pool checks; 0 disables them |
| `CHATBOT0_DB_STARTUP_WAIT` | 5 | Seconds startup waits for the schema before serving anyway |
| `CHATBOT0_DB_STATEMENT_TIMEOUT_MS` | 10000 | Ceiling on one query, so an overloaded DB cannot park a request |
| `CHATBOT0_DB_LOCK_TIMEOUT_MS` | 3000 | Fail fast when another process holds a lock |
| `CHATBOT0_DB_IDLE_TX_TIMEOUT_MS` | 30000 | Backstop against a transaction pinning a connection |
| `CHATBOT0_DB_TCP_USER_TIMEOUT_MS` | 20000 | Detects a server that went silent (Linux only) |

Worst case a request waits during a full outage is roughly
`CHATBOT0_DB_RETRY_ATTEMPTS x CHATBOT0_DB_POOL_TIMEOUT` plus backoff (about 16s by default).

`CHATBOT0_DB_POOL_MAX_SIZE` is 3 on purpose: the database is a shared cloud instance, so
the app stays a light tenant rather than sizing for its own peak. Three is
enough because no request holds a connection across the LLM or a Graph call.
An open inbox polls the list and the thread at once; with 2 connections a send
or a webhook queued behind those polls whenever the shared instance was slow.
Extra callers queue rather than fail.

**Round trips are what cost.** On the shared instance each round trip is a few
ms on a good day and far more when it is busy (2026-12-09: swapping, a send
took 17s). The inbox endpoints therefore run on one connection per request
(`db_pool.connection_scope`, which `whatsapp.client` hands back during each
Graph call), and reads / single-statement writes use
`@with_connection(autocommit=True)` (no BEGIN / COMMIT round trips).

**If another process holds a lock** (a migration, a manual `ALTER TABLE`, or
another app), the app's own queries block on it. With only two pooled
connections, two blocked queries take the whole app out. `CHATBOT0_DB_LOCK_TIMEOUT_MS`
caps that at 3s rather than letting it consume the full 10s statement budget.

A lock timeout raises `LockNotAvailable` (SQLSTATE 55P03), which is excluded
from retries along with `QueryCanceled` (57014): retrying would wait again on a
lock someone else still holds, costing the full retry budget instead of the
timeout. Measured against an `ACCESS EXCLUSIVE` lock, a blocked query fails
after 3.1s on one attempt, and the pool recovers as soon as the lock is
released.

**If the database is reachable but not answering** (an overloaded shared
instance: connections succeed, queries do not return), `CHATBOT0_DB_STATEMENT_TIMEOUT_MS`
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

## Accounts and the cutover

Accounts need `CHATBOT0_SECRET_KEY` (it signs the session cookie and encrypts stored credentials; change it only
as in [Rotating CHATBOT0_SECRET_KEY](#rotating-chatbot0_secret_key)). Without it sign-in answers 503.

**Admins:** there is no first-admin setup and no password. Whoever has the chatbot0 `admin` role in Zer0 is a
chatbot0 admin on their next "Sign in with Google"; `editor` gets the dashboard. People are added and removed
in Zer0. On `/admin/`, enable the accounts that should be live; a tenant stays on its trial (default 20
conversations) until enabled.

**Slack links:** the summary's header links to `CHATBOT0_DASHBOARD_URL` (the `DASHBOARD_URL` secret). Set it to
`https://chatbot0.smalltech.in/dashboard/` (staging: `<staging URL>/dashboard/`):
`gh variable set DASHBOARD_URL --env production --body https://chatbot0.smalltech.in/dashboard/`.

**Cutover order (production):**
1. Sign in with Google (Zer0 admin) and enable the accounts above; check `/dashboard/` shows your leads.
2. Set `DASHBOARD_URL` as above.
3. Merge the zer0-frontend-web PR that turns zer0's `/embed.js` into a stub loader and forwards its
   `/dashboard` and `/embed` to chatbot0. Only after production serves `/embed.js` and `/embed/` and the
   new dashboard works (live customer widgets load from that repo).
4. `gh variable set LOCK_LEGACY_API --env production --body true`, then re-run the deploy. The old public
   endpoints (`/chat-info*`, `/prompts`, `/prompt`, `/domains*`) then need an admin session (401/403);
   `/chat`, `/history`, the webhooks and `/jobs/*` are unaffected. Set it back to `false` to undo.

## Zer0 identity (sign-in and MCP identity)

Zer0 is **required** in every deployed environment: it is the only web sign-in, and every MCP `tools/call` needs
a valid `X-Zer0-Identity`. The deploy stops early when `CHATBOT0_ZER0_ISSUER` is unset on the GitHub environment,
it always mounts `CHATBOT0_ZER0_CLIENT_SECRET`, and the app refuses to start (`CHATBOT0_APP_ENV` production or staging)
without the issuer, tenant, client id and client secret. Setting up a new environment:

1. In Zer0, register the OIDC client `chatbot0` with the redirect URI `<CHATBOT0_PUBLIC_URL>/auth/zer0/callback`
   (production: `https://chatbot0.smalltech.in/auth/zer0/callback`; staging: `<staging URL>/auth/zer0/callback`)
   and give smallTech staff their chatbot0 roles (admin, editor; viewer has no web access).
2. Store the client secret before the first deploy:
   `printf %s "$SECRET" | gcloud secrets create CHATBOT0_ZER0_CLIENT_SECRET --data-file=-`, then run
   `scripts/gcp_setup.sh` again (it grants the runtime account `secretAccessor`).
3. Set the GitHub environment variable and deploy:
   `gh variable set CHATBOT0_ZER0_ISSUER --env staging --body https://zer0.smalltech.in`
   (no trailing slash). Optional: `CHATBOT0_ZER0_TENANT` (default `smalltech`), `CHATBOT0_ZER0_CLIENT_ID`
   (default `chatbot0`). Set `PUBLIC_BASE_URL` (the app's `CHATBOT0_PUBLIC_URL`) so the redirect URI matches what
   Zer0 has registered.
4. Check: `/login/` shows only "Sign in with Google"; a sign-in lands on `/admin/` (Zer0 admin) or `/dashboard/`
   (editor). Zer0's MCP calls carry `X-Zer0-Identity`; a call without it is refused.

There is no fallback to passwords. If Zer0 is down, nobody can sign in until it is back; the public chat widget,
the WhatsApp webhooks and the scheduler jobs keep working.

## WhatsApp

Each WhatsApp business number is a *connection* added on
`<service URL>/dashboard/whatsapp/`: phone number ID, domain, access
token and app secret (both stored encrypted). The page then shows the
connection's own webhook URL (`/whatsapp/webhook/<id>`) and verify token to
paste into Meta (WhatsApp > Configuration > Webhook; subscribe to `messages`).
Nothing is configured at deploy time, so adding or changing a number needs no
deploy or restart. Prompts come from the connection's domain, inheriting from
its parent domain as on the web.

## Media storage (inbox images and files)

The inbox keeps its own private copy of every image, voice note, video and document a customer sends, and of every
file staff send (`inbox/media_store.py`). Files are stored under
`media/<tenant_id or 0>/<conversation_id>/<message_id>/<safe file name>` and are served only through the signed-in
endpoint `GET /api/inbox/media/<message id>`, with the same tenant rule as the chat. There are no public or signed
URLs.

- `CHATBOT0_MEDIA_BUCKET` selects Cloud Storage. `deploy.yml` writes it into `env.yaml`:
  `ai-agent-boilerplate0-chatbot0-media` for `main`, `ai-agent-boilerplate0-chatbot0-media-staging` for every other
  deployed branch. The buckets and the `roles/storage.objectAdmin` binding for the runtime service account come from
  the infra repository (`smallTechOrg/infra`); this repository never creates them. Staging and production share the
  runtime service account, so the separation is by bucket name.
- `CHATBOT0_MEDIA_BUCKET` unset: files go to `CHATBOT0_MEDIA_LOCAL_DIR` (default `.media`, git-ignored). That is for development and
  tests only: on Cloud Run the folder is memory and disappears with the instance.
- `CHATBOT0_MEDIA_MAX_BYTES` (default 100 MiB) is the largest customer file kept; `CHATBOT0_MEDIA_UPLOAD_MAX_BYTES` (default 16 MiB,
  under Cloud Run's 32 MiB request limit) is the largest file staff can send.
- If the bucket is missing or Cloud Storage fails, text chat keeps working: an inbound file is shown as "Couldn't save
  this file" and is fetched from Meta again the next time someone opens it (Meta keeps media ids for a limited time);
  a send of a file answers 502 and nothing is sent.
- No lifecycle rule: files are kept.
