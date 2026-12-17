# Capability: Templates in the inbox and new chats (phase 2)

## What It Does
Lets staff send an approved WhatsApp template from a chat (the only option outside the 24-hour window) and start a
new chat with a template, all recorded in the inbox thread with delivery status.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Conversation id, or connection id + recipient number | integer / uuid + digits | thread or New chat dialog | yes |
| Template name, language | strings | template picker (PR #119 list) | yes |
| Header and body values | lists of text | picker inputs | as the template needs |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Template message (`kind = template`, rendered text, template name) | `wa_messages` row | thread, customer |
| New conversation (human mode) | `wa_conversations` row | inbox |
| PR #119 outbound log row and bot memory | `whatsapp_outbound`, `chat_table` | as PR #119 does today |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| WhatsApp Cloud API | template list (cached 60 s), template send | list: 502 with Meta's message; send: message stored `failed` with error, code, hint |

## Business Rules
- `whatsapp.outreach.send_template` gains `sender: dict | None = None` and `conversation_id: int | None = None`.
  It records the send in the inbox itself (one place, so the PR #119 test panel's sends also appear): get or create
  the conversation for (connection, recipient), then a `template` message (`sender = human` with the user, or
  `system` without), `status = accepted` + `wa_message_id`, or `failed` + error/code. Recording never makes a sent
  template look unsent: an inbox write failure is logged and the send result is still returned.
- An inbox template send takes over first (`inbox_repo.set_mode(id, "human", user, "template")` before calling
  `send_template`), like any human send, and makes the user a participant. The PR #119 test panel does not change
  the mode. New repository functions (phase 2): `get_or_create_conversation(connection: dict, wa_id: str, mode: str,
  user: dict | None) -> tuple[dict, bool]` and `record_template(conversation_id: int, sender: dict | None, text: str,
  template_name: str, language: str, ok: bool, wa_message_id: str | None, error: str | None, error_code: int | None)
  -> int`.
- A chat a person starts from the inbox is created in human mode (a person is handling it); the event line reads
  "<name> started this chat".
- A template is allowed inside and outside the window. Its send does not reopen the window; only a customer
  message does.
- Recipient: digits with country code, 7–15 digits (PR #119 rule). The same (business number, recipient) never
  gets a second conversation.
- Meta's WhatsApp ID is the key (SMA-244). Meta may accept a number typed without its country code, and the
  customer's reply then arrives from the full WhatsApp ID. A successful send answers
  `contacts: [{"input", "wa_id"}]`; when `wa_id` differs from the number sent, `send_template` uses it as the
  recipient from then on: the `whatsapp_outbound` row, the chat history session (`session_id_for(pnid, wa_id)`),
  the lead (`chat_info`), the returned `to`, and the inbox conversation. It is logged. A missing or odd `wa_id` (not
  7-15 digits) changes nothing.
  - "New chat" creates the conversation before the send, under the number as typed. After the send,
    `inbox_repo.rekey_conversation(conversation_id, wa_id)` runs under the row lock. No conversation exists for
    (business number, real wa_id): the row gets the real `wa_id` and `session_id`. One exists: the template message
    is recorded in that one, it is taken over (human mode), and the just-made conversation is deleted when it holds
    only event lines. `start_chat` then returns the real conversation, and 200 (not 201) in the merge case.
  - A template sent into an existing chat follows the same rule: the chat is re-keyed when Meta's `wa_id` differs
    from its key and is free; when it is taken, the message goes to the chat that owns it.
  - Chats already split before this fix are left alone.

## Success Criteria
- [ ] `POST /conversations/<id>/template` with fake Graph returning a wamid: 201, message `kind = template`, body =
      rendered text, `template_name` set, status `accepted`; a later `delivered` webhook updates it.
- [ ] Outside the window the composer shows the picker; sending works (no `window_closed`).
- [ ] `POST /conversations` for a new number creates a human-mode chat with the "started this chat" event and the
      template message; repeating it for the same number returns 200 and the same conversation id.
- [ ] A PR #119 test-panel send creates/updates the chat with a `system` template message and leaves the mode alone.
- [ ] Fake Graph refusing with code 132001 stores the message `failed` with that code; the API answers 201.
- [ ] Fake Graph answering `contacts[0].wa_id` = `91...` for a number typed as 10 digits: the new chat has the
      `91...` wa_id, and an inbound message from `91...` lands in the same conversation (no second chat).
- [ ] Same, when a chat for `91...` already exists: the template joins it (human mode), no empty chat is left, the
      API answers 200.
- [ ] `wa_id` equal to the typed number: nothing changes.
- [ ] Browser smoke: open New chat, pick a template with one body value, send; the new chat opens and shows the
      rendered text with "Accepted by WhatsApp, not delivered yet".
