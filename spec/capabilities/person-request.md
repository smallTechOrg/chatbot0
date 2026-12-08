# Capability: Customer asks for a person (AI detection + Slack alert)

## What It Does
When a customer in a bot-mode WhatsApp chat asks for a human, the bot answers that someone will reply, the chat is
flagged "Asked for a person", and Slack gets an alert with a link to the chat; a person still takes over by hand.

## Inputs
| Input | Type | Source | Required |
|---|---|---|---|
| Customer message | text | webhook | yes |
| Up to 4 earlier messages | `[{sender, body}]` | `wa_messages` | no |

## Outputs
| Output | Type | Destination |
|---|---|---|
| Fixed reply (`prompts/handoff_reply.txt`) | WhatsApp text, through the bot gate | customer |
| `handoff_requested_at`, `needs_reply`, event line "Customer asked for a person" | rows | Postgres, thread |
| Slack alert | incoming-webhook post | tenant's Slack (when set and on) and the global channel |
| Customer-waiting alert (human mode) | incoming-webhook post | same |

## External Calls
| System | Operation | On Failure |
|---|---|---|
| router0 | one classifier call (agent.md) | treated as "no request"; logged `[HANDOFF] error=<type>` |
| Slack incoming webhook | POST | logged (type only, never the URL); the chat flag still shows in the inbox |

## Business Rules
- Detection runs only in bot mode and only when the message is not blocked by the trial/plan caps.
- Detected: the drafted bot reply is discarded; the fixed reply is sent instead; the bot stays in bot mode.
- Alert text and link: architecture.md, "Alerts". Throttled: one "asked for a person" alert per chat per 30 min;
  one "new message in a chat a person has taken over" alert per chat per 15 min (human mode).
- The flag clears on takeover, hand back, or any human send.
- Slack shows the customer's name, the last 4 digits of the number and the message clipped to 200 characters.

## Success Criteria
- [ ] Live eval (agent.md) passes: at least 15 of 16 correct, at most one "true" case missed.
- [ ] With `detect` stubbed to true: the customer gets exactly `HANDOFF_REPLY`, the chat has
      `handoff_requested_at`, `needs_reply = true`, one event line, and one Slack post containing
      `/dashboard/inbox/?c=<id>`.
- [ ] A second request within 30 min sends the fixed reply again but no second Slack post.
- [ ] `detect` raising internally / router0 down: the customer gets the normal bot reply (or the busy reply), no
      flag, no alert.
- [ ] In human mode a customer message posts at most one "waiting" alert per 15 min and never calls the classifier.
- [ ] Live journey (fake Graph, real router0): "Can I talk to a real person please?" makes the fake Graph receive
      `HANDOFF_REPLY` and the fake Slack receive one post with the chat link.
