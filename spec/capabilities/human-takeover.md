# Capability: Take over, reply, hand back

## What It Does
Lets any permitted staff member stop the bot in one WhatsApp chat, reply as themselves, and hand the chat back to the
bot, with the bot never talking over a person.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Conversation id | integer | inbox page | yes |
| Take over | button press or first keystroke (reason `button` / `typing`) | inbox page | — |
| Reply text | 1–4096 characters | composer | for a reply |
| Hand back | button press | inbox page | — |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Mode change + event line | `wa_conversations.mode`, `wa_messages` (event) | Postgres, thread |
| Human message with delivery status | `wa_messages` (`sender = human`, `sender_name`) | Postgres, thread, customer's WhatsApp |
| Bot memory of the human reply | AI message tagged `chatbot0_sender: human` (and `sender_name`) | `chat_table` |
| Bot answer to a waiting message on hand back | `wa_messages` (`sender = bot`), WhatsApp message | Postgres, thread, customer's WhatsApp |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| WhatsApp Cloud API | `POST /{phone_number_id}/messages` (text) | message stored `failed` with Meta's error, code and hint, shown red; token errors also flag the connection "needs attention" (existing alert) |

## Business Rules
- Only "Hand back to bot" returns a chat to the bot. Nothing else does: no timeout, no customer action.
- Any human send takes over first (same transaction), so "typing a reply takes over"; the UI also takes over on the
  first keystroke.
- The bot gate (architecture.md, data flow 2) guarantees: after a takeover is committed no bot message is sent in
  that chat — including a reply the LLM was still generating, the rest of a split reply, and replies to messages
  that arrived during the switch. A bot message claimed before the takeover appears above the takeover line.
- In human mode the bot does nothing for new customer messages (no LLM call); they are recorded, set "Needs reply"
  and send a throttled Slack alert (capabilities/person-request.md).
- A hand back answers a waiting message. When the customer's latest message (text or file) has no reply yet (they
  wrote while a person had the chat) and the 24-hour window is open, the bot writes one reply to it, inside the hand
  back request, through the bot gate with the new `mode_version`. The response says `bot_replied`. No person-request
  check on this path. If the LLM is down the customer gets the busy text (not saved in the bot's memory); any other
  error sends nothing, and the hand back still succeeds. If the person's or the bot's message is last, or the window
  is closed, nothing is sent. No database connection is held while the model or Meta answers.
- The bot tells a person's words from its own. A person's message in the bot's memory (a typed reply tagged `human`,
  a template tagged `template`, with the person's name when known) is shown to the model as `[Team member <name>]: ...`,
  and a fixed handover note (`prompts/handover_note.txt`) joins the system prompt when such a message is in the history.
  The note says: their prices, promises and decisions stand and are never contradicted; carry on what they started
  without asking again; never claim their words or start a reply with the label; after a hand back, answer the
  customer and do not repeat the team member. The stored history is not changed, and a label the model copies into
  its reply is removed.
- Shared inbox: several people may take over, reply and hand back in the same chat; each message shows its sender.
- Free-form replies only inside the 24-hour window (`last_inbound_at + 24h`, refused 60 s before); outside it the
  composer is replaced by the template panel (phase 2; labelled stub in phase 1).
- "Accepted" is not "delivered": the UI shows each status in words (ui.md).
- No opt-out, consent or send-limit checks in this build. > **Risk (accepted by the user):** people replying to
  many chats or sending templates freely can lower the number's Meta quality rating and messaging limits.

## Success Criteria
- [ ] `POST .../takeover` sets mode `human`, increments `mode_version`, adds one event "<name> took over"; a second
      call returns `changed: false` and adds nothing.
- [ ] In human mode, a webhook text message triggers no LLM call and no Graph send, and sets `needs_reply = true`.
- [ ] A takeover committed while `draft_reply` is running (stub that calls `set_mode` before returning) results in
      zero Graph sends for that reply and one `bot_suppressed` log line.
- [ ] A 3-part bot reply where the takeover happens after part 1 is claimed sends exactly part 1.
- [ ] Takeover then hand back during one LLM call: the stale reply is not sent (`mode_version` changed).
- [ ] `POST .../messages` in bot mode returns 201, the chat is human, the thread has the takeover event before the
      human message, and the fake Graph received exactly that text for that wa_id.
- [ ] Two different users reply in the same chat: both messages carry their own `sender_name`; both see it in "Mine".
- [ ] `POST .../messages` with `last_inbound_at` 25 h ago returns 409 `window_closed` and sends nothing.
- [ ] Meta answering 400 code 131047 stores the message `failed`, `error_code = 131047`, with the hint text, and the
      API answers 201.
- [ ] `POST .../handback` sets mode `bot`, clears `handoff_requested_at`, adds the event; the next customer message
      gets a bot reply.
- [ ] A hand back with the customer's message last and the window open sends exactly one bot reply to it
      (`bot_replied: true`); with the bot's or a person's message last, or the window closed, nothing is sent.
- [ ] A takeover landing while that reply is drafted sends nothing; an LLM outage sends the busy text; a draft error
      sends nothing and the hand back still returns 200.
- [ ] The hand back request holds no pooled connection while the reply is drafted or sent (`test_db_budget.py`).
- [ ] A person's reply and a template reach the model labelled `[Team member ...]:` with the handover note; plain bot
      messages do not (`test/chat/test_handover.py`). Live: after a team member's price, "so what was the price
      again?" gets that price (`test/live/test_handover_live.py`).
- [ ] The browser smoke: typing one character in a bot-mode chat switches the mode bar to "A person is replying".
