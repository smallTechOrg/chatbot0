"use client";
// The top of the chat list: tabs and search always; channel, WhatsApp number, site and date range sit behind a
// "Filters" button so the bar stays small on a phone.
import { useEffect, useRef, useState } from "react";
import type { InboxChannel, InboxConnectionOption, InboxView } from "@/lib/api";
import { input } from "@/components/app/classes";
import { DATE_PRESETS, type DatePreset } from "@/lib/inbox";

export const SEARCH_DEBOUNCE_MS = 300;

const TABS: { view: InboxView; label: string }[] = [
  { view: "all", label: "All" },
  { view: "needs_reply", label: "Needs attention" },
  { view: "mine", label: "Mine" },
  { view: "archived", label: "Archived" },
];

const CHANNELS: { channel: InboxChannel | ""; label: string }[] = [
  { channel: "", label: "All channels" },
  { channel: "whatsapp", label: "WhatsApp" },
  { channel: "web", label: "Web" },
];

export interface DateChoice {
  preset: DatePreset;
  /** yyyy-mm-dd, for the custom range. */
  from: string;
  to: string;
}

export default function FiltersBar({
  view,
  onView,
  needsReplyCount,
  onSearch,
  connections,
  domainKeys,
  connectionId,
  domain,
  channel,
  date,
  selecting,
  onConnection,
  onDomain,
  onChannel,
  onDate,
  onSelecting,
  onNewChat,
}: {
  view: InboxView;
  onView: (view: InboxView) => void;
  needsReplyCount: number;
  onSearch: (q: string) => void;
  connections: InboxConnectionOption[];
  domainKeys: string[];
  connectionId: string;
  domain: string;
  channel: InboxChannel | "";
  date: DateChoice;
  selecting: boolean;
  onConnection: (id: string) => void;
  onDomain: (key: string) => void;
  onChannel: (channel: InboxChannel | "") => void;
  onDate: (date: DateChoice) => void;
  onSelecting: (on: boolean) => void;
  onNewChat: () => void;
}) {
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const onSearchRef = useRef(onSearch);
  useEffect(() => {
    onSearchRef.current = onSearch;
  });
  useEffect(() => {
    const timer = setTimeout(() => onSearchRef.current(text), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [text]);

  const active = [channel !== "", connectionId !== "", domain !== "", date.preset !== "any"].filter(Boolean).length;
  const smallButton =
    "inline-flex min-h-9 items-center rounded-md border border-ink px-3 text-sm font-semibold hover:bg-surface focus-visible:outline-2 focus-visible:outline-ink";

  return (
    <div className="space-y-2 border-b border-line p-3">
      <div className="flex items-center gap-2">
        <h1 className="flex-1 text-lg font-bold">Inbox</h1>
        <button type="button" onClick={() => onSelecting(!selecting)} aria-pressed={selecting} className={smallButton}>
          Select
        </button>
        <button type="button" onClick={onNewChat} className={smallButton}>
          New chat
        </button>
      </div>
      <div role="tablist" aria-label="Chats" className="flex flex-wrap gap-1 text-sm font-semibold">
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
      <div className="flex gap-2">
        <input
          type="search"
          className={input}
          placeholder="Search name or number"
          aria-label="Search name or number"
          value={text}
          onChange={(event) => setText(event.target.value)}
        />
        <button
          type="button"
          className={`${smallButton} shrink-0`}
          aria-expanded={open}
          aria-controls="inbox-filters"
          onClick={() => setOpen(!open)}
        >
          Filters{active > 0 ? ` (${active})` : ""}
        </button>
      </div>
      {open && (
        <div id="inbox-filters" className="space-y-2">
          <div role="group" aria-label="Channel" className="flex flex-wrap gap-1 text-xs font-semibold">
            {CHANNELS.map((c) => (
              <button
                key={c.channel}
                type="button"
                aria-pressed={channel === c.channel}
                onClick={() => onChannel(c.channel)}
                className={`rounded-full border px-3 py-1 ${channel === c.channel ? "border-ink bg-ink text-readme" : "border-line text-muted hover:bg-surface"}`}
              >
                {c.label}
              </button>
            ))}
          </div>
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
          <select className={input} aria-label="Date" value={date.preset} onChange={(e) => onDate({ ...date, preset: e.target.value as DatePreset })}>
            {DATE_PRESETS.map((p) => (
              <option key={p.value} value={p.value}>
                {p.label}
              </option>
            ))}
          </select>
          {date.preset === "custom" && (
            <div className="grid grid-cols-2 gap-2">
              <label className="text-xs font-semibold">
                From
                <input type="date" className={input} value={date.from} onChange={(e) => onDate({ ...date, from: e.target.value })} />
              </label>
              <label className="text-xs font-semibold">
                To
                <input type="date" className={input} value={date.to} onChange={(e) => onDate({ ...date, to: e.target.value })} />
              </label>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
