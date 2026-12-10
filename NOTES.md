# Build journal: chatbot0 WhatsApp (zero-shot-build)

Run started 2026-11-23 22:22 IST. Harness-improvement log, not an app changelog.

- **Intake skipped too early.** Symptom: started coding after one question round because the
  skill allows skipping scope intake for an existing project. The user stopped it ("we need to do
  proper intake"). Later rounds changed the design: multi-tenant connections, encrypted
  per-tenant credentials, an admin page. Lesson: for "add a capability", still run the full
  product rounds when the capability opens new product surface (a new channel, tenants).
- **User mistook the access token for the app secret.** The pasted Graph API curl carried only
  the access token. Intake should ask for each Meta credential by its dashboard location.
- **`claude` CLI not on the tool shell's PATH.** `claude mcp add ...` from a user message failed
  with "command not found"; the user has to run it in their own terminal.
- **Stale venv shebangs.** The repo was renamed, so `venv/bin/pip` and `venv/bin/gunicorn` point
  at a missing interpreter. Use `venv/bin/python -m <tool>`.
- **Env prefix with `||`.** `A=1 cmd1 || cmd2` does not pass A to cmd2: the first boot gate
  failed with "APP_ENV is not set". Use `env A=1 cmd`.
- **Gate failure: pasted phone number ID rejected.** Symptom: a correct 16-digit ID copied from
  Meta's onboarding page failed `^\d{5,20}$`. Cause: `.strip()` keeps invisible characters that web
  pages copy along (LRM marks, NBSP, zero-width). Fix: drop Unicode Zs/Cf characters and an "ID:"
  label from every pasted credential; show what was received when it still fails. Lesson: never
  validate a pasted value with only `.strip()`; test with invisible characters.

## R2 (frontend)

- **`node` not found / "No version is set".** The repo's asdf `.tool-versions` had no nodejs.
  Fix: add `nodejs 22.16.0`. Lesson: pin every runtime in `.tool-versions`.
- **BSD sed.** `sed -i 's/..' file` fails on macOS ("undefined label"). Use `sed -i ''`.
- **zsh `--include=*.py` unquoted** gives "no matches found" before grep runs. Quote globs.
- **Safety check false positive.** A long heredoc writing several .tsx files was refused as a
  "dangerous removal" although it deleted nothing. Fix: write those files with the Write tool.
- **Static export and the 404 page.** `next build` emits both `404.html` and `404/index.html`;
  `web/` must not serve the latter as a page, or `/404/` answers 200.
- **A 404 raised inside an API route** (`abort(404)`) also reaches the app's 404 handler. The
  frontend handler only answers when no route matched (`request.url_rule is None`); the rest goes
  to flask-smorest's handler so API errors stay JSON.
- **Process.** The owner merged PR #86 while R2 slice 1 was in progress; the slice was moved
  onto its own branch from `origin/main` (cherry-pick) and the rules in spec/roadmap.md updated.
- **`useSearchParams` empties the static HTML.** Symptom: pytest found no industry cards in the
  exported `/industries/` page. Cause: a client component reading the query bails out to client
  rendering, so crawlers saw an empty page. Fix: pure `IndustriesView` rendered server-side as the
  `<Suspense>` fallback, and a small client wrapper that adds the highlight. Lesson: assert on the
  exported HTML, not just on components.
- **React inserts `<!-- -->` between adjacent text nodes**, so `$4<span>` is `$<!-- -->4<span>` in the
  export. Export tests strip the separators before matching.
- **Canonical URLs get a trailing slash** from Next metadata when `trailingSlash: true`. The
  canonical, og:url and sitemap now all end in `/` (both forms serve 200, no redirect).
- **Slices that change what customers copy must ship together.** The sign-up snippet cannot point at
  chatbot0's `/embed.js` before slice 4 serves it, so slice 3 keeps the zer0 host until then.
- **PRs run no CI.** deploy.yml triggers on push to main/staging only, so a PR shows "no checks".
  A slice is gated by pushing the branch merge to `staging` first.
- **The old widget rendered LLM output as unsanitised HTML.** `FormattedMessage` said "HTML in source
  text is escaped by marked", but marked does not escape raw HTML. The port renders Markdown through
  `lib/markdown.ts` (raw HTML shown as text, only http(s)/mailto/tel links, `rel=noopener`) with tests.
  Lesson: read the library, not the comment.
- **zer0's `/chat` page not ported.** It collides with the `POST /chat` API path (and `next dev`
  rewrites), and nothing links to it. Left to the zer0 PR to delete.
- **Google Fonts at build time flaked.** Symptom: `next/font` "Cannot read properties of null" in the Docker
  build and in CI (twice in a row, then green on rerun). Cause: `next/font/google` fetches the CSS from
  fonts.googleapis.com during `next build`. Fix: self-host Montserrat and Outfit from the
  `@fontsource-variable/*` npm packages. Lesson: a build must not depend on third-party hosts at build time.
- **Check what a "gap" means before deleting.** The plan deletes the Jinja admin in slice 4, but the React admin
  is slice 6; deleting it first would leave no way to manage WhatsApp. Deletion moved to slice 6.
- **Reset and invite tokens would have gone to Google Analytics.** `/accept/?token=...` is a public page and
  st-analytics.js only skipped dashboard/embed/chat/admin/app. Fix: login and accept are private paths in
  chatbot0's copy of the script, the page sends `referrer: no-referrer`, and the form strips the token from the
  URL once read. Lesson: a one-time secret in a query string needs the analytics and referrer paths checked.
- **A failed git add hid in a chain.** `git add -A -- admin ...` failed on a deleted path, the chain went on and committed only the staged deletions; the branch was pushed with the app importing a deleted package for a few minutes (never merged or deployed). Fix: a follow-up commit; lesson: no `;` after `git add`, check `git status` before commit.

## State at 2026-11-24 08:20 IST (end of the unattended run)

Done and live on production: Q, R2 (slices 1-5 of the plan; zer0 PR #30 open and held), Phase 3 slices 1-7
(schema + auth, tenant-scoped leads and the trial cap, sign-up/sites/prompts APIs, admin and WhatsApp APIs,
the React login/dashboard/sites/WhatsApp/admin pages and removal of the Jinja admin, the LOCK_LEGACY_API switch,
docs). Not done: slice 8 (delete spec/roadmap.md) because the Phase 3 gate is not complete: the staging admin
bootstrap (new Secret Manager secret CHATBOT0_STAGING_ADMIN_LOGIN) needs the staging setup password, which was
not read. Everything else of the gate ran locally (bootstrap, login, me, sign-up of tenant B, B's leads empty,
B's PATCH on an A lead is 403) and in the test suite.

Next, in order (owner): create the production admin (/login/ first-time setup), enable accounts on /admin/, set
DASHBOARD_URL, merge zer0-frontend-web PR #30, set LOCK_LEGACY_API=true on production and redeploy. Then delete
spec/roadmap.md. Staging has LOCK_LEGACY_API=true already.

Watch: the Groq org hit its daily token limit (429 TPD) during smoke tests; set GROQ_BACKUP_MODEL_NAME or upgrade.

## Follow-up run (2026-11-24): outage, deploy secret, tenant Slack, plans

- **A stray `cat > file` hung a tool call.** Symptom: `gh pr create` never ran; the command was moved to the background after 120 s. Cause: I wrote `cat > $TMPDIR/pr.md 2>/dev/null || true` (an empty `$TMPDIR` made it read stdin) ahead of the real heredoc. Fix: stop the task, write PR bodies with the Write tool. Lesson: never leave a bare `cat >` in a chain; use the file tools for long text.
- **Failed LLM calls saved nothing to the history.** `RunnableWithMessageHistory` stores the human and AI messages together after the model answers, so an outage lost the visitor's message too. The engine now saves the human message alone on an outage (no AI message). Lesson: read when a wrapper persists, before relying on it.
- **`gh run watch` in the foreground is cut at about 180 s** and moved to the background; wait with the Monitor tool instead.
- **A silent no-op `replace` hid a missing schema change.** Symptom: the Slack `ALTER TABLE` was not in the commit; the Python `str.replace` anchor (a comment from a PR not yet on that branch) did not match and nothing complained. Fix: re-applied after rebasing, and assert the anchor exists. Lesson: assert before replacing in a scripted edit.
- **`sed -i` on macOS needs `''`**; a failed `sed` in an `&&` chain also skipped the heredoc after it, so a test file was never written. Check the file exists.
- **Prompt fallback was one level only** (own, then the direct parent). Now walks the whole chain with a cycle guard (PR for C); the README documents the rule.
- **Existing enabled tenants other than smallTech are now on the Free plan (200 conversations a month).** Check /admin/ after the plan deploy.
- **The README is `Readme.md` in git.** `git add README.md` on macOS (case-insensitive) staged nothing, so PR #107 shipped without its README section; it went out in a follow-up docs PR. Lesson: check `git status` shows the file in the commit before pushing.

## MCP server for Zer0

`POST /mcp` (`mcp_server/`) is the MCP endpoint for the Zer0 master agent (reads, and since SMA-111 a few confirmed writes); see the Readme. Bearer token(s)
in `CHATBOT0_MCP_TOKEN` (Secret Manager secret of the same name, mounted by the deploy workflow; unset = disabled,
401). The secret must exist before a deploy mounts it, or the deploy fails. Tests: `test/mcp/`. Zer0 side: register
chatbot0 with the service URL + `/mcp` and the same token.

Richer reads (SMA-110): `get_lead_conversation`, `get_chat_activity`, a `status` filter, and admin links in every
result (`mcp_server/links.py`). Decisions: the link base is `PUBLIC_BASE_URL`, else only the scheme and host of
`DASHBOARD_URL` (the old value has a secret in `?h=`); a domain links to `/admin/#tenant-<id>` because
`/dashboard/sites/` shows only the signed-in user's own sites; a lead links to `/dashboard/?lead=<session_id>`,
which the dashboard does not read yet (it opens the list). No source-page filter and no "top questions": neither
is stored or cheaply derivable. Remarks and `chat_info.metadata` are never returned. See the Readme.

Write tools (SMA-111): `set_lead_status`, `add_lead_note`, `update_prompt` (no readOnlyHint: Zer0 confirms in
Slack first), plus the read steps `preview_prompt_change` and `prepare_sales0_handover`. Decisions:
- They call the dashboard's services (`leads.service.update_lead` / new `add_note`, `tenancy.sites.get_prompts` /
  `set_prompts` / new `check_prompt`) with an all-tenants scope (`ZER0_SCOPE`), as the reads see every tenant.
- Notes are appended atomically in SQL (`leads.repository.append_remark`), stamped `[date, via Zer0, <name>]`;
  the dashboard still edits the whole remarks field. Remarks are still never returned by a tool.
- Only `company` and `intro-message` are editable over MCP (not `base-prompt`, the persona). The preview's
  `base_hash` (sha256 of the current text, 16 hex) is required by `update_prompt`, so a change made after the
  preview is never overwritten blindly. An inherited prompt gets an own copy on that site only.
- sales0: chatbot0 had no way to reach sales0, so no cross-service call was built. `prepare_sales0_handover`
  returns the prospect payload and Zer0 can call sales0 with it. chatbot0 does not capture a company: null.
- Audit: one `[MCP-AUDIT]` log line per write attempt (sub, tenant, asker_slack_id, ids, outcome).

## Zer0 identity (contract v1)

Branch `feature/zer0-identity` (from main). chatbot0 implements the agent side of "Zer0 identity contract v1":
section A (`X-Zer0-Identity` on `/mcp`) and section B (OIDC code + PKCE web sign-in). Decisions:

- **Staff vs customers.** chatbot0's customers (website owners) are not smallTech staff. Zer0 sign-in is for
  staff only and maps to the smallTech tenant: Zer0 admin -> `is_admin`; editor -> non-admin smallTech user
  (smallTech's own sites and their leads); viewer -> no web session (the dashboard is all leads = personal data;
  MCP keeps personal data at editor+ too, so a viewer uses counts through Zer0). A read-only web mode was not
  built: it would show leads to viewers. Customers keep email + password; they may move to Zer0 tenants when Zer0
  is multi-tenant for customers.
- Superseded (Dec 2026): Zer0 is now the only sign-in. Password login, self-service sign-up, invite/reset links,
  the shared-password first-admin setup, `CHATBOT0_LEGACY_LOGIN` and `CHATBOT0_REQUIRE_IDENTITY` were removed;
  every MCP tool call needs `X-Zer0-Identity`. Future customers are onboarded as Zer0 tenants.
- A Zer0 sign-in finds the user by `users.zer0_sub` (new column, unique), else by email in the smallTech tenant
  (linking it), else creates one without a password. It never touches a customer account with the same email.
  The admin flag follows the Zer0 role on each sign-in; a change bumps the session version.
- MCP: viewer+ for counts, activity and prompts; editor+ for `list_recent_leads` and `get_lead_conversation`.
  `typ` must be `zer0-identity`, so an ID token (also `aud` = chatbot0) cannot pass as an MCP identity, and an ID
  token must not carry that `typ`. Lifetimes are enforced (300 s / 600 s). Forced JWKS refetches (unknown kid)
  are at most every 10 s.
- New dependency: PyJWT (RS256 via the existing `cryptography`). Tests run against a fake Zer0 (RSA keys,
  discovery, JWKS and token endpoint on 127.0.0.1) in `test/conftest.py`.
- Not verified against the real Zer0 (built in parallel): the exact discovery document, the token endpoint's
  error shapes and client_secret_basic encoding of special characters in the secret.


## router0 only (SMA-120, 2026-12-02)

Groq is gone: every LLM call goes through router0 (`core/llm.py`, `ROUTER0_API_KEY`, `LLM_MODEL`), and the /admin/
"AI provider" setting (`ai_provider_settings`, which let an admin point chatbot0 at any endpoint) was retired so no
call can bypass router0. The table is left in the database, unread. The Groq note above is history.

## Human takeover, phase 1 (SMA-158, 2026-12-09)

Branch `feature/human-takeover-20261209`, PR #130 (draft). Spec: `spec/`. Phase 0 (baseline) and phase 1 (text takeover) are built.

- **The first test run hung for 47 minutes.** Symptom: `pytest -q test` sat at 0% CPU. Cause: the throwaway Postgres had been stopped, and the schema bootstrap retries up to 600 times. A stale ignored `frontend/.next` also broke `tsc` (types for deleted pages). Fix: run Postgres in the foreground of a background task, run pytest with `--timeout=60` (pytest-timeout), delete `frontend/.next` before `tsc`. Lesson: check the database answers (`pg_isready`) before a suite, and never wait on a run without a timeout.
- **A second `conftest.py` shadows the root one.** Symptom: `ImportError: cannot import name 'sign_in' from 'conftest'` in unrelated tests. Cause: with no `__init__.py` files, every `conftest.py` is the module `conftest`. Fix: the inbox builders are `test/inbox_fixtures.py`, loaded with `pytest_plugins` in `test/conftest.py`. (`test/inbox/__init__.py` would instead shadow the real `inbox` package.)
- **A test set `row_factory` on a pooled connection** and every later test got dict rows (`KeyError: 0` in `test/leads`). Use `cursor(row_factory=...)`, never set it on the connection.
- **Slices that change a function signature break its old tests elsewhere.** `handle_text` gained the wamid; `test/chat/test_outage.py` was not in any slice. Grep for the old name across all of `test/` when a signature changes.
- **No `ROUTER0_API_KEY` here.** The live gate (G4) and the live classifier eval were not run against the real router0; the journey and browser tests were proven against a local fake OpenAI-compatible server kept outside the repo. The eval fails on that fake by design.
- **Deviations from the spec:** inbox test builders in `test/inbox_fixtures.py` (not `test/inbox/conftest.py`); `detect(text, context, conversation_id=None)` takes the conversation id for the `[HANDOFF]` log line; `flag_handoff` returns False in human mode; the backfill gives imported rows higher message ids than live rows already in a chat (thread order is by id); user-visible dashes in the UI are plain hyphens; local Postgres is 14, not 16.

### Phase 1 audit fixes (2026-12-09)

Classifier: `max_retries=0` and the reply waits at most `HANDOFF_TIMEOUT_SECONDS` for it (executor shut down without waiting). Person-request alert is skipped when a person took over in between. A failing `mark_sent` no longer stops the rest of a split reply. Backfill: lead-overwritten 10-digit mobiles match through the connection's country code (unambiguous only); a new conversation imports its own legacy history at creation; the recompute only moves forward. Out-of-range `before`/`since`/cursor values are 400. Spec "Backfill" updated.

## Human takeover, phase 2 (templates in the inbox and new chats, 2026-12-09)

Branch `feature/human-takeover-p2-20261209` (from main after PR #130), PR #131 (draft).

- **Where the recording lives.** `whatsapp/outreach.send_template` records every template send in the inbox itself (sender `human` with a user, `system` without), so the PR #119 test panel also shows up there. The inbox write is after the Graph call and never raises; its ids come back as `message_id`/`conversation_id` (None when the write failed).
- **Validate before taking over.** `outreach.check_template_request` runs every refusal that needs no Meta call (recipient, template, status, values) first. A bad request therefore never takes a chat over and never leaves an empty new chat behind.
- **Meta errors in plain words.** One table, `SEND_HINTS` in `whatsapp/input.py`, read when a message is shown (so a code that arrives later in a status webhook is explained too): 131049 (marketing limit), 131047 (window), 131026 (not reachable), 131051, 132000/132001/132005/132007/132012/132015/132016. The picker also warns on MARKETING templates before sending.
- **Deviations from the spec:** new event value `chat_started` for the "started this chat" line (added to `spec/data.md`); the `{"chatbot0_sender": "template"}` marker on the bot-history message was not added (the existing history write is unchanged); the New chat "From" list comes from `GET /api/whatsapp/connections` filtered on `waba_id`, because `/api/inbox/filters` does not expose it.
- **Known gap:** the inbox row is written after the Graph call, so a `delivered` webhook arriving within milliseconds could be ignored.
- **Audit (phase 2): VERIFIED, 0 blockers.** Fixed: a status webhook that beats the inbox row is retried once after 3 s (`whatsapp/service._retry_status_later`); `start_chat` no longer re-checks the template list right after creating the chat; a connection deleted mid-request is a 409 `no_connection`, not a 500; the WhatsApp page test panel reuses `notSentText`. Left (nits): 403 vs 404 for another tenant's connection id on New chat (matches the spec); a `system` template into a human chat can clear `needs_reply`; a late OutreachError (template list cache expired and Meta failing) after a takeover/creation can leave the takeover without a send.

## Human takeover, phase 3 (images and files, 2026-12-09)

Branch `feature/human-takeover-p3-20261209` (from main after PRs #130 and #131), PR #132 (draft). Infra PR with the buckets: smallTechOrg/infra#70 (merged by the root session before this ships).

- **Layout.** `inbox/media_store.py` (storage, two backends, streamed, `TooLarge`/`StorageUnavailable`/`NotStored`), `inbox/media.py` (download a customer file from Meta into storage; never raises, writes a status), `inbox/media_rules.py` (what staff may send: extension + magic bytes + sizes), `inbox/service.send_media` / `serve_media`, `whatsapp/client` media calls, `MediaView` / `AttachButton` in the frontend.
- **Download timing.** The customer file is downloaded in the webhook request right after the row is recorded and before the bot's text-only reply, as the spec says. A slow Meta download (up to 60 s in total, `inbox/media.DOWNLOAD_SECONDS`) therefore delays that reply; Meta's redelivery is deduplicated by `claim_message`.
- **Send order and failures.** Validate (type, size, caption), then window and connection checks, then claim the message (takes over), store, upload to Meta, send. A storage failure marks the claimed message failed (`Couldn't save the file...`) and answers 502; a Meta refusal is a 201 with `status = failed` (our copy is kept).
- **Security choices.** The download URL Meta returns is only called when it is a Meta host (https) or the configured Graph host, so the token cannot be sent elsewhere. Inline display is limited to JPEG/PNG/GIF/WebP and audio/video; SVG, HTML and everything else are `attachment`. All media responses carry `nosniff` and `Content-Security-Policy: sandbox; default-src 'none'`. Uploads are checked against the file's own first bytes (JPEG/PNG/PDF/OLE/zip with the Office parts/text without control bytes), not the browser's content type.
- **Range requests** (single range, 206/416) were added to the media endpoint: Safari will not play audio or video without them. Not in the spec.
- **Memory on Cloud Run (1 Gi).** Werkzeug spools a multipart file over 500 KB to a temporary file (memory-backed `/tmp` on Cloud Run, so up to 16 MiB), and `put_stream`/`requests` stream it on in 1 MiB chunks; the request is refused by `Content-Length` (and by a per-request `max_content_length`) before parsing.
- **Deviations from the spec:** `open_stream` also takes `offset`/`length` (for ranges); `delete(key)` and `display_name` added to `media_store`; the media `Message.media.filename` is the name as the customer or staff gave it (the storage key and the download header use the sanitized name); an inbound file with no name gets `image.jpg`, `audio.ogg`, ... ; old rows from before phase 3 show `[Photo]` with "File not available".
- **Known gaps:** with `MEDIA_BUCKET` unset on Cloud Run the local-folder backend writes to memory-backed disk (dev only; `deploy.yml` always sets the bucket); no lifecycle rule or deletion of files when a chat is deleted (chats are never deleted).
- **Audit (phase 3): VERIFIED, 0 blockers.** Fixed: a customer file stuck `pending` for over 2 minutes shows "Try again" (the view then re-fetches); media downloads no longer follow redirects (3xx is a failure); a media type with a line break is rejected (`clean_mime`); media ids are checked before the Graph path; `.media` is in `.dockerignore`. Memory is honest now: the Meta upload (`requests`) holds about two copies of the file (up to about 32 MiB per send; 8 threads stays inside 1 Gi). Left (nits): unstarted generators close their handle on garbage collection; a webhook that downloads for up to 60 s can occupy a gunicorn thread (Meta retries are deduplicated by wamid).

## SMA-158 human takeover shipped (2026-12-09)

Phases 1-3 are live (PRs #130, #131, #132; buckets from smallTechOrg/infra#70). The build plan spec/roadmap.md was
removed after the last phase, as with earlier plans; spec/ keeps the lasting design (architecture, data, api, ui,
agent, capabilities). Lessons: background code-generators' hand-backs were lost twice, so later phases ran slices
inline; date-fixed frontend fixtures broke CI after midnight IST; a dead throwaway Postgres made pytest hang on the
600-attempt schema bootstrap retry.
- Every setting is now `CHATBOT0_<NAME>` (SMA-188): the remaining unprefixed names were renamed with no fallback, and the old `PUBLIC_BASE_URL` / `DASHBOARD_URL` fallbacks were removed. GitHub variable and secret names are unchanged; `deploy.yml` maps them.
