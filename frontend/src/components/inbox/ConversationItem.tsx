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
  selecting = false,
  checked = false,
  onToggle,
}: {
  conversation: InboxConversation;
  selected: boolean;
  showTenant: boolean;
  now: number;
  onSelect: (id: number) => void;
  /** Choosing chats for a bulk action: a checkbox shows and a click on the row chooses it instead of opening it. */
  selecting?: boolean;
  checked?: boolean;
  onToggle?: (id: number) => void;
}) {
  const name = displayName(conversation);
  const preview = previewText(conversation);
  return (
    <li className="flex items-stretch border-b border-line hover:bg-surface">
      {selecting && (
        <label className="flex shrink-0 items-center pl-4">
          <input
            type="checkbox"
            className="h-5 w-5 accent-ink"
            checked={checked}
            onChange={() => onToggle?.(conversation.id)}
            aria-label={`Select ${name}`}
          />
        </label>
      )}
      <button
        type="button"
        onClick={() => (selecting ? onToggle?.(conversation.id) : onSelect(conversation.id))}
        aria-current={selected && !selecting ? "true" : undefined}
        className={`flex min-w-0 flex-1 items-start gap-3 px-4 py-3 text-left ${selected ? "bg-surface" : ""}`}
      >
        <span aria-hidden="true" className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-line text-sm font-bold">
          {initials(name)}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2">
            <span className="truncate text-sm font-semibold">{name}</span>
            <span className="shrink-0 text-xs text-muted">{formatListTime(conversation.last_message_at, now)}</span>
          </span>
          {showTenant && <span className="block truncate text-xs text-muted">{conversation.tenant_name}</span>}
          <span className="block truncate text-sm text-muted">{preview}</span>
          <span className="mt-1 flex flex-wrap items-center gap-1">
            {conversation.channel === "web" && (
              <>
                <span className={`${chip} bg-ink text-readme`}>Web</span>
                <span className="max-w-[10rem] truncate text-xs text-muted">{conversation.domain_key}</span>
              </>
            )}
            {conversation.needs_reply && <span className={`${chip} bg-gold text-ink`}>Needs attention</span>}
            {conversation.mode === "human" && <span className={`${chip} bg-line text-ink`}>Person replying</span>}
            {conversation.handoff_requested_at && <span className={`${chip} bg-bad text-white`}>Asked for a person</span>}
            {conversation.suspected_bot_at && <span className={`${chip} bg-bad text-white`}>Possible bot</span>}
            {conversation.last_outbound_failed && (
              <span className="inline-flex items-center gap-1 text-xs font-semibold text-bad">
                <span aria-hidden="true" className="grid h-4 w-4 place-items-center rounded-full bg-bad text-[10px] text-white">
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
