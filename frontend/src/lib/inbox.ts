// Pure helpers for the inbox pages: the 24-hour reply window, delivery status text, merging polled
// changes into lists, and the chat list's labels and times. No React, no fetching (see lib/api.ts).
import type { InboxConversation, InboxConversationChange, InboxMessage, InboxView } from "./api";

const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** WhatsApp's customer-service window: the customer's last message plus 24 hours. */
export const WINDOW_MS = DAY;
/** The send is refused this long before the window closes (clock drift and Meta's own cut-off). */
export const SEND_MARGIN_MS = 60_000;
/** A "pending" message not confirmed after this long may not have been sent. */
export const PENDING_STALE_MS = 2 * MINUTE;

export type WindowKind = "open" | "closing" | "closed" | "none";

export interface WindowState {
  kind: WindowKind;
  label: string;
  /** Milliseconds until the window closes; negative once closed; null when there is no inbound message. */
  msLeft: number | null;
  /** False once the window is closed or within SEND_MARGIN_MS of closing. */
  canSend: boolean;
}

function toMs(value: string | Date | null | undefined): number | null {
  if (value === null || value === undefined) return null;
  const ms = value instanceof Date ? value.getTime() : Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

function leftText(msLeft: number): string {
  const total = Math.max(1, Math.ceil(msLeft / MINUTE));
  const hours = Math.floor(total / 60);
  const minutes = total % 60;
  return hours > 0 ? `${hours} h ${minutes} min` : `${minutes} min`;
}

function agoText(msAgo: number): string {
  const minutes = Math.floor(msAgo / MINUTE);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  return `${days} d ago`;
}

/** Where the reply window stands: open, closing (under 1 h left), closed, or none (customer never wrote). */
export function windowState(lastInboundAt: string | null | undefined, now: Date | number): WindowState {
  const last = toMs(lastInboundAt);
  if (last === null) {
    return { kind: "none", label: "No message from the customer yet", msLeft: null, canSend: false };
  }
  const nowMs = typeof now === "number" ? now : now.getTime();
  const msLeft = last + WINDOW_MS - nowMs;
  if (msLeft <= 0) {
    return { kind: "closed", label: `Reply window closed ${agoText(-msLeft)}`, msLeft, canSend: false };
  }
  const canSend = msLeft > SEND_MARGIN_MS;
  return {
    kind: msLeft < HOUR ? "closing" : "open",
    label: `Reply window: ${leftText(msLeft)} left`,
    msLeft,
    canSend,
  };
}

export type StatusTone = "muted" | "warn" | "ok" | "read" | "error";

export interface StatusLabel {
  text: string;
  tone: StatusTone;
  /** Extra advice for a failed message (the API's `hint`). */
  hint?: string;
}

/** The delivery line under a bot or human bubble; null when there is nothing to show. */
export function statusLabel(message: InboxMessage, now: Date | number): StatusLabel | null {
  if (message.direction !== "out" || !message.status) return null;
  switch (message.status) {
    case "pending": {
      const created = toMs(message.created_at);
      const nowMs = typeof now === "number" ? now : now.getTime();
      if (created !== null && nowMs - created >= PENDING_STALE_MS) {
        return { text: "Not confirmed - may not have been sent", tone: "warn" };
      }
      return { text: "Sending...", tone: "muted" };
    }
    case "accepted":
      return { text: "Accepted by WhatsApp, not delivered yet", tone: "muted" };
    case "sent":
      return { text: "Sent", tone: "muted" };
    case "delivered":
      return { text: "Delivered", tone: "ok" };
    case "read":
      return { text: "Read", tone: "read" };
    case "failed": {
      const reason = message.error?.trim() || "unknown error";
      const code = message.error_code === null || message.error_code === undefined ? "" : ` (code ${message.error_code})`;
      const label: StatusLabel = { text: `Not delivered: ${reason}${code}`, tone: "error" };
      if (message.hint) label.hint = message.hint;
      return label;
    }
    default:
      return null;
  }
}

/** Add or replace messages by id (an updated row replaces the old one); the result is sorted by id. */
export function mergeById(existing: InboxMessage[], incoming: InboxMessage[]): InboxMessage[] {
  const byId = new Map<number, InboxMessage>();
  for (const message of existing) byId.set(message.id, message);
  for (const message of incoming) byId.set(message.id, message);
  return [...byId.values()].sort((a, b) => a.id - b.id);
}

function compareConversations(a: InboxConversation, b: InboxConversation): number {
  const at = toMs(a.last_message_at) ?? Number.NEGATIVE_INFINITY;
  const bt = toMs(b.last_message_at) ?? Number.NEGATIVE_INFINITY;
  if (at !== bt) return at > bt ? -1 : 1;
  return b.id - a.id;
}

/** Fold a list `changes` response into the loaded list: drop rows that no longer match, update or insert the rest. */
export function applyListChanges(list: InboxConversation[], changes: InboxConversationChange[]): InboxConversation[] {
  const byId = new Map<number, InboxConversation>();
  for (const row of list) byId.set(row.id, row);
  for (const change of changes) {
    const { matches, ...row } = change;
    if (matches === false) byId.delete(row.id);
    else byId.set(row.id, row);
  }
  return [...byId.values()].sort(compareConversations);
}

/** The chat's name: the contact name, else "+" and the number. */
export function displayName(conversation: Pick<InboxConversation, "display_name" | "contact_name" | "wa_id">): string {
  return (
    conversation.display_name?.trim() ||
    conversation.contact_name?.trim() ||
    (conversation.wa_id ? `+${conversation.wa_id}` : "Unknown")
  );
}

/** The list row's second line: the last message, prefixed with who sent it (nothing for the customer). */
export function previewText(
  conversation: Pick<InboxConversation, "last_message_preview" | "last_message_sender" | "last_message_sender_name">,
): string {
  const text = (conversation.last_message_preview ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "";
  switch (conversation.last_message_sender) {
    case "bot":
      return `Bot: ${text}`;
    case "human":
      return `${conversation.last_message_sender_name?.trim() || "Staff"}: ${text}`;
    default:
      return text;
  }
}

const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function dayNumber(date: Date): number {
  return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / DAY);
}

/** The time on a chat row: today "10:42", within the last week "Mon", older "9 Dec" (with the year if not this year). */
export function formatListTime(iso: string | null | undefined, now: Date | number): string {
  const ms = toMs(iso);
  if (ms === null) return "";
  const date = new Date(ms);
  const today = new Date(now);
  const daysAgo = dayNumber(today) - dayNumber(date);
  if (daysAgo === 0) {
    return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
  }
  if (daysAgo > 0 && daysAgo < 7) return WEEKDAYS[date.getDay()];
  const text = `${date.getDate()} ${MONTHS[date.getMonth()]}`;
  return date.getFullYear() === today.getFullYear() ? text : `${text} ${date.getFullYear()}`;
}

const PLACEHOLDER = /\{\{\s*([^{}\s]+)\s*\}\}/g;

/** How many values a piece of template text needs: the highest `{{n}}` in it (0 when none). */
export function paramCount(text: string | null | undefined): number {
  let highest = 0;
  for (const match of (text ?? "").matchAll(PLACEHOLDER)) {
    if (/^\d+$/.test(match[1])) highest = Math.max(highest, Number(match[1]));
  }
  return highest;
}

function fill(text: string, params: string[], names: string[] = []): string {
  return text.replace(PLACEHOLDER, (whole, key: string) => {
    const index = /^\d+$/.test(key) ? Number(key) - 1 : names.indexOf(key);
    const value = index >= 0 ? params[index] : undefined;
    return value === undefined ? whole : value;
  });
}

/** The text the person sees (mirrors whatsapp/outreach.py render): header, body and footer, joined by a blank line. */
export function renderTemplate(
  template: { header: string; body: string; footer: string; header_names?: string[]; body_names?: string[] },
  headerParams: string[],
  bodyParams: string[],
): string {
  return [
    fill(template.header, headerParams, template.header_names),
    fill(template.body, bodyParams, template.body_names),
    template.footer,
  ]
    .filter((part) => part)
    .join("\n\n");
}

/** The number as digits when it looks like a phone number with country code (7-15 digits after removing + space -). */
export function normalizeRecipient(raw: string): string | null {
  const digits = raw.replace(/[+\s-]/g, "");
  return /^\d{7,15}$/.test(digits) ? digits : null;
}

export const RECIPIENT_PLACEHOLDER = "Number with country code, e.g. 919876543210";
export const RECIPIENT_ERROR = "Enter the number with its country code: 7 to 15 digits.";

export const MARKETING_NOTE =
  "Marketing template: Meta may refuse it if the person got many marketing messages lately. " +
  "It usually works once the customer has written to you in the last 24 hours, or use a Utility template.";

/** Whether a chat belongs in a view: archived chats only in "archived", the others never there. */
export function matchesView(view: InboxView, conversation: Pick<InboxConversation, "archived_at" | "needs_reply">): boolean {
  const archived = Boolean(conversation.archived_at);
  if (view === "archived") return archived;
  if (archived) return false;
  return view === "needs_reply" ? conversation.needs_reply : true;
}

export type DatePreset = "any" | "today" | "7d" | "30d" | "custom";

export const DATE_PRESETS: { value: DatePreset; label: string }[] = [
  { value: "any", label: "Any time" },
  { value: "today", label: "Today" },
  { value: "7d", label: "7 days" },
  { value: "30d", label: "30 days" },
  { value: "custom", label: "Custom" },
];

export interface DateRange {
  /** Start moment (ISO), inclusive. */
  from?: string;
  /** End moment (ISO), exclusive. */
  to?: string;
}

function startOfDay(ms: number): Date {
  const d = new Date(ms);
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

/** A yyyy-mm-dd value of a date input as local midnight, or null when it is not a date. */
function localDay(value: string): Date | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3])) : null;
}

/** The moments a date choice stands for. Days are local: "today" starts at local midnight, "7 days" is today and the six before. */
export function dateRange(preset: DatePreset, customFrom: string, customTo: string, now: Date | number): DateRange {
  const nowMs = typeof now === "number" ? now : now.getTime();
  const today = startOfDay(nowMs);
  switch (preset) {
    case "today":
      return { from: today.toISOString() };
    case "7d":
      return { from: new Date(today.getFullYear(), today.getMonth(), today.getDate() - 6).toISOString() };
    case "30d":
      return { from: new Date(today.getFullYear(), today.getMonth(), today.getDate() - 29).toISOString() };
    case "custom": {
      const from = localDay(customFrom);
      const to = localDay(customTo);
      return {
        from: from?.toISOString(),
        // The chosen last day counts whole.
        to: to ? new Date(to.getFullYear(), to.getMonth(), to.getDate() + 1).toISOString() : undefined,
      };
    }
    default:
      return {};
  }
}

/** Whether a moment (ISO) falls inside a range (no bound: always). */
export function inRange(iso: string | null | undefined, range: DateRange): boolean {
  if (!range.from && !range.to) return true;
  const ms = toMs(iso);
  if (ms === null) return false;
  if (range.from && ms < Date.parse(range.from)) return false;
  if (range.to && ms >= Date.parse(range.to)) return false;
  return true;
}
