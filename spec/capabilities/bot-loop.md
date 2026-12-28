# Capability: Bot-loop protection (SMA-246, WhatsApp)

## What It Does
When a WhatsApp chat looks like two bots talking to each other, the system stops the bot in that chat, tells the
other side once, marks the chat "Possible bot" and alerts Slack with @channel. No LLM call is spent on the loop.
Website chats get the same protection (SMA-276): `POST /chat` runs the same check on each visitor message in bot mode, with the same signals and limits, sends the same closing line to the widget, pauses the chat and alerts @channel.

## Detection
Deterministic, no LLM. One query over the chat's recent `wa_messages` (customer, bot and person messages, newest
first, at most 60, only those after the last mode change), then counting in `inbox/bot_loop.py`. It runs only in bot
mode, right after the customer message is recorded and before anything is drafted. A redelivered message is never
recorded twice, so it never counts. Two signals, the second in two forms; the limits are settings (`core/config.py`):

| Signal | Fires when | Settings (default) |
|---|---|---|
| repeat | The same customer text (case, spaces ignored; each run of digits is `#`) appears 3 or more times within 10 minutes. Texts shorter than 20 characters never count (a waiting person may send "hi" again). | `CHATBOT0_BOT_LOOP_REPEAT_COUNT` (3), `CHATBOT0_BOT_LOOP_REPEAT_MINUTES` (10), `CHATBOT0_BOT_LOOP_REPEAT_MIN_CHARS` (20) |
| too fast (burst) | More than 10 customer messages within 2 minutes. | `CHATBOT0_BOT_LOOP_BURST_COUNT` (10), `CHATBOT0_BOT_LOOP_BURST_SECONDS` (120) |
| too fast (run) | 4 bot replies in a row, each answered by the customer within 3 seconds (a person's message ends the run). | `CHATBOT0_BOT_LOOP_FAST_REPLIES` (4), `CHATBOT0_BOT_LOOP_FAST_SECONDS` (3) |

`CHATBOT0_BOT_LOOP_ENABLED=false` turns the check off. A check that fails (database error) never blocks the reply.

## On detection
1. The fixed closing line (`prompts/bot_loop_reply.txt`: "This looks like an automated chat, so I'll stop replying
   here. A team member will follow up if needed.") is sent through the bot gate and kept in the bot's memory.
2. `inbox_repo.pause_for_bot_loop`, under the row lock and only while the chat is still in bot mode under the same
   `mode_version`: mode `human`, `mode_version + 1`, `mode_changed_by` NULL (the system), `suspected_bot_at` set,
   `needs_reply` true, event line "Bot paused: this looks like an automated chat" (event `bot_loop`). No participant.
   A person who took over first wins: nothing changes and no alert is sent.
3. One Slack alert, `<!channel>` first, with the chat link (`alerts.bot_loop`). Throttled per chat: one per 30 minutes.

The same check covers file messages (media) in bot mode.

## After the pause
Human mode rules apply: no replies, the existing "customer is waiting" alert. The chat counts as needing attention
(Needs reply tab) and shows **Possible bot** in the list and the thread. A hand back, a takeover or any person's
message clears `suspected_bot_at`. After a hand back only newer messages are checked, so the old loop does not trip
the check again.

## Success Criteria
- [ ] Each signal pauses the chat; the closing line is the last bot message and the draft function is not called.
- [ ] A quick human chat (5 different messages in a minute, answered by the bot) is not paused.
- [ ] A redelivery of the same message never counts.
- [ ] A takeover that lands first is not overridden; no alert.
- [ ] The alert text starts with `<!channel>` and is sent once per chat per 30 minutes.
- [ ] Hand back clears the flag and `needs_reply`.
