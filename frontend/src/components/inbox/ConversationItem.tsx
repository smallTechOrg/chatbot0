"use client";
// One row of the chat list: avatar, name, time, preview and chips.
import type { InboxConversation } from "@/lib/api";
import { displayName, formatListTime, previewText } from "@/lib/inbox";
import { initials } from "./format";

const chip = "rounded-full px-2 py-0.5 text-[11px] font-semibold";

export default function ConversationItem({
  conversation,
  selected,
  showTenant,
  now,
  onSelect,
}: {
  conversation: InboxConversation;
  selected: boolean;
  showTenant: boolean;
  now: number;
  onSelect: (id: number) => void;
}) {
  const name = displayName(conversation);
  const preview = previewText(conversation);
  return (
    <li className="border-b border-line">
      <button
        type="button"
        onClick={() => onSelect(conversation.id)}
        aria-current={selected ? "true" : undefined}
        className={`relative flex w-full min-w-0 items-start gap-3 px-4 py-3 text-left hover:bg-surface focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-gold ${selected ? "bg-surface" : ""}`}
      >
        {selected && <span aria-hidden="true" className="absolute inset-y-0 left-0 w-1 bg-gold" />}
        <span aria-hidden="true" className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-raised text-sm font-bold text-ink ring-1 ring-line">
          {initials(name)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span className="truncate text-sm font-semibold">{name}</span>
            <span className="shrink-0 text-xs text-muted">{formatListTime(conversation.last_message_at, now)}</span>
          </span>
          {showTenant && <span className="block truncate text-xs text-muted">{conversation.tenant_name}</span>}
          <span className="block truncate text-sm text-muted">{preview}</span>
          <span className="mt-1.5 flex flex-wrap items-center gap-1">
            {conversation.channel === "web" && (
              <>
                <span className={`${chip} bg-ink text-readme`}>Web</span>
                <span className="max-w-[10rem] truncate text-xs text-muted">{conversation.domain_key}</span>
              </>
            )}
            {conversation.needs_reply && <span className={`${chip} bg-gold text-on-gold`}>Needs you</span>}
            {conversation.mode === "human" && <span className={`${chip} bg-raised text-ink ring-1 ring-line`}>Person replying</span>}
            {conversation.handoff_requested_at && <span className={`${chip} bg-bad text-on-bad`}>Asked for a person</span>}
            {conversation.suspected_bot_at && <span className={`${chip} bg-bad text-on-bad`}>Possible bot</span>}
            {conversation.connection_removed && <span className={`${chip} bg-raised text-muted ring-1 ring-line`}>Number removed</span>}
            {conversation.last_outbound_failed && (
              <span className="inline-flex items-center gap-1 text-xs font-semibold text-bad">
                <span aria-hidden="true" className="grid h-4 w-4 place-items-center rounded-full bg-bad text-[10px] text-on-bad">
                  !
                </span>
                Not delivered
              </span>
            )}
          </span>
        </span>
      </button>
    </li>
  );
}
