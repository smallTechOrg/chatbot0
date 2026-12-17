import { describe, expect, it } from "vitest";
import type { InboxConversation, InboxConversationChange, InboxMessage } from "./api";
import {
  applyListChanges,
  dateRange,
  displayName,
  formatListTime,
  inRange,
  matchesView,
  mergeById,
  normalizeRecipient,
  paramCount,
  previewText,
  renderTemplate,
  statusLabel,
  windowState,
} from "./inbox";

const MIN = 60_000;
const HOUR = 60 * MIN;
const NOW = new Date(2026, 11, 9, 12, 0, 0); // Wed 9 Dec 2026, local time

function msg(over: Partial<InboxMessage> = {}): InboxMessage {
  return {
    id: 1,
    conversation_id: 1,
    direction: "out",
    sender: "human",
    sender_user_id: 7,
    sender_name: "Asha",
    kind: "text",
    body: "hi",
    event: null,
    template_name: null,
    status: "sent",
    error: null,
    error_code: null,
    hint: null,
    media: null,
    created_at: NOW.toISOString(),
    updated_at: NOW.toISOString(),
    ...over,
  };
}

function conv(over: Partial<InboxConversation> = {}): InboxConversation {
  return {
    id: 1,
    channel: "whatsapp",
    session_id: "s",
    connection_id: "c",
    business_number: "+91 1",
    domain_key: "D",
    tenant_id: 1,
    tenant_name: "T",
    wa_id: "919876543210",
    contact_name: "Asha",
    display_name: "Asha",
    mode: "bot",
    mode_changed_at: null,
    mode_changed_by_name: null,
    handoff_requested_at: null,
    suspected_bot_at: null,
    needs_reply: false,
    connection_removed: false,
    archived_at: null,
    last_inbound_at: null,
    window_closes_at: null,
    last_message_at: "2026-12-09T10:00:00+00:00",
    last_message_preview: "Thanks!",
    last_message_sender: "customer",
    last_message_sender_name: null,
    last_outbound_failed: false,
    updated_at: "2026-12-09T10:00:00+00:00",
    ...over,
  };
}

const ago = (ms: number) => new Date(NOW.getTime() - ms).toISOString();

describe("windowState", () => {
  it("is none without a customer message", () => {
    for (const v of [null, undefined, "", "not a date"]) {
      const s = windowState(v, NOW);
      expect(s).toMatchObject({ kind: "none", label: "No message from the customer yet", canSend: false, msLeft: null });
    }
  });

  it("is open with hours and minutes left", () => {
    const s = windowState(ago(24 * HOUR - (3 * HOUR + 12 * MIN)), NOW);
    expect(s.kind).toBe("open");
    expect(s.label).toBe("Reply window: 3 h 12 min left");
    expect(s.canSend).toBe(true);
  });

  it("rounds a part minute up and shows 0 min on a whole hour", () => {
    expect(windowState(ago(24 * HOUR - (3 * HOUR + 11 * MIN + 1000)), NOW).label).toBe("Reply window: 3 h 12 min left");
    expect(windowState(ago(24 * HOUR - 2 * HOUR), NOW).label).toBe("Reply window: 2 h 0 min left");
  });

  it("is open for a message that just arrived and for one slightly in the future (clock skew)", () => {
    expect(windowState(ago(0), NOW).label).toBe("Reply window: 24 h 0 min left");
    expect(windowState(ago(-5 * MIN), NOW).kind).toBe("open");
  });

  it("is closing under one hour, in minutes", () => {
    const s = windowState(ago(24 * HOUR - 42 * MIN), NOW);
    expect(s.kind).toBe("closing");
    expect(s.label).toBe("Reply window: 42 min left");
    expect(s.canSend).toBe(true);
  });

  it("is open (not closing) with exactly one hour left", () => {
    const s = windowState(ago(23 * HOUR), NOW);
    expect(s.kind).toBe("open");
    expect(s.label).toBe("Reply window: 1 h 0 min left");
  });

  it("refuses to send in the last 60 seconds, still showing the timer", () => {
    const s = windowState(ago(24 * HOUR - 60_000), NOW);
    expect(s.kind).toBe("closing");
    expect(s.canSend).toBe(false);
    expect(windowState(ago(24 * HOUR - 61_000), NOW).canSend).toBe(true);
    expect(windowState(ago(24 * HOUR - 30_000), NOW)).toMatchObject({ canSend: false, label: "Reply window: 1 min left" });
  });

  it("is closed at exactly 24 hours and after", () => {
    const at = windowState(ago(24 * HOUR), NOW);
    expect(at).toMatchObject({ kind: "closed", canSend: false, label: "Reply window closed just now" });
    expect(windowState(ago(24 * HOUR + 5 * MIN), NOW).label).toBe("Reply window closed 5 min ago");
    expect(windowState(ago(26 * HOUR), NOW).label).toBe("Reply window closed 2 h ago");
    expect(windowState(ago(24 * HOUR + 2 * HOUR + 59 * MIN), NOW).label).toBe("Reply window closed 2 h ago");
    expect(windowState(ago(24 * HOUR + 72 * HOUR), NOW).label).toBe("Reply window closed 3 d ago");
  });

  it("accepts a number for now", () => {
    expect(windowState(ago(HOUR), NOW.getTime()).kind).toBe("open");
  });
});

describe("statusLabel", () => {
  it("shows Sending... for a fresh pending message and warns after 2 minutes", () => {
    expect(statusLabel(msg({ status: "pending", created_at: ago(30_000) }), NOW)).toEqual({ text: "Sending...", tone: "muted" });
    expect(statusLabel(msg({ status: "pending", created_at: ago(2 * MIN - 1) }), NOW)?.text).toBe("Sending...");
    expect(statusLabel(msg({ status: "pending", created_at: ago(2 * MIN) }), NOW)).toEqual({
      text: "Not confirmed - may not have been sent",
      tone: "warn",
    });
  });

  it("treats a pending message with a bad timestamp as still sending", () => {
    expect(statusLabel(msg({ status: "pending", created_at: "garbage" }), NOW)?.text).toBe("Sending...");
  });

  it("labels each delivery state", () => {
    expect(statusLabel(msg({ status: "accepted" }), NOW)?.text).toBe("Accepted by WhatsApp, not delivered yet");
    expect(statusLabel(msg({ status: "sent" }), NOW)).toEqual({ text: "Sent", tone: "muted" });
    expect(statusLabel(msg({ status: "delivered" }), NOW)).toEqual({ text: "Delivered", tone: "ok" });
    expect(statusLabel(msg({ status: "read" }), NOW)).toEqual({ text: "Read", tone: "read" });
  });

  it("shows the error, code and hint for a failure", () => {
    const l = statusLabel(msg({ status: "failed", error: "Re-engagement message", error_code: 131047, hint: "Send a template." }), NOW);
    expect(l).toEqual({ text: "Not delivered: Re-engagement message (code 131047)", tone: "error", hint: "Send a template." });
  });

  it("copes with a failure that has no error text, code or hint", () => {
    const l = statusLabel(msg({ status: "failed" }), NOW);
    expect(l).toEqual({ text: "Not delivered: unknown error", tone: "error" });
    expect(l).not.toHaveProperty("hint");
    expect(statusLabel(msg({ status: "failed", error: "x", error_code: 0 }), NOW)?.text).toBe("Not delivered: x (code 0)");
  });

  it("has no label for imported history, customer messages or event lines", () => {
    expect(statusLabel(msg({ status: null }), NOW)).toBeNull();
    expect(statusLabel(msg({ direction: "in", sender: "customer", status: "received" }), NOW)).toBeNull();
    expect(statusLabel(msg({ direction: "event", sender: "system", kind: "event", status: null }), NOW)).toBeNull();
  });
});

describe("mergeById", () => {
  it("sorts by id and adds new rows", () => {
    const out = mergeById([msg({ id: 5 }), msg({ id: 2 })], [msg({ id: 9 }), msg({ id: 3 })]);
    expect(out.map((m) => m.id)).toEqual([2, 3, 5, 9]);
  });

  it("replaces an updated row and drops duplicates", () => {
    const out = mergeById([msg({ id: 1, status: "pending" }), msg({ id: 2 })], [msg({ id: 1, status: "delivered" }), msg({ id: 1, status: "read" })]);
    expect(out).toHaveLength(2);
    expect(out[0].status).toBe("read");
  });

  it("handles empty sides and does not mutate its inputs", () => {
    const existing = [msg({ id: 2 }), msg({ id: 1 })];
    expect(mergeById([], [])).toEqual([]);
    expect(mergeById(existing, []).map((m) => m.id)).toEqual([1, 2]);
    expect(mergeById([], existing).map((m) => m.id)).toEqual([1, 2]);
    expect(existing.map((m) => m.id)).toEqual([2, 1]);
  });

  it("merges older pages in front", () => {
    const out = mergeById([msg({ id: 51 }), msg({ id: 52 })], [msg({ id: 1 }), msg({ id: 50 })]);
    expect(out.map((m) => m.id)).toEqual([1, 50, 51, 52]);
  });
});

describe("applyListChanges", () => {
  const change = (over: Partial<InboxConversationChange>): InboxConversationChange => ({ ...conv(), matches: true, ...over });

  it("removes rows that no longer match, and ignores a non-matching row not in the list", () => {
    const list = [conv({ id: 1 }), conv({ id: 2, last_message_at: "2026-12-09T09:00:00+00:00" })];
    const out = applyListChanges(list, [change({ id: 1, matches: false }), change({ id: 99, matches: false })]);
    expect(out.map((c) => c.id)).toEqual([2]);
  });

  it("updates a row in place and strips the matches flag", () => {
    const out = applyListChanges([conv({ id: 1, needs_reply: false })], [change({ id: 1, needs_reply: true })]);
    expect(out).toHaveLength(1);
    expect(out[0].needs_reply).toBe(true);
    expect(out[0]).not.toHaveProperty("matches");
  });

  it("inserts a new row and moves a chat with a new message to the top", () => {
    const list = [
      conv({ id: 3, last_message_at: "2026-12-09T10:00:00+00:00" }),
      conv({ id: 2, last_message_at: "2026-12-09T09:00:00+00:00" }),
      conv({ id: 1, last_message_at: "2026-12-09T08:00:00+00:00" }),
    ];
    const out = applyListChanges(list, [
      change({ id: 1, last_message_at: "2026-12-09T11:00:00+00:00" }),
      change({ id: 4, last_message_at: "2026-12-09T09:30:00+00:00" }),
    ]);
    expect(out.map((c) => c.id)).toEqual([1, 3, 4, 2]);
  });

  it("orders by time across different UTC offsets, then by id descending", () => {
    const out = applyListChanges(
      [],
      [
        change({ id: 1, last_message_at: "2026-12-09T10:00:00+00:00" }),
        change({ id: 2, last_message_at: "2026-12-09T15:00:00+05:30" }), // 09:30 UTC
        change({ id: 3, last_message_at: "2026-12-09T10:00:00+00:00" }),
      ],
    );
    expect(out.map((c) => c.id)).toEqual([3, 1, 2]);
  });

  it("puts rows without a last message at the bottom", () => {
    const out = applyListChanges([], [change({ id: 1, last_message_at: null }), change({ id: 2 })]);
    expect(out.map((c) => c.id)).toEqual([2, 1]);
  });

  it("does not mutate the input and handles no changes", () => {
    const list = [conv({ id: 2 }), conv({ id: 1 })];
    const copy = [...list];
    expect(applyListChanges(list, [])).toEqual(copy);
    applyListChanges(list, [change({ id: 1, matches: false })]);
    expect(list).toEqual(copy);
  });

  it("lets the last of repeated changes for one row win", () => {
    const out = applyListChanges([], [change({ id: 1, needs_reply: false }), change({ id: 1, needs_reply: true })]);
    expect(out).toHaveLength(1);
    expect(out[0].needs_reply).toBe(true);
  });
});

describe("displayName", () => {
  it("uses the display name, then the contact name, then the number", () => {
    expect(displayName(conv({ display_name: "Asha" }))).toBe("Asha");
    expect(displayName(conv({ display_name: "", contact_name: "Ravi" }))).toBe("Ravi");
    expect(displayName(conv({ display_name: " ", contact_name: null, wa_id: "919876543210" }))).toBe("+919876543210");
    expect(displayName(conv({ display_name: "", contact_name: null, wa_id: "" }))).toBe("Unknown");
  });
});

describe("previewText", () => {
  it("has no prefix for the customer", () => {
    expect(previewText(conv({ last_message_sender: "customer", last_message_preview: "Hello" }))).toBe("Hello");
  });
  it("prefixes the bot", () => {
    expect(previewText(conv({ last_message_sender: "bot", last_message_preview: "Thanks!" }))).toBe("Bot: Thanks!");
  });
  it("prefixes a person with their name, with a fallback", () => {
    expect(previewText(conv({ last_message_sender: "human", last_message_sender_name: "Asha K", last_message_preview: "On it" }))).toBe("Asha K: On it");
    expect(previewText(conv({ last_message_sender: "human", last_message_sender_name: null, last_message_preview: "On it" }))).toBe("Staff: On it");
  });
  it("has no prefix for system or unknown senders", () => {
    expect(previewText(conv({ last_message_sender: "system", last_message_preview: "Template sent" }))).toBe("Template sent");
    expect(previewText(conv({ last_message_sender: null, last_message_preview: "x" }))).toBe("x");
  });
  it("is empty without text, and flattens line breaks", () => {
    expect(previewText(conv({ last_message_sender: "bot", last_message_preview: null }))).toBe("");
    expect(previewText(conv({ last_message_sender: "bot", last_message_preview: "  " }))).toBe("");
    expect(previewText(conv({ last_message_sender: "customer", last_message_preview: "a\n\nb  c" }))).toBe("a b c");
  });
});

describe("formatListTime", () => {
  const local = (y: number, mo: number, d: number, h = 0, mi = 0) => new Date(y, mo, d, h, mi).toISOString();

  it("shows the time for today, zero padded, 24 hour", () => {
    expect(formatListTime(local(2026, 11, 9, 10, 42), NOW)).toBe("10:42");
    expect(formatListTime(local(2026, 11, 9, 0, 5), NOW)).toBe("00:05");
    expect(formatListTime(local(2026, 11, 9, 23, 59), NOW)).toBe("23:59");
  });

  it("shows the weekday for the last six days", () => {
    expect(formatListTime(local(2026, 11, 8, 23, 59), NOW)).toBe("Tue");
    expect(formatListTime(local(2026, 11, 3, 0, 1), NOW)).toBe("Thu"); // 6 days ago
  });

  it("shows day and month from a week ago", () => {
    expect(formatListTime(local(2026, 11, 2, 12), NOW)).toBe("2 Dec");
    expect(formatListTime(local(2026, 0, 1, 12), NOW)).toBe("1 Jan");
  });

  it("adds the year for another year", () => {
    expect(formatListTime(local(2025, 11, 9, 12), NOW)).toBe("9 Dec 2025");
  });

  it("falls back to the date for a time in a later day (clock skew)", () => {
    expect(formatListTime(local(2026, 11, 10, 12), NOW)).toBe("10 Dec");
  });

  it("is empty without a valid time", () => {
    expect(formatListTime(null, NOW)).toBe("");
    expect(formatListTime(undefined, NOW)).toBe("");
    expect(formatListTime("nope", NOW)).toBe("");
  });
});

describe("renderTemplate and paramCount", () => {
  const tpl = { header: "Hi {{1}}", body: "Order {{1}} ships {{2}}. {{ 1 }}", footer: "Shop Co" };

  it("fills header and body separately and joins the parts with a blank line", () => {
    expect(renderTemplate(tpl, ["Ravi"], ["A1", "Monday"])).toBe("Hi Ravi\n\nOrder A1 ships Monday. A1\n\nShop Co");
  });

  it("leaves out empty parts and keeps a placeholder with no value", () => {
    expect(renderTemplate({ header: "", body: "Hello {{1}} {{2}}", footer: "" }, [], ["Ann"])).toBe("Hello Ann {{2}}");
  });

  it("counts the highest numbered placeholder", () => {
    expect(paramCount("Order {{1}} ships {{2}} {{1}}")).toBe(2);
    expect(paramCount("no values")).toBe(0);
    expect(paramCount("{{name}}")).toBe(0);
    expect(paramCount(null)).toBe(0);
  });
});

describe("normalizeRecipient", () => {
  it("strips plus, spaces and dashes and accepts 7 to 15 digits", () => {
    expect(normalizeRecipient("+91 98765-43210")).toBe("919876543210");
    expect(normalizeRecipient("1234567")).toBe("1234567");
    expect(normalizeRecipient("123456789012345")).toBe("123456789012345");
  });

  it("rejects too short, too long and non-digits", () => {
    expect(normalizeRecipient("123456")).toBeNull();
    expect(normalizeRecipient("1234567890123456")).toBeNull();
    expect(normalizeRecipient("98765abc43210")).toBeNull();
    expect(normalizeRecipient("")).toBeNull();
  });
});

describe("matchesView", () => {
  it("keeps archived chats out of every view but Archived", () => {
    const archived = { archived_at: "2026-12-17T10:00:00Z", needs_reply: true };
    const live = { archived_at: null, needs_reply: false };
    expect(matchesView("all", archived)).toBe(false);
    expect(matchesView("needs_reply", archived)).toBe(false);
    expect(matchesView("archived", archived)).toBe(true);
    expect(matchesView("archived", live)).toBe(false);
    expect(matchesView("all", live)).toBe(true);
    expect(matchesView("needs_reply", live)).toBe(false);
    expect(matchesView("needs_reply", { archived_at: null, needs_reply: true })).toBe(true);
  });
});

describe("dateRange", () => {
  const now = new Date(2026, 11, 17, 15, 30); // 17 Dec 2026, local
  it("any time has no bounds", () => {
    expect(dateRange("any", "", "", now)).toEqual({});
  });
  it("today starts at local midnight; 7 and 30 days count today as the first day", () => {
    expect(dateRange("today", "", "", now).from).toBe(new Date(2026, 11, 17).toISOString());
    expect(dateRange("7d", "", "", now).from).toBe(new Date(2026, 11, 11).toISOString());
    expect(dateRange("30d", "", "", now).from).toBe(new Date(2026, 10, 18).toISOString());
  });
  it("a custom range includes the whole last day and ignores a bad date", () => {
    expect(dateRange("custom", "2026-12-01", "2026-12-05", now)).toEqual({
      from: new Date(2026, 11, 1).toISOString(),
      to: new Date(2026, 11, 6).toISOString(),
    });
    expect(dateRange("custom", "nonsense", "", now)).toEqual({ from: undefined, to: undefined });
  });
  it("inRange applies both bounds, the end exclusive", () => {
    const range = { from: "2026-12-01T00:00:00Z", to: "2026-12-06T00:00:00Z" };
    expect(inRange("2026-12-03T10:00:00Z", range)).toBe(true);
    expect(inRange("2026-11-30T23:59:59Z", range)).toBe(false);
    expect(inRange("2026-12-06T00:00:00Z", range)).toBe(false);
    expect(inRange(null, range)).toBe(false);
    expect(inRange(null, {})).toBe(true);
  });
});
