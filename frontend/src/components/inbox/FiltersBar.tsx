"use client";
// The top of the chat list. The Inbox is for chatting, so it stays small: tabs (All, Needs you, Mine), a channel
// choice and search. Organising chats (archive, delete, filters by state or date) happens on the Overview page.
import { useEffect, useRef, useState } from "react";
import type { InboxChannel, InboxView } from "@/lib/api";
import { input } from "@/components/app/classes";

export const SEARCH_DEBOUNCE_MS = 300;

const TABS: { view: InboxView; label: string }[] = [
  { view: "all", label: "All" },
  { view: "needs_reply", label: "Needs you" },
  { view: "mine", label: "Mine" },
];

const CHANNELS: { channel: InboxChannel | ""; label: string }[] = [
  { channel: "", label: "All" },
  { channel: "whatsapp", label: "WhatsApp" },
  { channel: "web", label: "Web" },
];

export default function FiltersBar({
  view,
  onView,
  needsReplyCount,
  onSearch,
  channel,
  onChannel,
  onNewChat,
}: {
  view: InboxView;
  onView: (view: InboxView) => void;
  needsReplyCount: number;
  onSearch: (q: string) => void;
  channel: InboxChannel | "";
  onChannel: (channel: InboxChannel | "") => void;
  onNewChat: () => void;
}) {
  const [text, setText] = useState("");
  const onSearchRef = useRef(onSearch);
  useEffect(() => {
    onSearchRef.current = onSearch;
  });
  useEffect(() => {
    const timer = setTimeout(() => onSearchRef.current(text), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  return (
    <div className="space-y-3 border-b border-line p-3">
      <div className="flex items-center gap-2">
        <h1 className="flex-1 text-lg font-bold">Inbox</h1>
        <button
          type="button"
          onClick={onNewChat}
          className="inline-flex min-h-9 items-center rounded-md border border-outline px-3 text-sm font-semibold hover:bg-raised focus-visible:outline-2 focus-visible:outline-gold"
        >
          New chat
        </button>
      </div>
      <div role="tablist" aria-label="Chats" className="flex gap-1 rounded-lg bg-surface p-1 text-sm font-semibold">
        {TABS.map((tab) => {
          const selected = view === tab.view;
          return (
            <button
              key={tab.view}
              type="button"
              role="tab"
              aria-selected={selected}
              onClick={() => onView(tab.view)}
              className={`flex-1 whitespace-nowrap rounded-md px-2 py-1.5 focus-visible:outline-2 focus-visible:outline-gold ${
                selected ? "bg-raised text-ink shadow-sm ring-1 ring-line" : "text-muted hover:text-ink"
              }`}
            >
              {tab.label}
              {tab.view === "needs_reply" && needsReplyCount > 0 && (
                <span className="ml-1.5 rounded-full bg-gold px-1.5 text-[11px] leading-5 font-bold text-on-gold">{needsReplyCount}</span>
              )}
            </button>
          );
        })}
      </div>
      <input
        type="search"
        className={input}
        placeholder="Search name or number"
        aria-label="Search name or number"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      <div role="group" aria-label="Channel" className="flex flex-wrap gap-1.5 text-xs font-semibold">
        {CHANNELS.map((c) => (
          <button
            key={c.channel}
            type="button"
            aria-pressed={channel === c.channel}
            onClick={() => onChannel(c.channel)}
            className={`min-h-8 rounded-full border px-3 focus-visible:outline-2 focus-visible:outline-gold ${
              channel === c.channel ? "border-ink bg-ink text-readme" : "border-line-strong text-muted hover:bg-surface hover:text-ink"
            }`}
          >
            {c.label}
          </button>
        ))}
      </div>
    </div>
  );
}
