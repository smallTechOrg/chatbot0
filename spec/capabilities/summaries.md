# Capability: Summaries give updates (SMA-245)

## What It Does
The hourly job (`summary/periodic.py`) writes a one-line summary per chat for Slack and the dashboard. A chat is
summarised again only when something new was said, and a later summary reports what is new instead of repeating the
whole chat.

## When a chat gets a summary
A chat (one with a `chat_info` row and a message in the last `SUMMARY_WINDOW_DAYS`) needs a summary when:
- it has none yet (first summary), or
- since its last summary (or last skip) there is a new customer message that is not trivial, or a new team message
  (an AI message tagged `chatbot0_sender` = `human` or `template`).

The bot's own messages never trigger one. The check is one SQL query (`find_summary_candidates`), no per-chat reads.

Trivial means only greetings, thanks or acknowledgements, up to three words from a fixed list ("hi", "hello",
"ok", "okay", "thanks", "thank you", "sure", "yes", "no", a thumbs-up, and close variants), with punctuation. The
pattern is `TRIVIAL_MESSAGE_PATTERN` in `summary/periodic.py`. > **Assumed.**

A chat with newer messages that did not trigger is skipped: `chat_info.summary_checked_at` is set to the time of its
last message, so the next run does not pick it up again. A later real message triggers it.

## What a summary looks like
- **First summary**: unchanged (`prompts/summary_prompt.txt`, one sentence). Slack shows the summary.
- **Later summary**: one LLM call (`prompts/summary_update_prompt.txt`) with the previous summary, the messages since
  it and up to 6 earlier lines for context. It returns JSON `{"summary": <refreshed full summary>, "update": <one
  sentence, at most 20 words, on only what is new>}`. Both are stored (`summary`, `summary_update`,
  `summary_update_at`). Slack shows `Update: <update>` for the chat. If the reply is not that JSON, the job makes a
  plain full summary (a second call) and stores no update.
- The dashboard lead card shows the summary and, under it, the latest update. A resent unsent summary keeps its update.

A chat whose previous summary is the "did not write anything" line counts as a first summary.

## Enquiry classification
The same call also classifies the chat for the Overview page (enquiry or not, open or closed, next action): see
[enquiries.md](enquiries.md). Both prompts now return JSON; a first summary reads `{"summary", "is_enquiry", "state",
"action"}`. A plain-text reply (or JSON without a usable summary) keeps today's behaviour: plain text is the summary,
no classification. Still one call per chat, and Slack shows the same lines. Older chats are classified in small
batches by the same job without a Slack post.

## Success Criteria
- [ ] Bot-only new messages: no LLM call, no Slack line, cursor moved.
- [ ] Only trivial customer messages: no LLM call, cursor moved; a later real message triggers.
- [ ] A new real customer message or a team message triggers exactly one LLM call, and Slack shows "Update: ...".
- [ ] A first summary is made as before and shows the summary.
- [ ] Bad JSON gives a plain summary and no update line.
