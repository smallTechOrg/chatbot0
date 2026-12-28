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

- **Web chats** (SMA-276): the header shows `display_name` and "Website chat · <site>", then the same mode bar (Take over /
  Hand back to bot) and the same composer (typing takes over, emoji button, Enter sends). Not shown for web: the window
  timer, the attach button, the closed-window and template panel, and the delivery line under a message (nothing is sent
  to Meta). Messages show as for WhatsApp (visitor left, bot and people right with their label).
- **Chat widget** (the visitor's side, not themed): a message from a person on the team has a bordered bubble with
  "<first name> · Team" above it (or "Team member"), apart from the bot's; while a person has the chat a status line
  above the input says "You're chatting with <name> from the team" or "A team member has joined the chat". The widget
  polls every 3 s while open and visible.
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

## Overview page (Overview redesign, PR C)

`/dashboard/` is **Overview**: where the work happens. It replaces the old Leads table (the `/api/leads` endpoints
stay for MCP and admin; this page does not use them). A busy owner should know in two seconds, card by card, what each
chat was about and whether they must act. Data: `GET /api/overview/enquiries`, `GET /api/overview/stats`,
`PATCH /api/enquiries/<id>`, `POST /api/enquiries/bulk`, `GET /api/enquiries/<id>/events` (api.md, capabilities/enquiries.md).
Code: `frontend/src/components/overview/`, pure helpers in `lib/enquiries.ts`.

**Layout** (max 960 px, centred; one column on a phone): title and a keyboard "?" popover (desktop); a **stats strip** of three
tiles (Open enquiries, Need action, New chats today), each a button that applies the matching filter; a one-line plan
usage text with a small bar; **state tabs** Open, Closed, Archived, Not enquiries with the counts from `stats.counts`;
a row of search, the **Needs action** toggle and a **Filters** popover (channel All / WhatsApp / Web, website when the
account has several, last activity Any time / Today / 7 days / 30 days / Custom); the filters that are on show as removable
chips (+ "Clear all"). Needs action means open enquiries that need a person and replaces the tab. On a phone the tab row
scrolls sideways inside itself with an edge fade (never the page) and Filters opens as a **bottom sheet**.

**Card** (12 px radius, 1 px line, calm surface): a **top strip is the action**, the most prominent element, icon + text,
coloured by kind: possible bot (red, robot), customer asked for a person (gold, hand), reply waiting (gold, clock: "Reply
waiting since 10:42" today, "for 2 days" older), the AI's step (ink, arrow), no action (muted, check). Closed, archived and
not-an-enquiry cards show a muted state label instead. Then: the name (bold) with tap-to-copy phone and email chips (admins
also see the tenant); a muted context row (channel icon, site, relative time, full date on hover); the **summary** at body
size, up to 4 lines then an inline "Show more" (never behind a click; "Summary coming soon" when there is none); the
**latest update** ("Update . 2 h ago", a left rule); badges (Contact left, With a person, Unclassified, Possible bot); the
footer: **Open chat** (primary; link to `/dashboard/inbox/?c=<conversation_id>`, disabled with a tooltip when there is no
chat yet), a **state menu** (Open / Closed / Archived / Not an enquiry / Delete..., and Mark as enquiry for a not-enquiry),
**Notes** (inline textarea, saved on blur with a quiet "Saved") and **History** (loads the events lazily: "Closed by Una .
3 Dec 10:42", "Reopened: new message").

**Selecting and bulk:** a checkbox at the top left of every card (visible on hover or focus on desktop, always on a
phone) and "Select all" above the list. Any selection shows a sticky bottom **bulk bar**: "N selected" with Open / Close /
Archive / Not an enquiry (the one that equals the current tab is left out; the Not enquiries tab offers Mark as enquiry),
Delete... and Clear. Delete (one or many) always asks first, with the count, and cannot be undone here.

**Changes are optimistic:** the card slides out at once, the tab counts move, and a toast with **Undo** (5 s) puts the
previous state back (a bulk undo restores each card's own previous state). A failed change shows an error toast and the
list is reloaded. Delete has no Undo.

**Freshness:** the list and stats refresh every 30 s while the tab is visible: the first page is merged by `session_id`
(no flicker; expanded cards, open notes and the selection are kept); "Load more" pages with the keyset cursor.
Search is debounced (300 ms).

**States:** skeleton cards while loading; per-tab empty states ("No open enquiries", "No closed enquiries", "No archived
enquiries", "Nothing needs you. Nice." for Needs action, "No enquiries match these filters" with Clear filters); an error
banner with Retry.

**Keyboard and accessibility:** cards are focusable articles named by who and what; j / k move between cards, x selects,
o or Enter opens the chat, e archives, c closes, Esc clears the selection, ? lists them (disabled while typing or while a
dialog or menu is open). Real buttons and links, labelled controls, focus rings, tabs with arrow keys, `aria-live` counts
and toasts, `prefers-reduced-motion` turns the animations off.

**App shell fix:** the top menu's row scrolls inside itself with an edge fade, so "Admin" is reachable on a 390 px phone.

Tests: `OverviewPage.test.tsx`, `lib/enquiries.test.ts` (vitest) and `test/live/test_overview_browser.py` (Playwright at 1280
and 390: card content, Open chat, state change + Undo, bulk archive and delete confirm, notes and history, filters, empty,
loading and error states, keyboard, no sideways scroll). `OVERVIEW_SHOTS_DIR=<dir>` also saves the review screenshots.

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
- Each WhatsApp number has **Remove number** (red) with a confirm that says the access token is deleted, chats stay
  read-only, and to also remove/unsubscribe the number in WhatsApp Manager. A chat of a removed number shows "This number
  was removed" and has no composer (`connection_removed` on Conversation).
