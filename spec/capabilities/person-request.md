# Capability: Customer asks for a person (AI detection, the bot's own reply, Slack alert and reminder)

## What It Does
When a customer, on WhatsApp or on the website, asks for a human, the bot **stays in control**: it keeps helping and
gathering their requirements, and tells them openly that a team member has been asked to join. The chat is flagged
"Asked for a person", Slack gets an @channel alert with a link to the chat, and if nobody has taken the chat over
2 minutes later Slack gets one @channel reminder. The bot never hands the chat to a person by itself; only a person
taking over does, and only a person can hand back.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Customer message | text | WhatsApp webhook, or `POST /chat` | yes |
| Up to 4 earlier messages | `[{sender, body}]` | `wa_messages` (WhatsApp), the chat's memory (website) | no |

## Outputs
| Output | Type | Destination |
|---|---|---|
| The bot's reply (first request): written by the model with `prompts/person_requested_note.txt` | text, through the bot gate (WhatsApp) | customer |
| Fallback reply `prompts/handoff_reply.txt` | fixed text | customer, only when that second draft fails, times out, or the bot is down |
| `handoff_requested_at`, `needs_reply`, event line "Customer asked for a person" | rows | Postgres, thread |
| `handoff_reminder_sent_at` | row | Postgres: set when the one reminder is claimed; reset by a fresh request |
| Slack alert (`<!channel>`) and reminder (`<!channel>`) | incoming-webhook posts | tenant's Slack (when set and on) and the global channel |
| Customer-waiting alert (human mode) | incoming-webhook post | same |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| router0 | classifier call (agent.md); on a first request one more chat-model call (the reply with the note) | classifier: "no request", logged `[HANDOFF] error=<type>`; second call: fixed reply |
| Slack incoming webhook | POST | logged (type only, never the URL); the chat flag still shows in the inbox |

## Business Rules
- Detection runs only in bot mode and only when the message is not blocked by the trial/plan caps. Website chats run
  it beside the reply (same `CHATBOT0_HANDOFF_*` model and timeout as WhatsApp).
- **First request** (the chat had no open request): the chat is flagged and Slack alerted first, then the reply is
  written once more with `PERSON_REQUESTED_NOTE` appended to the system prompt: answer the message, say a team member
  was asked to join (no time promised, no "handing over"), ask for the details the team needs. The first draft is
  discarded (WhatsApp) or replaced in the chat's memory (website). Person requests are rare, so the extra call is
  accepted; `CHATBOT0_PERSON_REDRAFT_TIMEOUT_SECONDS` (20) bounds it, then `HANDOFF_REPLY` is sent. Lead capture
  does not run twice.
- **While a request is open** (flagged, still bot mode): every normal draft gets `PERSON_PENDING_NOTE`: do not repeat
  "a team member was asked" unless the customer asks, never deny it, keep gathering details. A repeated request
  therefore costs no second call.
- The bot stays in bot mode throughout. A takeover clears the flag (and with it any reminder); a human send or hand
  back clears it too. After a hand back a new request is a first request again and arms a new reminder.
- Alert text and link: architecture.md, "Alerts". The person-request alert and the reminder tag `<!channel>`; the who-part
  names the channel ("WhatsApp, name, ...1234" / "Website, name"). The alert is throttled to once per chat per
  30 min; the reminder has no throttle: it is claimed in the database, once per request.
- **Reminder**: a chat flagged `CHATBOT0_PERSON_REMINDER_SECONDS` (120) ago, still in bot mode, not archived or deleted,
  `handoff_reminder_sent_at IS NULL`, and asked less than `CHATBOT0_PERSON_REMINDER_MAX_AGE_SECONDS` (1800) ago (so old
  requests never fire, e.g. on the first deploy), gets one "Still waiting for a person (2 min)" alert. The claim
  (`UPDATE ... FROM (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING`) marks it sent in the same statement, so several
  instances never send it twice, and a Slack failure is not retried. It runs every `CHATBOT0_PERSON_REMINDER_CHECK_SECONDS`
  (30) on the in-process scheduler, and through `POST /jobs/person-reminders` (OIDC, like the other job) where the
  in-process scheduler is off (Cloud Run: a Cloud Scheduler job every minute, defined in smallTechOrg/infra).
  Website chats can be taken over from the Inbox (human-takeover.md), so the reminder is the prompt to do that.
- Website chats show in the Inbox "needs you" count and the Overview like any flagged chat (`needs_reply`).
- Slack shows the customer's name, the last 4 digits of the number (WhatsApp) and the message clipped to 200 characters.

## Success Criteria
- [ ] Live eval (agent.md) passes: at least 15 of 16 correct, at most one "true" case missed.
- [ ] With `detect` stubbed to true: the customer gets the model's reply written with the person-requested note (not a
      canned line glued on an unrelated draft), the chat has `handoff_requested_at`, `needs_reply = true`, one event
      line, and one Slack post starting `<!channel>` containing `/dashboard/inbox/?c=<id>`; the chat stays in bot mode.
- [ ] The second draft failing or timing out: the customer gets exactly `HANDOFF_REPLY`; the flag and alert still happen.
- [ ] A second request while the first is open: no second model call for the request, no second event line or alert
      within 30 min; the draft carries `PERSON_PENDING_NOTE`.
- [ ] Same for a website chat (`POST /chat`): reply, flag after the exchange is recorded, alert naming "Website".
- [ ] Reminder: one per request after the delay; none when a person took over first; none twice; a new request after
      a hand back arms a new one.
- [ ] `detect` raising internally / router0 down: the customer gets the normal bot reply (or the busy reply), no
      flag, no alert.
- [ ] In human mode a customer message posts at most one "waiting" alert per 15 min and never calls the classifier.
- [ ] No database connection is held during any model call (the second draft included).
