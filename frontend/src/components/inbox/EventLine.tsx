// A centred grey line in the thread: a takeover, a hand back, or the customer asking for a person.
import type { InboxMessage } from "@/lib/api";
import { clockTime } from "./format";

export function eventText(message: InboxMessage): string {
  const who = message.sender_name?.trim() || "A person";
  switch (message.event) {
    case "takeover":
      return `${who} took over`;
    case "handback":
      return `${who} handed the chat back to the bot`;
    case "person_requested":
      return "Customer asked for a person";
    case "bot_loop":
      return message.body?.trim() || "Bot paused: this looks like an automated chat";
    default:
      return message.body?.trim() || "Chat updated";
  }
}

export default function EventLine({ message }: { message: InboxMessage }) {
  const time = clockTime(message.created_at);
  return (
    <p className="my-2 text-center text-xs text-muted">
      {eventText(message)}
      {time && ` · ${time}`}
    </p>
  );
}
