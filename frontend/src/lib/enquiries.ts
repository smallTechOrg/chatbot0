// Pure helpers for the Overview page: the filters and the query they make, times in words, the action line,
// merging a polled first page into the list, and labels. No React, no fetching (see lib/api.ts).
import type { ActionKind, BulkAction, Enquiry, EnquiryAction, EnquiryQuery, EnquiryState, EnquiryTab } from "./api";
import { DATE_PRESETS, dateRange, type DatePreset } from "./inbox";

export const TABS: { value: EnquiryTab; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "closed", label: "Closed" },
  { value: "archived", label: "Archived" },
  { value: "not", label: "Not enquiries" },
];

export interface OverviewFilters {
  tab: EnquiryTab;
  /** Only open enquiries that need a person. */
  attention: boolean;
  channel: "" | "whatsapp" | "web";
  /** A website key; "" is every website. */
  site: string;
  preset: DatePreset;
  customFrom: string;
  customTo: string;
  q: string;
}

export const DEFAULT_FILTERS: OverviewFilters = {
  tab: "open",
  attention: false,
  channel: "",
  site: "",
  preset: "any",
  customFrom: "",
  customTo: "",
  q: "",
};

export const PAGE_LIMIT = 30;

/** The API query for a filter set (the page after `cursor` when given). */
export function toQuery(filters: OverviewFilters, now: number, cursor?: string | null): EnquiryQuery {
  const range = dateRange(filters.preset, filters.customFrom, filters.customTo, now);
  return {
    state: filters.attention ? "open" : filters.tab,
    attention: filters.attention || undefined,
    channel: filters.channel,
    site: filters.site,
    from: range.from,
    to: range.to,
    q: filters.q.trim(),
    limit: PAGE_LIMIT,
    cursor,
  };
}

export interface FilterChip {
  key: "attention" | "channel" | "site" | "date" | "q";
  label: string;
}

const CHANNEL_LABEL = { whatsapp: "WhatsApp", web: "Web" } as const;

/** The removable chips for the filters that are on (the state tab is not a chip). */
export function filterChips(filters: OverviewFilters): FilterChip[] {
  const chips: FilterChip[] = [];
  if (filters.attention) chips.push({ key: "attention", label: "Needs action" });
  if (filters.channel) chips.push({ key: "channel", label: CHANNEL_LABEL[filters.channel] });
  if (filters.site) chips.push({ key: "site", label: filters.site });
  if (filters.preset === "custom") {
    if (filters.customFrom || filters.customTo) chips.push({ key: "date", label: `${filters.customFrom || "…"} to ${filters.customTo || "…"}` });
  } else if (filters.preset !== "any") {
    chips.push({ key: "date", label: DATE_PRESETS.find((p) => p.value === filters.preset)?.label ?? "" });
  }
  if (filters.q.trim()) chips.push({ key: "q", label: `"${filters.q.trim()}"` });
  return chips;
}

/** How many filters inside the Filters popover are on (channel, site, date). */
export function popoverFilterCount(filters: OverviewFilters): number {
  return filterChips(filters).filter((c) => c.key === "channel" || c.key === "site" || c.key === "date").length;
}

export function clearChip(filters: OverviewFilters, key: FilterChip["key"]): OverviewFilters {
  switch (key) {
    case "attention":
      return { ...filters, attention: false };
    case "channel":
      return { ...filters, channel: "" };
    case "site":
      return { ...filters, site: "" };
    case "date":
      return { ...filters, preset: "any", customFrom: "", customTo: "" };
    case "q":
      return { ...filters, q: "" };
  }
}

// ------------------------------------------------------------------ times

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function ms(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const value = Date.parse(iso);
  return Number.isNaN(value) ? null : value;
}

function clock(date: Date): string {
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

/** "3 Dec 10:42" in the browser's time zone. */
export function stamp(iso: string | null | undefined): string {
  const value = ms(iso);
  if (value === null) return "";
  const date = new Date(value);
  return `${date.getDate()} ${MONTHS[date.getMonth()]} ${clock(date)}`;
}

/** "just now", "5 min ago", "2 h ago", "3 d ago", then the date ("3 Dec") after a month. */
export function relativeTime(iso: string | null | undefined, now: number): string {
  const value = ms(iso);
  if (value === null) return "";
  const ago = Math.max(0, now - value);
  if (ago < MINUTE) return "just now";
  if (ago < HOUR) return `${Math.floor(ago / MINUTE)} min ago`;
  if (ago < DAY) return `${Math.floor(ago / HOUR)} h ago`;
  if (ago < 30 * DAY) return `${Math.floor(ago / DAY)} d ago`;
  const date = new Date(value);
  return `${date.getDate()} ${MONTHS[date.getMonth()]}${new Date(now).getFullYear() === date.getFullYear() ? "" : ` ${date.getFullYear()}`}`;
}

function sameDay(a: number, b: number): boolean {
  const x = new Date(a);
  const y = new Date(b);
  return x.getFullYear() === y.getFullYear() && x.getMonth() === y.getMonth() && x.getDate() === y.getDate();
}

/** The words on the card's action line: "Reply waiting since 10:42" (today) or "Reply waiting for 2 days" (older). */
export function actionText(action: EnquiryAction, now: number): string {
  if (action.kind !== "reply_waiting") return action.text;
  const since = ms(action.since);
  if (since === null) return "Reply waiting";
  if (sameDay(since, now)) return `Reply waiting since ${clock(new Date(since))}`;
  const days = Math.max(1, Math.floor((now - since) / DAY));
  return `Reply waiting for ${days} ${days === 1 ? "day" : "days"}`;
}

/** The small time on the right of the action line: how long ago it began (not for a waiting reply: its text has it). */
export function actionAge(action: EnquiryAction, now: number): string {
  return action.kind === "none" || action.kind === "reply_waiting" || !action.since ? "" : relativeTime(action.since, now);
}

// ------------------------------------------------------------------ labels

export const STATE_LABEL: Record<EnquiryState, string> = { open: "Open", closed: "Closed", archived: "Archived" };

export const ACTION_URGENT: ActionKind[] = ["possible_bot", "person_requested", "reply_waiting"];

export function stateLabel(enquiry: Pick<Enquiry, "state" | "is_enquiry">): string {
  return enquiry.is_enquiry === false ? "Not an enquiry" : STATE_LABEL[enquiry.state];
}

export const BADGE_LABEL = { contact_left: "Contact left", with_team: "With a person", unclassified: "Unclassified" } as const;

/** The bulk action that moves cards into `state`. */
export const STATE_BULK: Record<EnquiryState, BulkAction> = { open: "open", closed: "close", archived: "archive" };

/** The summary text of a card: "Summary coming soon" until the AI has written one. */
export function hasSummary(enquiry: Pick<Enquiry, "summary">): boolean {
  return enquiry.summary.trim().length > 0;
}

/** The name on a card, with the phone or email when the chat has no name. */
export function cardName(enquiry: Pick<Enquiry, "name" | "contact">): string {
  return enquiry.name.trim() || enquiry.contact.phone || enquiry.contact.email || "Unknown visitor";
}

// ------------------------------------------------------------------ the list

/**
 * Merge a freshly polled first page into the list the person is looking at, without flicker: cards keep their place
 * unless their activity moved them, new cards go in by time, and cards that left the first page's range are dropped.
 * Cards loaded further down (older than the first page) stay. Pass `hasMore` = the first page had a next cursor.
 */
export function mergeFirstPage(current: readonly Enquiry[], fresh: readonly Enquiry[], hasMore: boolean): Enquiry[] {
  const freshIds = new Set(fresh.map((e) => e.session_id));
  const oldest = hasMore && fresh.length > 0 ? ms(fresh[fresh.length - 1].last_message_at) : null;
  const rest = current.filter((e) => {
    if (freshIds.has(e.session_id)) return false;
    // A card inside the first page's time range that is not in it any more was moved or removed elsewhere.
    if (!hasMore) return false;
    const at = ms(e.last_message_at);
    return oldest !== null && at !== null && at < oldest;
  });
  return [...fresh, ...rest];
}

/** Remove cards by id. */
export function without(list: readonly Enquiry[], ids: ReadonlySet<string>): Enquiry[] {
  return list.filter((e) => !ids.has(e.session_id));
}

/** Counts after cards moved from the tab `from` into the tab `to` (null: left every tab, as for a delete). */
export function shiftCounts(counts: Record<EnquiryTab, number>, from: EnquiryTab, to: EnquiryTab | null, n: number): Record<EnquiryTab, number> {
  const next = { ...counts };
  next[from] = Math.max(0, next[from] - n);
  if (to) next[to] += n;
  return next;
}
