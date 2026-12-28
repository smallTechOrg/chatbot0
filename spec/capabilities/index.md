# Capabilities (SMA-158: human in the loop on WhatsApp)

| Capability | File | Phase |
|---|---|---|
| Inbox: list, thread, search/filters, freshness, past chats; website chats read-only (SMA-174 phase 1a); archive, delete, bulk (phase 1b) | [whatsapp-inbox.md](whatsapp-inbox.md) | 1 |
| Take over, reply, hand back (bot gate, delivery status, 24-hour window) | [human-takeover.md](human-takeover.md) | 1 |
| Customer asks for a person: AI detection, the bot's own reply, Slack alert + 2-minute reminder (WhatsApp and website; SMA-276) | [person-request.md](person-request.md) | 1 |
| Bot-loop protection: a chat that looks like two bots is paused | [bot-loop.md](bot-loop.md) | SMA-246 |
| Periodic summaries: only real news triggers one, later ones give an update line | [summaries.md](summaries.md) | SMA-245 |
| Enquiries: the Overview page's list, states, AI classification in the summary call, quiet-archive rule | [enquiries.md](enquiries.md) | Overview PR B |
| Templates in the inbox and new chats | [template-chats.md](template-chats.md) | 2 |
| Images and files | [media.md](media.md) | 3 |

Design: [../architecture.md](../architecture.md), [../agent.md](../agent.md), [../data.md](../data.md),
[../api.md](../api.md), [../ui.md](../ui.md).
