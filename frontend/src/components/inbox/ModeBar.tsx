"use client";
// Who is replying: the bot (Take over) or a person (Hand back to bot).
import type { InboxConversation } from "@/lib/api";
import { btnSecondary } from "@/components/app/classes";
import { clockTime } from "./format";

export default function ModeBar({
  conversation,
  busy,
  handingBack = false,
  onTakeover,
  onHandback,
}: {
  conversation: InboxConversation;
  busy: boolean;
  /** A hand back is in flight: the bot may be writing the reply to a waiting message. */
  handingBack?: boolean;
  onTakeover: () => void;
  onHandback: () => void;
}) {
  const human = conversation.mode === "human";
  const by = conversation.mode_changed_by_name?.trim() || "a person";
  const time = clockTime(conversation.mode_changed_at);
  return (
    <div className={`flex flex-wrap items-center justify-between gap-2 px-4 py-2 text-sm ${human ? "bg-gold/20" : "bg-surface"}`}>
      <span className="font-medium">
        {human ? `A person is replying - taken over by ${by}${time ? `, ${time}` : ""}` : "The bot is replying"}
      </span>
      <button type="button" className={btnSecondary} disabled={busy} onClick={human ? onHandback : onTakeover}>
        {human ? (handingBack ? "Handing back…" : "Hand back to bot") : "Take over"}
      </button>
    </div>
  );
}
