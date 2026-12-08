"use client";
// The top of the chat list: tabs, search, the WhatsApp number and Site selects, and the New chat button (a stub).
import { useEffect, useRef, useState } from "react";
import type { InboxConnectionOption, InboxView } from "@/lib/api";
import { input } from "@/components/app/classes";

export const SEARCH_DEBOUNCE_MS = 300;

const TABS: { view: InboxView; label: string }[] = [
  { view: "all", label: "All" },
  { view: "needs_reply", label: "Needs reply" },
  { view: "mine", label: "Mine" },
];

export default function FiltersBar({
  view,
  onView,
  needsReplyCount,
  onSearch,
  connections,
  domainKeys,
  connectionId,
  domain,
  onConnection,
  onDomain,
}: {
  view: InboxView;
  onView: (view: InboxView) => void;
  needsReplyCount: number;
  onSearch: (q: string) => void;
  connections: InboxConnectionOption[];
  domainKeys: string[];
  connectionId: string;
  domain: string;
  onConnection: (id: string) => void;
  onDomain: (key: string) => void;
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
    <div className="space-y-2 border-b border-line p-3">
      <div className="flex items-center gap-2">
        <h1 className="flex-1 text-lg font-bold">Inbox</h1>
        <button
          type="button"
          disabled
          title="Start a chat with a template - coming next"
          aria-label="Start a chat with a template - coming next"
          className="inline-flex min-h-9 items-center rounded-md border border-line px-3 text-sm font-semibold text-muted disabled:cursor-not-allowed disabled:opacity-60"
        >
          New chat
        </button>
      </div>
      <div role="tablist" aria-label="Chats" className="flex gap-1 text-sm font-semibold">
        {TABS.map((tab) => (
          <button
            key={tab.view}
            type="button"
            role="tab"
            aria-selected={view === tab.view}
            onClick={() => onView(tab.view)}
            className={`rounded-md px-3 py-1.5 ${view === tab.view ? "bg-ink text-readme" : "text-muted hover:bg-surface"}`}
          >
            {tab.label}
            {tab.view === "needs_reply" && ` (${needsReplyCount})`}
          </button>
        ))}
      </div>
      <input
        type="search"
        className={input}
        placeholder="Search name or number"
        aria-label="Search name or number"
        value={text}
        onChange={(event) => setText(event.target.value)}
      />
      <div className="grid grid-cols-2 gap-2">
        <select className={input} aria-label="WhatsApp number" value={connectionId} onChange={(e) => onConnection(e.target.value)}>
          <option value="">All numbers</option>
          {connections.map((c) => (
            <option key={c.id} value={c.id}>
              {c.verified_name ? `${c.business_number} - ${c.verified_name}` : c.business_number}
            </option>
          ))}
        </select>
        <select className={input} aria-label="Site" value={domain} onChange={(e) => onDomain(e.target.value)}>
          <option value="">All sites</option>
          {domainKeys.map((key) => (
            <option key={key} value={key}>
              {key}
            </option>
          ))}
        </select>
      </div>
    </div>
  );
}
