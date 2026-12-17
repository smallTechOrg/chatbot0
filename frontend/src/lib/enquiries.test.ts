import { describe, expect, it } from "vitest";
import type { Enquiry } from "./api";
import { actionAge, actionText, cardName, clearChip, DEFAULT_FILTERS, filterChips, mergeFirstPage, popoverFilterCount, relativeTime, shiftCounts, toQuery } from "./enquiries";

const NOW = new Date(2026, 11, 17, 12, 0, 0).getTime();
const at = (minutesAgo: number) => new Date(NOW - minutesAgo * 60_000).toISOString();

const card = (id: string, minutesAgo: number, over: Partial<Enquiry> = {}): Enquiry => ({
  session_id: id,
  conversation_id: 1,
  name: id,
  contact: { email: "", phone: "", country: "" },
  channel: "web",
  site: "ACME",
  last_message_at: at(minutesAgo),
  created_at: at(minutesAgo),
  summary: "",
  update: null,
  action: { kind: "none", text: "No action needed", since: null },
  badges: [],
  state: "open",
  state_source: "ai",
  is_enquiry: true,
  enquiry_source: "ai",
  classified: true,
  notes: "",
  mode: "bot",
  needs_reply: false,
  ...over,
});

describe("relativeTime", () => {
  it("speaks in minutes, hours and days, then dates", () => {
    expect(relativeTime(at(0.2), NOW)).toBe("just now");
    expect(relativeTime(at(5), NOW)).toBe("5 min ago");
    expect(relativeTime(at(130), NOW)).toBe("2 h ago");
    expect(relativeTime(at(60 * 24 * 3), NOW)).toBe("3 d ago");
    expect(relativeTime(new Date(2026, 10, 3, 9).toISOString(), NOW)).toBe("3 Nov");
    expect(relativeTime(null, NOW)).toBe("");
  });
});

describe("the action line", () => {
  it("says since when a reply waits: a clock time today, days when older", () => {
    const today = { kind: "reply_waiting" as const, text: "Reply waiting", since: new Date(2026, 11, 17, 10, 42).toISOString() };
    expect(actionText(today, NOW)).toBe("Reply waiting since 10:42");
    const older = { ...today, since: new Date(2026, 11, 15, 10, 42).toISOString() };
    expect(actionText(older, NOW)).toBe("Reply waiting for 2 days");
    expect(actionAge(today, NOW)).toBe("");
  });
  it("keeps the server's text for the other kinds and shows their age", () => {
    const ai = { kind: "ai" as const, text: "Send the quote", since: at(90) };
    expect(actionText(ai, NOW)).toBe("Send the quote");
    expect(actionAge(ai, NOW)).toBe("1 h ago");
    expect(actionAge({ kind: "none", text: "No action needed", since: null }, NOW)).toBe("");
  });
});

describe("filters", () => {
  it("builds the API query: Needs action means open + attention, dates become moments, empty values are left out", () => {
    const q = toQuery({ ...DEFAULT_FILTERS, tab: "closed", attention: true, channel: "web", q: " priya " }, NOW, "CUR");
    expect(q).toMatchObject({ state: "open", attention: true, channel: "web", q: "priya", cursor: "CUR", limit: 30 });
    const today = toQuery({ ...DEFAULT_FILTERS, preset: "today" }, NOW);
    expect(today.from).toBe(new Date(2026, 11, 17).toISOString());
    expect(toQuery(DEFAULT_FILTERS, NOW).attention).toBeUndefined();
  });

  it("lists the filters that are on as chips and clears them one by one", () => {
    const on = { ...DEFAULT_FILTERS, attention: true, channel: "whatsapp" as const, site: "ACME", preset: "7d" as const, q: "x" };
    expect(filterChips(on).map((c) => c.label)).toEqual(["Needs action", "WhatsApp", "ACME", "7 days", '"x"']);
    expect(popoverFilterCount(on)).toBe(3);
    expect(filterChips(clearChip(clearChip(on, "channel"), "date")).map((c) => c.key)).toEqual(["attention", "site", "q"]);
    expect(filterChips(DEFAULT_FILTERS)).toEqual([]);
  });
});

describe("mergeFirstPage", () => {
  it("replaces cards by session id, adds new ones on top and keeps older loaded pages", () => {
    const current = [card("a", 10), card("b", 20), card("old1", 500), card("old2", 600)];
    const fresh = [card("new", 1), card("a", 10, { summary: "updated" }), card("b", 20)];
    const merged = mergeFirstPage(current, fresh, true);
    expect(merged.map((e) => e.session_id)).toEqual(["new", "a", "b", "old1", "old2"]);
    expect(merged[1].summary).toBe("updated");
  });
  it("drops a card that left the first page's range, and everything missing when the page was the last", () => {
    const current = [card("a", 10), card("gone", 15), card("b", 20), card("old", 500)];
    const fresh = [card("a", 10), card("b", 20)];
    expect(mergeFirstPage(current, fresh, true).map((e) => e.session_id)).toEqual(["a", "b", "old"]);
    expect(mergeFirstPage(current, fresh, false).map((e) => e.session_id)).toEqual(["a", "b"]);
  });
});

describe("small helpers", () => {
  it("moves counts between tabs", () => {
    const counts = { open: 5, closed: 2, archived: 0, not: 1 };
    expect(shiftCounts(counts, "open", "closed", 2)).toEqual({ open: 3, closed: 4, archived: 0, not: 1 });
    expect(shiftCounts(counts, "archived", null, 3).archived).toBe(0);
  });
  it("names a card by its name, then its contact", () => {
    expect(cardName({ name: " ", contact: { email: "a@b.c", phone: "", country: "" } })).toBe("a@b.c");
    expect(cardName({ name: "", contact: { email: "", phone: "", country: "" } })).toBe("Unknown visitor");
  });
});
