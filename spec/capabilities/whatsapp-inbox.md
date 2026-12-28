# Capability: Inbox (WhatsApp and website chats: list, thread, freshness, history)

## What It Does
Shows every WhatsApp chat of the signed-in user's tenant (all tenants for admins), past and new, as a WhatsApp-like
list and thread that stays current within a few seconds.

> Since SMA-174 (phase 1b) chats can be **archived** and **deleted** (one or in bulk), and the list filters by date.
> See "Organising" at the end.
>
> Since SMA-174 (phase 1a) the Inbox also lists **website chats** (the widget's `/chat`), read-only. The rest of this
> page describes WhatsApp; the website rules are in "Website chats" at the end.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Signed-in user | session (Zer0 staff: admin or editor) | browser cookie | yes |
| View | all / needs attention / mine / archived | list tabs | no (all) |
| Date range | from / to moments | Filters panel | no |
| Search | name or number text | search box | no |
| WhatsApp number, site | connection id, domain key | selects | no |
| Cursor / since | opaque strings | previous response | no |
| Inbound messages and delivery statuses | Meta webhook | WhatsApp Cloud API | — |
| Existing WhatsApp conversations | `chat_info` + bot history | database (backfill) | — |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Chat list, thread, changes | JSON (api.md) | inbox page |
| Conversation and message rows | `wa_conversations`, `wa_messages` | Postgres |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| Postgres | indexed reads, writes | API 500 "Something went wrong."; the page shows "Reconnecting…" and keeps polling |

## Business Rules
- A chat belongs to the tenant that owns its site (domain key); a non-admin never sees another tenant's chat (404).
- Every customer message is recorded (both modes) with `status = received`; every bot and human message with its
  delivery status; status only moves forward and `failed` always wins (data.md).
- "Needs reply" follows the single rule in data.md. "Mine" = chats the user took over, handed back or sent in.
- List order: latest message first; events do not reorder.
- Past chats are imported (architecture.md, "Backfill"): every WhatsApp chat whose sender can be identified, with
  its history; imported bot messages have no delivery status. A chat whose sender cannot be identified is not shown
  (counted as `unmatched` in the log).
- Freshness by polling with incremental `changes` calls; no websockets.

## Website chats (SMA-174, phase 1a)
- Every exchange of the website widget (`POST /chat`) is recorded as a `web` conversation keyed by the chat session:
  the visitor's message and what they were shown (the bot's answer, or the busy / limit line). Recording happens after
  the answer, in one short transaction; a failure never affects the visitor.
- Existing website chats whose visitor wrote within the summary window are imported in small resumable batches.
- The list shows them with a **Web** badge and the site; the title is the visitor's name once known, else "Web
  visitor" and the last 4 characters of the session. A channel filter (All / WhatsApp / Web) works on the list and on
  `changes`; search, Needs reply, Mine and the site filter work for both channels.
- A person can take over, reply and hand back a web chat as on WhatsApp (SMA-276, capabilities/human-takeover.md); a web
  chat has no template, file, 24-hour window or delivery line (API: 409 `web_not_supported` for templates and files).

## Organising (SMA-174 phase 1b)
- **Archive** hides a chat from the default list, from Needs attention, Mine and their counts; the **Archived** tab
  shows it. A new customer or visitor message brings it back by itself, with the event line "Un-archived: new
  message". **Restore** does the same by hand.
- **Delete** is a soft delete: the chat is hidden for everyone (list, `changes`, open answers 404, Leads), its rows stay in
  the database, and there is no restore in the app (an admin clears `deleted_at`). If the customer writes again on
  WhatsApp the message is still recorded and the bot still answers as before, and the chat stays deleted.
- Anyone who can see a chat may archive, restore or delete it, one at a time or up to 100 at once (a checkbox
  toolbar with a confirm that names the count). Each change leaves an event line with the person's name.
- Filters: channel, needs attention, site, WhatsApp number, date range (`from` / `to` on the last message). Newest
  message first.
- Leads page (replaced by the Overview page in PR C, ui.md): sorted by the last message, channel and date filters, "Open in Inbox", attention badges (ui.md).

## Success Criteria
- [ ] Archive hides a chat from the default list, Needs attention and Mine and shows it under `view=archived`;
      `changes` returns it with `matches: false` for the default view; archiving twice adds one event line.
- [ ] A new WhatsApp or web message un-archives the chat with one "Un-archived: new message" line; a deleted chat
      stays deleted (and archived) when the customer writes, and the message is recorded.
- [ ] Delete makes the chat 404 for read and write, hides it from list, `changes` and Leads; another tenant's chat
      is `not_found` in bulk and 404 alone; bulk takes 1-100 ids and reports each one.
- [ ] `from` / `to` narrow the list and `changes`; a bad value is 400.
- [ ] Leads come back newest message first with `conversation_id`, attention fields and `archived`.
- [ ] The browser test chooses chats on a 1280 and a 390 px viewport, archives them after a confirm, finds them under
      Archived, restores one, sees a customer message bring one back, deletes one from the Actions menu, and the
      filter bar fits at 390 px.
- [ ] After a webhook text message, `GET /api/inbox/conversations` returns that chat first with the message as
      preview, and `GET .../conversations/<id>` returns the customer message with `status = "received"`.
- [ ] A user of tenant A gets 404 for a chat of tenant B; an admin gets 200; tenant A's list never contains B's chats.
- [ ] With 120 chats, paging with `limit=50` returns 50, 50, 20 rows, no duplicates, `next_cursor` null at the end,
      ordered by `last_message_at DESC, id DESC`.
- [ ] `changes?since=<cursor>` returns a chat whose message status changed after the cursor, and a row whose
      `needs_reply` became false comes back with `matches: false` under `view=needs_reply`.
- [ ] Search "asha" finds "Asha K"; search "3210" finds wa_id `919876543210`; search "100%" does not error.
- [ ] A Meta `delivered` then `sent` status leaves the message at `delivered`; `failed` after `read` sets `failed`
      with error and code, and the conversation's `last_outbound_failed` becomes true.
- [ ] Backfill: given 3 legacy WhatsApp `chat_info` rows (2 with matching mobile, 1 overwritten) and 7 history rows,
      the first run creates 2 conversations and imports exactly their history rows in order; a second run imports
      nothing new; history rows written after `live_since` are never imported.
- [ ] After `POST /chat`, the web conversation exists with the visitor's message and the bot's answer, `channel =
      "web"`, null number fields; a second message adds to the same conversation; recording an error does not change
      the answer; no connection is held while the model works; a session id of a WhatsApp chat is never written to.
- [ ] `?channel=web` returns only web chats (list and changes); a web chat answers 409 `web_not_supported` to template and
      file; take over, hand back and send work (human-takeover.md, website).
- [ ] Web backfill: chats older than the window, greeting-only sessions, other channels, rows without a site and
      non-UUID sessions are skipped; a second run, or a reset mark, never doubles a message; it works in batches and
      resumes from the mark.
- [ ] The browser smoke (test/live) sees a new customer message appear in the open thread within 8 s without reload,
      on a 1280 px and a 390 px viewport.
