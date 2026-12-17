# UI: Inbox (SMA-158; website chats SMA-174)

One new signed-in page, **`/dashboard/inbox/`**, with an "Inbox" item in the dashboard nav (after "Overview"; the menu is Overview, Inbox, Sites, Settings; the Inbox item shows a gold count of chats needing a person, from `GET /api/inbox/attention`, polled every 30 s).
`/dashboard/inbox/?c=<conversation id>` opens that chat (Slack links use it). WhatsApp-like: a chat list and a
thread. It must work on a phone browser (390 px wide) as well as a desktop.

## Layout

- **Desktop (>= 768 px):** the page fills the viewport below the dashboard header (no page scroll; each pane scrolls
  on its own). Left pane 360 px: the chat list. Right pane: the open thread, or "Pick a chat" when none is open.
- **Phone (< 768 px):** one pane at a time. The list fills the screen; tapping a chat shows the thread full screen
  with a back arrow ("Chats") in its header; the browser back button returns to the list (the `c` query parameter
  drives which pane shows). The reply box stays above the on-screen keyboard (uses `100dvh`).

## Chat list

- The Inbox is only for chatting (PR A of the Overview redesign). Top, kept small so it fits a phone: the title with
  **New chat**; tabs **All | Needs you | Mine** (Needs you is the `needs_reply` view and shows a gold count of the loaded
  rows); a search box ("Search name or number"); channel chips **All | WhatsApp | Web** (sent as `channel`). No select
  mode, bulk toolbar, archive/restore/delete actions or Filters panel: organising chats (state, archive, delete, filters)
  happens on the Overview page. Archived and deleted chats stay out of the list (the API keeps `view=archived`, the
  archive/delete/bulk endpoints and the number/site/date filters for the Overview). Admins see the tenant name on each row.
- Web rows carry a dark **Web** chip and the site (`domain_key`) before the other chips; the title is the contact name,
  else "Web visitor" and the last 4 characters of the session.
- Row: initials avatar; `display_name`; the time of the last message (today: `10:42`; this week: weekday; older:
  `9 Dec`); the preview prefixed `<last_message_sender_name>:` (a person), `Bot:` (the bot), nothing (the customer); chips: **Needs you** (gold), **Person replying** (mode human), **Asked for a person** (red, `handoff_requested_at`), **Possible bot** (red, `suspected_bot_at`), and a red
  "!" with "Not delivered" when `last_outbound_failed`.
- Infinite scroll: "Load more" at the bottom while `next_cursor` is set.
- Empty states: "No chats yet." / "Nobody is waiting for you. New requests show up here." / "You haven't worked on any chat yet." / "No chats match."
- **New chat** button at the top. Phase 1: shown disabled, labelled "Start a chat with a template — coming next".
  Phase 2: opens the New chat dialog.

## Thread

- **Web chats are read-only for now (SMA-174 phase 1a).** The header shows `display_name` and "Website chat · <site>";
  there is no mode bar, no window timer, no composer, no template picker and no attach button. One muted line sits where
  the composer would be: "Replying to website chats is coming soon." Messages show as for WhatsApp (visitor left, bot
  right with its "Bot" label; the delivery line shows "Sent").
- **Actions menu** in the header (both channels): **Archive** (**Restore** when archived) and **Delete** (asks first).
  An archived chat shows a note under the header: "This chat is archived. A new message from the customer brings it
  back to the list." Delete returns to the list; a chat deleted by a colleague shows "This chat is no longer
  available." Event lines: "<name> archived this chat", "<name> restored this chat", "<name> deleted this chat",
  "Un-archived: new message".
- **Header:** back arrow (phone), `display_name`, `+wa_id`, site and business number in small text; the **mode bar**:
  - bot mode: "The bot is replying" + button **Take over**;
  - human mode: "A person is replying — taken over by <name>, <time>" + button **Hand back to bot** (reads
    "Handing back…" while the request runs: the bot may be answering a message that was waiting);
  - paused by the system (`suspected_bot_at`): a red **Possible bot** chip and "The bot stopped replying - this
    looks like an automated chat, <time>" + **Hand back to bot**.
  - **Window timer** on the right: "Reply window: 3 h 12 min left" (under 1 h: amber, minutes), "Reply window closed
    2 h ago" (grey), "No message from the customer yet" when `last_inbound_at` is null. Updates every 30 s.
- **Messages**, oldest at the top, "Load earlier messages" at the top while `has_more`. Day separators ("Today",
  "Yesterday", "Mon 7 Dec").
  - Customer: left, white bubble.
  - Bot: right, light grey bubble, small label "Bot".
  - Human: right, light green bubble, small label with the sender's name ("You" for the current user).
  - Template (phase 2): like a human bubble with a "Template: <name>" label.
  - Event lines: centered small grey text with the time: "Asha took over · 10:42", "Asha handed the chat back to the
    bot · 11:05", "Customer asked for a person · 10:40", "Bot paused: this looks like an automated chat · 10:41".
  - **Delivery status** under every bot/human bubble, text not only icons: `pending` "Sending…" (after 2 minutes:
    "Not confirmed — may not have been sent"), `accepted` "Accepted by WhatsApp, not delivered yet", `sent` "Sent",
    `delivered` "Delivered", `read` "Read" (blue), `failed` red "Not delivered: <error> (code <n>)" plus the hint
    when there is one. Imported history (status null): no status line.
  - Media (phase 1): customer media shows as a grey chip "[Photo]", "[Voice message]", "[Document]" with "Files
    arrive in a later update". Phase 3: images inline (tap opens full size in a new tab), audio/video players,
    documents as a chip with file name, size and a download link; "Couldn't save this file" when `status` failed.
- **Composer** (bottom):
  - Window open: a growing text box (max 6 lines) "Write a reply" and **Send**. Desktop: Enter sends, Shift+Enter
    new line; phone: Enter is a new line, Send button sends. Sending disables the button and shows the message at
    once with "Sending…".
  - **Typing takes over:** in bot mode, the first keystroke calls takeover (`reason: "typing"`) once; the mode bar
    switches to human and a notice shows "You took over. The bot is paused until you hand back."
  - Attach button (paper clip): phase 1–2 disabled with the tooltip/label "Images and files — coming soon"; phase 3
    opens the file picker (images and documents, see api.md), shows a preview row with an optional caption.
  - **Window closed:** the text box is replaced by a panel "The 24-hour reply window is closed. WhatsApp only allows
    an approved template now." Phase 1: plus a disabled "Choose a template — coming next" button. Phase 2: the
    **template picker**.
- Errors: a failed action shows a red line above the composer with the server's message; polling failures show a
  small "Reconnecting…" bar at the top of the pane until a poll succeeds.

## Leads page (SMA-174 phase 1b)

`/dashboard/` lists leads newest message first (the API sorts them). Added to the search, status and website filters:
channel buttons (All channels / WhatsApp / Web), **Last message** (Any time / Today / 7 days / 30 days / Custom, same
rules as the Inbox), and **Show archived** (off: archived chats' leads are hidden; deleted ones never show). A row
shows attention badges (Asked for a person, Possible bot, Needs attention, A person has it, Archived), the time of
the last message, and an **Open in Inbox** link to `/dashboard/inbox/?c=<id>` when the lead has a chat. The summary and
latest update show when a row is opened. No new lead fields: enquiries come in phase 3.

## Template picker (phase 2)

A sheet (full screen on phone, a panel above the composer on desktop): the connection's templates, sendable first
(name, language, category, preview of header/body/footer); not sendable ones greyed with their `problem`. Choosing
one shows one input per `{{n}}` (header then body, labelled "Header value 1", "Body value 1"...), a live preview of
the rendered text, and **Send template**.

## New chat dialog (phase 2)

Fields: **From** (WhatsApp number select, only numbers with a WhatsApp Business Account id), **To** ("Number with
country code, e.g. 919876543210"), then the template picker. On success it opens the chat. When that number already
has a chat with this business number, it opens that chat (the template is sent there).

## Freshness

The list refreshes every 4 s and the open thread every 3 s while the tab is visible (architecture.md, "Freshness").
New messages appear without moving the scroll position, unless the user is at the bottom, then it follows. A newly
arrived customer message in another chat moves that row to the top.

## Real vs stubbed, per phase

| Surface | Phase 1 | Phase 2 | Phase 3 |
|---|---|---|---|
| List, filters, search, Mine, Needs reply | real | | |
| Thread, events, delivery status, window timer | real | | |
| Take over / Hand back / typing takeover / text reply | real | | |
| New chat button | disabled, labelled | real | |
| Window-closed template picker | disabled, labelled | real | |
| Attach button, media view | disabled / "[Photo]" chips, labelled | | real |


## Theme, Settings and removing a WhatsApp number (Overview redesign, PR A)

- Dark is the default theme; light is chosen with the toggle (app header, site footer) and kept in localStorage
  (`chatbot0-theme`). `data-theme` on `<html>` is set before paint; tokens live in `src/styles/site.css`. The embeddable
  chat widget is not themed (it follows the customer's site).
- `/dashboard/settings/` has tabs **Slack | WhatsApp** (`?tab=whatsapp`); `/dashboard/whatsapp/` redirects there.
- Each WhatsApp number has **Remove number** (red) with a confirm that says the token and secret are deleted, chats stay
  read-only, and to also remove/unsubscribe the number in WhatsApp Manager. A chat of a removed number shows "This number
  was removed" and has no composer (`connection_removed` on Conversation).
