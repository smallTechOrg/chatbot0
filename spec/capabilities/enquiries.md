# Capability: Enquiries (the Overview page, backend: PR B)

## What It Does
An **enquiry** is a chat (one `chat_info` row, one per chat session, both channels) that the business should follow
up. The Overview page lists them as cards: what the chat was about, whether action is needed and what, and a state
(Open, Closed, Archived). It is a light triage list, not a CRM: a state, one notes field, one action line and a
history. There is no cross-channel merge (a customer on WhatsApp and on the web is two enquiries; merging is later).

## What makes a chat an enquiry
Decided by whoever acted last, in this strength order: a person (`manual`), contact details the visitor left
(`contact`: an email or a phone number; a name alone does not count), the AI (`ai`).

- "Mark as enquiry" / "Not an enquiry" by a person wins over everything and is never overridden by the AI or by
  contact details.
- Contact details make the chat an enquiry unless a person said it is not. The AI never overrides contact details.
- The AI says it in the summary call (below). `is_enquiry` NULL means not decided yet: the list shows such a chat as an
  enquiry (nothing disappears before the AI has looked) with the badge `unclassified`.

## State
`open`, `closed`, `archived`; `enquiry_state` with `state_source` (`ai`, `manual`, `rule`).

- The AI suggests `open` or `closed` in the summary call. It never overrides a manual state and never moves an
  archived enquiry.
- **Reopen**: a new non-trivial customer message (same trivial rule as summaries, `enquiries/trivial.py`) on a closed
  or archived enquiry sets it `open` (`state_source` = `rule`, event "Reopened: new message"), even if a person closed
  it: the customer wrote again. A greeting or thanks does not reopen. The chat itself un-archives on any new message,
  as before.
- **Quiet rule**: an enquiry (decided as one, state not set by a person) with no activity for 30 days and no action
  needed (no AI action, no waiting reply) is archived with its chat (`state_source` = `rule`, event "Archived: no
  activity for 30 days"). Runs at the end of each summary job, at most 200 a run.
- Archiving an enquiry archives its chat (`wa_conversations.archived_at`); leaving the archive un-archives it. Deleting
  an enquiry soft-deletes it and its chat. The Inbox keeps hiding archived and deleted chats.
- Legacy rows (before this change): the data migration `2026-12-17-enquiries-from-status-and-contact` runs once and
  maps `status` CLOSED to `closed`, anything else to `open` (`state_source` `ai`, so the AI may refine it), and marks
  rows with an email or phone as enquiries by contact. Everything else stays undecided until classified. The old
  `status` column is kept in step when a person closes or reopens (CLOSED / OPEN); `enquiry_state` is the truth.

## The action line
Computed for open enquiries only, in this order: possible bot (`suspected_bot_at`) > the customer asked for a person
(`handoff_requested_at`) > a reply is waiting (a person has the chat, mode `human`, and the last message is the
customer's; `since` = the customer's last message) > the AI's `action_needed` > none ("No action needed"). Closed,
archived and not-an-enquiry rows show none. "Needing action" counts open enquiries with `needs_reply` or an AI action.

## The AI: one call per chat
The summary job's existing call (first summary `prompts/summary_prompt.txt`, later summaries
`prompts/summary_update_prompt.txt`) returns JSON with the summary and the classification:
`{"summary", "update" (later summaries only), "is_enquiry": bool, "state": "open"|"closed", "action": "<=120 chars"}`.
The prompts define an enquiry as real buying or service intent (price, service, quote, booking, demo, availability, a
problem with an order) and the action as the next concrete step for the business, "" when nothing is needed. Bad JSON
or unusable fields: today's fallbacks (plain text is the summary), no classification change. Slack posts are
unchanged (summary or update line).

## Categorising existing chats
Inside the summary job, after Slack: up to 60 chats a run (`CHATBOT0_SUMMARY_CLASSIFY_BATCH`) with `classified_at` NULL and a visitor
message, newest first, excluding chats just summarised, each with the same call (the full-conversation prompt). It
refreshes the summary, keeps the update line, **posts nothing to Slack** (a chat with no summary is stamped as
notified). A reply that is not the JSON marks the chat looked at (not asked again); an LLM failure is retried next run.

## History
`enquiry_events (id, session_id, kind, from_value, to_value, user_id, created_at)`; `user_id` NULL = AI or a rule.
Kinds: `state`, `reopened`, `auto_archive`, `enquiry`, `enquiry_contact`, `deleted`.

## The Overview page (PR C)
The page that shows these cards is specified in [../ui.md](../ui.md) ("Overview page"). It only uses the API above: the
tabs and counts come from `stats.counts`, "Needs action" is `attention=1`, a state change is `PATCH` (one card) or
`bulk` (several, and Undo), "Not an enquiry" is `is_enquiry: false` (`not_enquiry` in bulk) and "Mark as enquiry" is
`is_enquiry: true`. Undo of "Not an enquiry" sets `is_enquiry` to true (a manual yes; it was possibly undecided before).
Delete has no Undo (there is no restore endpoint).

## Success Criteria
- [ ] The summary call stays one per chat; a first summary and an update both classify.
- [ ] Manual choices (enquiry mark, state) are never overridden by the AI; a customer's new message reopens.
- [ ] The classification pass posts nothing to Slack and is capped at `CHATBOT0_SUMMARY_CLASSIFY_BATCH` (60) chats a run.
- [ ] The Overview page shows the action, summary and update on every card, changes state with Undo, bulk actions, filters and
      notes, at 1280 and 390 px, dark and light (`test/live/test_overview_browser.py`).
- [ ] The Overview list is keyset-paged, tenant-scoped, one pooled connection, within the round-trip budget
      (`test/inbox/test_db_budget.py`).
