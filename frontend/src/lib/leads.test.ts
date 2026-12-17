import { describe, expect, it } from "vitest";
import type { Lead } from "@/lib/api";
import { attentionOf, domainsOf, filterLeads, paginate, planUsageMessage, planUsagePercent, statusCounts, trialMessage } from "./leads";

const lead = (over: Partial<Lead>): Lead => ({
  session_id: "s",
  name: "Alice",
  email: "alice@acme.com",
  mobile_number: "",
  country: "",
  status: "OPEN",
  remarks: "",
  summary: "",
  summary_update: "",
  summary_update_at: null,
  domain: "ACME",
  channel: "web",
  time: "2026-01-01T00:00:00Z",
  tenant_id: 1,
  tenant: "smallTech",
  conversation_id: null,
  last_message_at: "2026-01-01T00:00:00Z",
  needs_reply: false,
  handoff_requested_at: null,
  suspected_bot_at: null,
  mode: "bot",
  archived: false,
  ...over,
});

const all = [
  lead({ session_id: "1", name: "Alice", status: "OPEN" }),
  lead({ session_id: "2", name: "Bob", email: "bob@x.io", status: "CLOSED", domain: "XCO", summary: "wants a quote" }),
  lead({ session_id: "3", name: "Cleo", status: "QUALIFYING", channel: "whatsapp" }),
];

describe("filterLeads", () => {
  it("searches name, email, summary and domain, ignoring case", () => {
    expect(filterLeads(all, { query: "BOB", status: "ALL", domain: "" })).toHaveLength(1);
    expect(filterLeads(all, { query: "quote", status: "ALL", domain: "" })[0].name).toBe("Bob");
    expect(filterLeads(all, { query: "xco", status: "ALL", domain: "" })[0].name).toBe("Bob");
  });

  it("also searches the latest update", () => {
    const withUpdate = [lead({ session_id: "9", summary_update: "asked for a demo on Friday" })];
    expect(filterLeads(withUpdate, { query: "demo", status: "ALL", domain: "" })).toHaveLength(1);
  });

  it("filters by status and by website together", () => {
    expect(filterLeads(all, { query: "", status: "OPEN", domain: "" }).map((l) => l.name)).toEqual(["Alice"]);
    expect(filterLeads(all, { query: "", status: "ALL", domain: "ACME" })).toHaveLength(2);
    expect(filterLeads(all, { query: "", status: "CLOSED", domain: "ACME" })).toHaveLength(0);
  });
});

describe("counts and domains", () => {
  it("counts each status", () => {
    expect(statusCounts(all)).toEqual({ ALL: 3, OPEN: 1, QUALIFYING: 1, CLOSED: 1 });
  });
  it("lists the websites once, sorted", () => {
    expect(domainsOf(all)).toEqual(["ACME", "XCO"]);
  });
});

describe("paginate", () => {
  const rows = Array.from({ length: 25 }, (_, i) => i);
  it("returns the page asked for", () => {
    expect(paginate(rows, 2).rows).toEqual([10, 11, 12, 13, 14, 15, 16, 17, 18, 19]);
    expect(paginate(rows, 3)).toMatchObject({ page: 3, pages: 3 });
  });
  it("clamps the page into range and handles no rows", () => {
    expect(paginate(rows, 99).page).toBe(3);
    expect(paginate(rows, -4).page).toBe(1);
    expect(paginate([], 1)).toEqual({ rows: [], page: 1, pages: 1 });
  });
});

describe("trialMessage", () => {
  it("shows the trial usage until the account is enabled", () => {
    const t = { enabled: false, trial_conversation_limit: 20, trial_conversations_used: 12 };
    expect(trialMessage(t)).toBe("12 of 20 trial conversations used. We'll enable your account shortly.");
    expect(trialMessage({ ...t, enabled: true })).toBeNull();
  });
});

describe("planUsageMessage", () => {
  const t = { enabled: true, plan_name: "Free", monthly_limit: 200, monthly_conversations_used: 42 };

  it("shows usage against the cap", () => {
    expect(planUsageMessage(t)).toBe("Free plan: 42 of 200 conversations used this month.");
    expect(planUsagePercent(t)).toBe(21);
  });

  it("says so when the cap is reached", () => {
    expect(planUsageMessage({ ...t, monthly_conversations_used: 200 })).toContain("limit reached");
    expect(planUsagePercent({ ...t, monthly_conversations_used: 250 })).toBe(100);
  });

  it("shows no limit on the unlimited plan, and nothing during the trial", () => {
    const pro = { ...t, plan_name: "Pro", monthly_limit: null };
    expect(planUsageMessage(pro)).toBe("Pro plan: 42 conversations this month, no limit.");
    expect(planUsagePercent(pro)).toBeNull();
    expect(planUsageMessage({ ...t, enabled: false })).toBeNull();
  });
});

describe("organising leads", () => {
  const mixed = [
    lead({ session_id: "a", name: "Web one", channel: "web", last_message_at: "2026-12-10T10:00:00Z" }),
    lead({ session_id: "b", name: "WA one", channel: "whatsapp", last_message_at: "2026-12-16T10:00:00Z" }),
    lead({ session_id: "c", name: "Old archived", channel: "web", archived: true, last_message_at: "2026-12-16T11:00:00Z" }),
  ];
  const base = { query: "", status: "ALL" as const, domain: "" };

  it("hides archived leads unless asked", () => {
    expect(filterLeads(mixed, base).map((l) => l.name)).toEqual(["Web one", "WA one"]);
    expect(filterLeads(mixed, { ...base, showArchived: true })).toHaveLength(3);
  });

  it("filters by channel and by the latest message", () => {
    expect(filterLeads(mixed, { ...base, channel: "whatsapp" }).map((l) => l.name)).toEqual(["WA one"]);
    expect(filterLeads(mixed, { ...base, range: { from: "2026-12-15T00:00:00Z" } }).map((l) => l.name)).toEqual(["WA one"]);
  });

  it("lists the attention badges, most urgent first", () => {
    const badges = attentionOf({ needs_reply: true, handoff_requested_at: "x", suspected_bot_at: "y", mode: "human", archived: false });
    expect(badges.map((b) => b.label)).toEqual(["Asked for a person", "Possible bot", "Needs attention", "A person has it"]);
    expect(attentionOf({ needs_reply: false, handoff_requested_at: null, suspected_bot_at: null, mode: "bot", archived: false })).toEqual([]);
  });
});
