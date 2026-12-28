# API: /api/inbox (SMA-158)

Blueprint `api/inbox.py`, `url_prefix="/api/inbox"`, every view `@guarded` + `@login_required` (session cookie;
`X-CSRF-Token` on POST). Access: `architecture.md`, "Interfaces" (access rule). Errors: `{"success": false, "error":
"<safe message>", "code": "<code or absent>"}`. Unknown or foreign conversation: 404 `"No such chat."`. Writes by a
user whose tenant is not enabled: 403.

## Shapes

`Conversation`:

```json
{
  "id": 123, "channel": "whatsapp", "session_id": "uuid", "connection_id": "uuid", "business_number": "+91 91878 78068",
  "domain_key": "SMALLTECH", "tenant_id": 1, "tenant_name": "smallTech",
  "wa_id": "919876543210", "contact_name": "Asha", "display_name": "Asha",
  "mode": "bot", "mode_changed_at": null, "mode_changed_by_name": null,
  "handoff_requested_at": null, "suspected_bot_at": null, "needs_reply": false, "connection_removed": false, "archived_at": null,
  "last_inbound_at": "2026-12-09T10:00:00+00:00", "window_closes_at": "2026-12-10T10:00:00+00:00",
  "last_message_at": "...", "last_message_preview": "Thanks!", "last_message_sender": "bot", "last_message_sender_name": null,
  "last_outbound_failed": false, "updated_at": "..."
}
```

`channel` is `whatsapp` or `web`. A **web** chat has `connection_id`, `business_number`, `wa_id` and `window_closes_at`
null (no number, no 24-hour window); `domain_key` is the site. `display_name` = `contact_name`, else `"+" + wa_id`
(WhatsApp) or `"Web visitor " + last 4 characters of session_id` (web). `business_number` = the connection's `display_number`, else its
`phone_number_id`. `window_closes_at` = `last_inbound_at + 24h` or null. Times are ISO 8601 with offset.

`Message`:

```json
{
  "id": 9001, "conversation_id": 123, "direction": "out", "sender": "human", "sender_user_id": 7, "sender_name": "Asha K",
  "kind": "text", "body": "Hello!", "event": null, "template_name": null,
  "status": "delivered", "error": null, "error_code": null, "hint": null,
  "media": null, "created_at": "...", "updated_at": "..."
}
```

`hint` = `whatsapp.input.SEND_HINTS[error_code]` when known. `media` (phase 3): `{"url":
"/api/inbox/media/9001", "mime": "image/jpeg", "filename": "photo.jpg", "size": 48213, "status": "stored"}`.

Cursors are opaque strings; clients pass back exactly what they got.

## Phase 1

| Method + path | Query / body | 200 response |
|---|---|---|
| `GET /conversations` | `view=all\|needs_reply\|mine\|archived` (default all; every view but `archived` hides archived chats, every view hides deleted ones), `q`, `from` / `to` (ISO moments: last message at or after `from`, before `to`; invalid: 400), `channel=whatsapp\|web` (default both; other value: 400), `connection_id`, `domain`, `tenant_id` (admins), `cursor`, `limit` (1–50, default 30) | `{"conversations": [Conversation], "next_cursor": str\|null, "since": str}`; order `last_message_at DESC, id DESC` |
| `GET /conversations/changes` | `since` (required) + the same filters | `{"conversations": [Conversation + "matches": bool], "since": str}`; max 200 rows |
| `GET /conversations/<id>` | – | `{"conversation": Conversation, "messages": [Message] (newest 50, oldest first), "has_more": bool, "since": str}` |
| `GET /conversations/<id>/messages` | `before` (message id, required), `limit` (1–100, default 50) | `{"messages": [Message] oldest first, "has_more": bool}` |
| `GET /conversations/<id>/changes` | `since` (required) | `{"conversation": Conversation, "messages": [Message] changed or new, by id, "since": str}` |
| `POST /conversations/<id>/takeover` | `{"reason": "button"\|"typing"}` | `{"conversation": Conversation, "changed": bool}` |
| `POST /conversations/<id>/handback` | `{}` | `{"conversation": Conversation, "changed": bool, "bot_replied": bool}` (waits while the bot answers a waiting customer message) |
| `POST /conversations/<id>/messages` | `{"text": str}` 1–4096 chars after trim | **201** `{"message": Message, "conversation": Conversation}` |
| `GET /attention` | – | `{"count": int}`: chats with `needs_reply` that are not archived or deleted, in the user's account (admins: all) |
| `GET /filters` | – | `{"connections": [{"id", "business_number", "verified_name", "domain_key"}], "domain_keys": [str]}` (only what the user may see, removed numbers left out; `domain_keys` are all the tenant's sites, so web-only sites are listed too) |

Rules:

- `q`: trimmed, max 100 chars. With 3+ digits (after removing `+`, spaces, `-`) it matches `wa_id` containing those
  digits; otherwise `lower(contact_name)` containing `lower(q)`. `%` and `_` are escaped.
- `view=mine`: conversations where the user is in `wa_participants`.
- `changes` returns every changed row of the scope (tenant, connection, domain and channel filters applied) with `matches`
  telling whether it still fits `view` and `q`; the client removes rows with `matches: false`.
- `POST .../messages` errors: 400 `"Type a message."` / `"A message can be at most 4096 characters."`; 409 code
  `window_closed` `"The 24-hour window is closed. Only an approved template can be sent."`; 409 code
  `no_connection` when the connection was removed or its credentials cannot be decrypted. A Meta refusal is a 201
  with `message.status = "failed"`, `error`, `error_code`, `hint`.
- **Web chats** (SMA-276): `takeover`, `handback` and `POST .../messages` work on a web conversation like on WhatsApp,
  without the WhatsApp parts: no 24-hour window (never `window_closed`), no connection, and the message is stored
  `status = "sent"` (the visitor's widget gets it on its next poll; there is nothing to deliver). A hand back with the
  visitor's message last makes the bot answer it (`bot_replied`). `.../template` and `.../media` answer 409 code
  `web_not_supported` `"Templates and files are only for WhatsApp chats."` (after the tenant check, so another tenant's
  chat is still 404). Reads, search and `changes` work as for WhatsApp.
- `channel` is part of the scope of `changes` (like `connection_id` and `domain`): a row of the other channel is not
  returned at all.
- `takeover`/`handback` on a chat already in that mode: 200, `changed: false`, no new event line.
- `view=needs_reply` is the "Needs attention" tab: `needs_reply` already covers asked-for-a-person and possible bot.
- `from`/`to`, `view` and `q` are what `matches` is computed from in `changes`: an archived, deleted or out-of-range
  row comes back with `matches: false` so clients drop it.

## Organising (SMA-174 phase 1b)

Anyone who can see a chat may archive, restore or delete it (the same tenant rule as reading; an inactive tenant is
403 like every write). Works for both channels. Each change adds an event line to the thread ("<name> archived this
chat", "<name> restored this chat", "<name> deleted this chat") and moves `updated_at`.

| Method + path | Body | 200 response |
|---|---|---|
| `POST /conversations/<id>/archive` | `{}` | `{"conversation": Conversation, "changed": bool}` (`changed: false` when already archived: no new line) |
| `POST /conversations/<id>/unarchive` | `{}` | same |
| `POST /conversations/<id>/delete` | `{}` | `{"changed": true}`; soft delete. A deleted chat is 404 on every read and write afterwards |
| `POST /conversations/bulk` | `{"ids": [int] (1-100), "action": "archive"\|"unarchive"\|"delete"}` | `{"results": {"<id>": "changed"\|"unchanged"\|"not_found"}}` |

`bulk` is one transaction for all ids (rows locked in id order); another tenant's, unknown and deleted ids are
`not_found`, never an error. 400 for a bad action, an empty or longer-than-100 list, or a non-integer id. Starting a
chat (`POST /conversations`) with the number of a deleted chat answers 409 code `deleted`. A new customer message
un-archives a chat by itself (event line "Un-archived: new message"); a deleted chat stays deleted.

Leads (`GET /api/leads`): each lead also has `conversation_id` (null when it has no Inbox chat), `last_message_at` (the
chat's latest message, else the lead's creation time), `needs_reply`, `handoff_requested_at`, `suspected_bot_at`,
`mode` and `archived`. Sorted by `last_message_at` newest first. Leads whose chat is deleted are not returned.

## Enquiries (Overview, PR B)

Signed-in users, same tenant rule as the inbox (admins see all and may pass `tenant_id`; a tenant that is not enabled is
read-only: writes are 403). One pooled connection per request. Errors are `{"success": false, "error": "..."}`.
Capability: [capabilities/enquiries.md](capabilities/enquiries.md).

`GET /api/overview/enquiries?state=open|closed|archived|not&channel=whatsapp|web&site=<domain key>&from=&to=&attention=1&q=&limit=&cursor=`
- `state` (default `open`; `not` = marked not an enquiry), `attention=1` (open enquiries that need a person; implies
  `state=open`), `site` (a domain key), `from`/`to` (last activity; a date `2026-12-01` is the day in the business
  timezone, `to` inclusive of that day, or a full ISO moment), `q` (name, email, phone or summary, at most 100
  characters), `limit` 1-100 (default 30). Newest activity first, keyset-paged by an opaque `cursor`.
```json
{"enquiries": [{
  "session_id": "5f0c...", "conversation_id": 812, "name": "Priya Shah",
  "contact": {"email": "priya@example.com", "phone": "+919876543210", "country": "India"},
  "channel": "web", "site": "ACME", "last_message_at": "2026-12-17T10:42:11+00:00", "created_at": "2026-12-17T10:30:00+00:00",
  "summary": "Asked the price of the pro plan for 5 users and wants a demo on Friday.",
  "update": {"text": "Now wants a demo on Friday.", "at": "2026-12-17T10:40:00+00:00"},
  "action": {"kind": "ai", "text": "Send the quote for 5 users", "since": "2026-12-17T10:40:00+00:00"},
  "badges": ["contact_left", "with_team"], "state": "open", "state_source": "ai",
  "is_enquiry": true, "enquiry_source": "contact", "classified": true,
  "notes": "Called, will visit Friday", "mode": "bot", "needs_reply": false
}], "next_cursor": "W1si..."}
```
`action.kind`: `possible_bot` | `person_requested` | `reply_waiting` (`since` = the customer's last message; the client
shows "Reply waiting since 10:42") | `ai` | `none` (`text` "No action needed"). `update` is null when there is none.
`badges` among `contact_left`, `with_team`, `unclassified`. `is_enquiry` null = not decided. Admins also get `tenant`.
`conversation_id` (null when there is no Inbox chat yet) opens the Inbox thread.

`GET /api/overview/stats` -> `{"open": 12, "needing_action": 3, "new_today": 5, "counts": {"open": 12, "closed": 40,
"archived": 9, "not": 21}}` (`new_today`: chats started today in the business timezone; `counts` feed the state tabs).

`PATCH /api/enquiries/<session_id>` body any of `{"state": "open"|"closed"|"archived", "notes": "<=5000 chars",
"is_enquiry": bool}` (manual: wins over the AI) -> `{"enquiry": <card>}`. 400 for nothing to change or a bad value, 404
for another tenant's or unknown.

`POST /api/enquiries/bulk` body `{"ids": ["<session_id>", ...] (1-100), "action": "open"|"close"|"archive"|"delete"|
"not_enquiry"}` -> `{"results": {"<session_id>": "changed"|"unchanged"|"not_found"}}`, one transaction. Archive and
delete also archive or delete the chat; open and close bring an archived chat back. Another tenant's ids are
`not_found`.

`GET /api/enquiries/<session_id>/events` -> `{"events": [{"id", "kind", "from", "to", "label": "Closed by Una",
"user": {"id", "name"} | null, "at"}]}` newest first; `user` null = the AI or a rule ("Reopened: new message").

`GET /api/leads` still works (deleted enquiries are hidden from it, MCP and admin use it); the Overview page (PR C) no longer calls it.

## Phase 2

| Method + path | Body | Response |
|---|---|---|
| `POST /conversations/<id>/template` | `{"template", "language", "body_params": [str], "header_params": [str]}` | **201** `{"message": Message, "conversation": Conversation}`; allowed in and outside the window; takes over like any human send |
| `POST /conversations` | `{"connection_id", "to", "template", "language", "body_params", "header_params"}` | **201** `{"conversation", "message"}` for a new chat; **200** with the existing chat when that number already has one with this business number (the template is sent into it) |

The template list is PR #119's `GET /api/whatsapp/connections/<connection_id>/templates` (sendable first). Errors
are `whatsapp.outreach.OutreachError` messages and statuses (400/404/409/502). A Meta refusal is a 201/200 with
`message.status = "failed"`.

## Phase 3

| Method + path | Body | Response |
|---|---|---|
| `POST /conversations/<id>/media` | `multipart/form-data`: `file` (required), `caption` (optional, max 1024) | **201** `{"message": Message, "conversation": Conversation}` |
| `GET /media/<message_id>` | – | The file bytes, streamed. `Content-Type` = stored mime; `Content-Disposition: inline` for `image/*`, `audio/*`, `video/*`, else `attachment; filename="<name>"`; `Cache-Control: private, max-age=3600`; `X-Content-Type-Options: nosniff`. 404 when not visible; 502 code `media_unavailable` when Meta and storage both fail |

`GET /media/<message_id>` also answers a single `Range: bytes=a-b` request with 206 (and 416 when outside the file), and sends `Accept-Ranges: bytes` and `Content-Security-Policy: sandbox; default-src 'none'`; inline display is limited to JPEG, PNG, GIF, WebP, audio and video (SVG and everything else are downloads). `open_stream(key, offset=0, length=None)` takes the byte range.

Upload rules: max `CHATBOT0_MEDIA_UPLOAD_MAX_BYTES`; images `image/jpeg`, `image/png` (max 5 MiB, Meta's limit) are sent
as `image`; `application/pdf`, `text/plain`, `application/msword`, `application/vnd.openxmlformats-officedocument.*`,
`application/vnd.ms-excel`, `application/vnd.ms-powerpoint` are sent as `document`; anything else 400 `"This file
type can't be sent on WhatsApp."`. The 24-hour window rule applies (409 `window_closed`).

## Changed existing endpoints

- `GET /api/auth/me`: `user.display_name` added (string or null).
- `POST /chat` (SMA-276): a visitor who asks for a person gets the bot's own reply saying a team member was asked to join;
  the website chat is flagged (`handoff_requested_at`, `needs_reply`) and Slack alerted. **Human takeover (part 2):** when a
  person has the chat, or took it over while the reply was being drafted, the bot says nothing and the answer is `200
  {"success": true, "response": null, "human": true}`: the message is in the inbox ("needs you"), in the bot's memory and
  Slack hears (throttled). A bot reply that was shown now also carries `"message_id"` (its `wa_messages` id) so the
  widget skips it when a poll delivered it first; `degraded` is unchanged.
- `GET /history` (SMA-276): `last_id` (integer, 0 when none) is added: the newest bot or person message id of the chat, where
  the widget's polling starts. A message a person from the business wrote has `"sender": "team"` and, when known,
  `"name"` (first name only, never an email address) next to `type` and `content`.
- **`GET /chat/updates?session_id=<uuid>&after=<message id, default 0>&origin=<host>`** (SMA-276): the widget's poll. The
  origin is validated like `/history` (`origin` or the `Origin` header must be a known site address) and the chat must
  belong to that site. 400 `{"success": false, "error": ...}` for a bad session id, `after` or origin. 200:
  `{"active": true, "mode": "bot"|"human", "agent": "Asha"|null, "messages": [{"id", "sender": "team"|"bot", "name":
  "Asha"|null, "content", "created_at"}], "more": false, "last_id": 123}`: bot and person messages after `after`, oldest
  first, at most 50 (`more: true`: ask again at once); `agent` is the first name of the person who has the chat (null in bot
  mode, without a name, or after a bot-loop pause); `last_id` is the newest id returned (else `after`). No chat for this
  session on this site: `{"active": false, "mode": "bot", "agent": null, "messages": [], "last_id": <after>}`. One
  statement on one connection; no event lines, no visitor messages, no other session's data.
- `Conversation.handoff_requested_at` now also appears on website chats.
- `/api/whatsapp/connections/<id>/send-template` (PR #119 test panel): the send also appears in the inbox thread
  (sender `system`); response unchanged.


## Removing a WhatsApp number
`DELETE /api/whatsapp/connections/<id>` (same tenant and enabled-account rules as changing a number; CSRF) deletes the
stored access token, sets `whatsapp_connections.removed_at`, and answers `{"success": true}`. The number then
disappears from the list and its own events are ignored. The app secret is kept: one Meta app can deliver its other
numbers' events to this number's webhook URL, and those are still verified and routed (a signed POST answers 200; the
GET handshake answers 403). Its chats stay and
`Conversation.connection_removed` is true (sending answers 409 `no_connection`). Connecting the same number again reuses the row.


## Jobs
`POST /jobs/person-reminders` (SMA-276): sends the "still waiting for a person" reminders that are due
(capabilities/person-request.md). Same OIDC authentication as `POST /jobs/periodic-summary`; 401 when refused, else
200 `{"status": "ok", "reminders": <count>}`. Safe to call concurrently (each reminder is claimed in the database).
Cloud Scheduler calls it every minute (defined in smallTechOrg/infra); with the in-process scheduler on it is not needed.
