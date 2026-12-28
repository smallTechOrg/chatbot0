# Agent design: human takeover (SMA-158)

Outcome of the AI-native lens: **AI augments the product** (`patterns/agentic-ai.md`, outcome 2). The inbox,
takeover, hand back, delivery status, templates and media are conventional. The only AI addition is detecting that
**the customer asks for a person**. The existing sales bot (`chat/engine.py`) is unchanged in behaviour; it only
gains `draft_reply` (generate without writing history) so a reply can be dropped by the bot gate.

## Opportunities considered

| Opportunity | Decision | Rationale |
|---|---|---|
| Detect "customer asks for a person" | **Build** (phase 1) | Intake requirement; phrasing varies by language ("kisi insaan se baat karni hai", "call me", "real person?"), so a keyword list would miss most of it. |
| Draft suggestions for the human replier | Rejected | Intake: no AI help for the replier. |
| Conversation summary at takeover | Rejected | Intake: no summaries. The thread itself is the context. |
| Sentiment / urgency ranking of the list | Rejected | Not asked; "needs reply" + recency order is the triage the intake chose. |
| Auto hand back after the human goes quiet | Rejected | Intake: the bot resumes only when handed back. |
| Auto takeover on detection | Rejected | Intake: a human still takes over manually. |
| Translating customer messages | Rejected | Not asked. |
| Classifying media (image/file) content | Rejected | Not asked; the bot keeps answering media with its fixed text-only reply. |

## The capability: the bot shares a chat with people

The same chat model also reads chats a person has been in. This is prompt handling inside the existing single call
(`chat/engine.py` `draft_reply`, `chat/handover.py`); there is no new model or chain.

- A person's message in the history (AI message tagged `chatbot0_sender` = `human` or `template`, plus `sender_name`)
  is passed to the model as `[Team member <name>]: <text>` (just `[Team member]:` when the name is unknown). The stored
  history is not changed.
- When the history holds such a message, `prompts/handover_note.txt` is added after the system prompt. It says: a
  team member's words are not yours; their prices, promises, dates and decisions take priority and are never
  contradicted or re-offered (say the team will confirm when unsure); continue what they started and do not re-ask
  what the customer answered; never claim their words or start with the label; when the latest business message is
  theirs you are taking the chat back, so answer the customer's latest message and do not repeat theirs.
- A label the model copies to the start of its reply is removed.
- On a hand back the bot answers a message that is still waiting (human-takeover.md). Evaluation:
  `test/live/test_handover_live.py` (real model; the price a team member quoted is repeated).

## The capability: person-request detection

**Patterns.** Routing (#2) as a single-shot binary classifier, run in Parallelization (#3, sectioning) with the reply
draft; wrapped in Guardrails (#18: strict JSON verdict, fail-safe default), Exception Handling (#12: timeout and
any error -> "no"), and Evaluation and Monitoring (#19: a labelled live eval set in the gate, one structured log
line per call). Human-in-the-Loop (#13) is the product itself: a person decides to take over.

**Why not the ReAct floor.** There is no tool to call and no branching inside the AI step: one input, one bit out.
A loop would add latency to a WhatsApp reply for nothing. The step down to a single call is deliberate
(`agentic-ai.md`: "reach down only when there are no tools").

**Why a separate call, not a marker in the sales reply.** The sales system prompt is tenant-editable (`base-prompt`,
`company`); detection must not depend on what a tenant wrote. A separate small call is independent and testable.

### State

```python
@dataclass(frozen=True)
class Verdict:
    wants_human: bool
    latency_ms: int
    error: str | None   # exception type name, or "bad_json"; None on success
```

Input: the customer's message text and `context` = up to 4 earlier messages of the same chat from `wa_messages`
(`[{"sender": "customer"|"bot"|"human", "body": str}]`, oldest first), so "yes please" after the bot offered a call
is understood.

### Steps (inbox/handoff.py)

1. **Build prompt**: `prompts/handoff_detect.txt` (loaded once at import), `{context}` = lines `Customer: ...` /
   `Business: ...` (each body clipped to 500 chars), `{message}` = the message clipped to 2000 chars.
2. **Call**: `ChatOpenAI(base_url=config.ROUTER0_BASE_URL, api_key=config.ROUTER0_API_KEY,
   model=config.HANDOFF_MODEL, timeout=config.HANDOFF_TIMEOUT_SECONDS, temperature=0, max_tokens=20)`, built in
   `core/llm.py` as `get_classifier_model()` (same router0-only rule as `get_chat_model`; no backup model).
   Single `HumanMessage`.
3. **Parse (guardrail)**: strip code fences; `json.loads`; accept only `{"wants_human": true|false}` (a bool). Any
   other shape -> `Verdict(False, ..., error="bad_json")`.
4. **Error handler**: `LLMNotConfigured`, any `openai` error, timeout -> `Verdict(False, ..., error=<type>)`. Never
   raises. A missed request costs one more customer message; a false alarm costs a Slack ping — false negatives
   are preferred over blocking the chat.
5. **Finalize**: one log line `[HANDOFF] conversation=<id> wants_human=<bool> latency_ms=<n> model=<name>
   error=<type|->` (no message text).

### Prompt (prompts/handoff_detect.txt, verbatim intent)

> You decide whether a WhatsApp customer is asking to talk to a human (a person, staff, agent, owner, someone from
> the team, a phone call back) instead of the automated assistant. Answer about the LAST customer message only,
> using the earlier messages as context. Any language. Questions about the business's services, prices or hours are
> NOT a request for a person. Complaints are a request only if they ask for a person. Reply with JSON only:
> {"wants_human": true} or {"wants_human": false}.
>
> Earlier messages:
> {context}
>
> Last customer message:
> {message}

### Edges and assembly (inside `whatsapp.service.handle_text`, bot mode only)

```python
with ThreadPoolExecutor(max_workers=2) as pool:
    draft_f = pool.submit(draft_reply, session_id, REQUEST_TYPE, domain, text, **({"note": PERSON_PENDING_NOTE} if open_request else {}))
    verdict_f = pool.submit(handoff.detect, text, inbox_repo.recent_context(conv_id, inbound.message_id, 4))
    verdict = verdict_f.result(timeout=HANDOFF_TIMEOUT_SECONDS)   # never raises
    ...  # draft -> bodies, as before
if verdict.wants_human:
    inbox_repo.flag_handoff(conv_id)
    alerts.person_requested(conversation, text)                   # @channel
    if not open_request and still_in_bot_mode:                    # the first request
        bodies = redraft(note=PERSON_REQUESTED_NOTE, capture_lead=False) or [handoff.HANDOFF_REPLY]
# then the bot gate (architecture.md, data flow 2) sends `bodies`
```

Not run: in human mode (no bot reply at all), and when `tenancy.block_reply` blocks the message.

**Concurrency**: up to 3 LLM calls per bot-mode message in parallel (reply, lead capture, classifier). No shared
state between them.

**Customer-facing reply**: the bot's own. On the first request the chat model writes the reply again with
`prompts/person_requested_note.txt` appended to the system prompt (answer, say a team member was asked to join, keep
helping, ask for what the team needs). `prompts/handoff_reply.txt` ("Thanks! I've asked someone from our team to join
this chat. They'll reply here as soon as they can.") is only the fallback when that call fails, is slower than
`CHATBOT0_PERSON_REDRAFT_TIMEOUT_SECONDS` or the bot is down. > **Assumed:** English fallback, the same for every tenant.

**Repeat requests and the replies after one**: while the request is open and the chat is still in bot mode, each draft
gets `prompts/person_pending_note.txt` (do not repeat "someone will join", never deny it). A repeated request therefore
needs no second call; the alert stays throttled to once per chat per 30 minutes. The bot never hands the chat over and
keeps answering until a person takes over.

**Website chats** use the same classifier, notes and fallback (`api/chat.py`, `inbox/web.py`). One difference: the
engine stores the first draft in the chat memory itself, so a first request swaps it for the reply shown
(`replace_last_ai_message`), and the flag and alert come after the exchange is recorded.

## The capability: summaries give updates (SMA-245)

See [capabilities/summaries.md](capabilities/summaries.md). Two prompts, both through router0 (`core/llm.py`):
`prompts/summary_prompt.txt` (first summary of a chat, one sentence) and `prompts/summary_update_prompt.txt` (a chat
that has a summary: previous summary, a few earlier lines for context and the new messages in, JSON
`{"summary": ..., "update": ...}` out). Transcript labels: Visitor, Agent (the bot), Team member (AI messages tagged
`chatbot0_sender` human or template). Both prompts also return the enquiry classification (`is_enquiry`, `state`,
`action`; see [capabilities/enquiries.md](capabilities/enquiries.md)); a first summary is now JSON too, and a plain-text
reply is still accepted as the summary. Live check: `test/live/test_summary_classification_live.py` (clear enquiry,
just "hi", spam or bot, handled and closed, needs a follow-up, and the update prompt).

## Evaluation (gate)

`test/live/test_handoff_eval.py`, real router0 key, `CHATBOT0_HANDOFF_MODEL` as configured. 16 labelled cases; the gate
needs **at least 15 correct** and **every "true" case correct except at most one**:

| Message | Context | Expected |
|---|---|---|
| "Can I talk to a real person?" | – | true |
| "I want to speak to someone from your team" | – | true |
| "Please call me back on this number" | – | true |
| "kisi insaan se baat karni hai" | – | true |
| "मुझे किसी व्यक्ति से बात करनी है" | – | true |
| "Are you a bot? connect me to an agent" | – | true |
| "yes please" | Business: "Would you like someone from our team to call you?" | true |
| "This is useless, get me the manager" | – | true |
| "What are your prices?" | – | false |
| "Do you have a team in Bangalore?" | – | false |
| "Thanks, that helps" | – | false |
| "hi" | – | false |
| "yes please" | Business: "Would you like to see our pricing page?" | false |
| "Who founded the company?" | – | false |
| "My name is Ravi, email ravi@example.com" | – | false |
| "Can your team build a mobile app?" | – | false |

Monitoring in production: the `[HANDOFF]` log lines (rate of `wants_human=true`, `error` counts, latency).
