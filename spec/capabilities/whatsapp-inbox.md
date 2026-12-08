# Capability: WhatsApp inbox (list, thread, freshness, history)

## What It Does
Shows every WhatsApp chat of the signed-in user's tenant (all tenants for admins), past and new, as a WhatsApp-like
list and thread that stays current within a few seconds.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Signed-in user | session (Zer0 staff: admin or editor) | browser cookie | yes |
| View | all / needs reply / mine | list tabs | no (all) |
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

## Success Criteria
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
- [ ] The browser smoke (test/live) sees a new customer message appear in the open thread within 8 s without reload,
      on a 1280 px and a 390 px viewport.
