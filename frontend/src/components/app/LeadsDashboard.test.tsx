import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/lib/api", async () => {
  class ApiError extends Error {}
  return { ApiError, leads: { list: vi.fn(), update: vi.fn(), history: vi.fn() } };
});
import { leads as leadsApi, type Lead, type Me } from "@/lib/api";
import LeadsDashboard from "./LeadsDashboard";
import { SessionProvider } from "./SessionContext";

const lead = (over: Partial<Lead>): Lead => ({
  session_id: "s",
  name: "Alice",
  email: "",
  mobile_number: "",
  country: "",
  status: "OPEN",
  remarks: "",
  summary: "",
  summary_update: "",
  summary_update_at: null,
  domain: "shop.example",
  channel: "web",
  time: "2026-12-01T00:00:00Z",
  tenant_id: 1,
  tenant: "T",
  conversation_id: null,
  last_message_at: new Date().toISOString(),
  needs_reply: false,
  handoff_requested_at: null,
  suspected_bot_at: null,
  mode: "bot",
  archived: false,
  ...over,
});

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(leadsApi.list).mockResolvedValue([
    lead({ session_id: "1", name: "Newest", conversation_id: 11, needs_reply: true, handoff_requested_at: "2026-12-17T10:00:00Z" }),
    lead({ session_id: "2", name: "Chat on WhatsApp", channel: "whatsapp", conversation_id: 12, mode: "human" }),
    lead({ session_id: "3", name: "Shelved", conversation_id: 13, archived: true }),
    lead({ session_id: "4", name: "Before the Inbox" }),
  ]);
});
afterEach(cleanup);

function renderPage() {
  const me = { user: { id: 1 }, tenant: { enabled: false }, domains: [], csrf: "" } as unknown as Me;
  return render(
    <SessionProvider value={{ me, refresh: async () => undefined }}>
      <LeadsDashboard />
    </SessionProvider>,
  );
}

describe("leads page", () => {
  it("keeps the server's order, links each chat to the Inbox and shows attention badges", async () => {
    renderPage();
    await screen.findByText("Newest");
    const names = screen.getAllByRole("button", { name: /Newest|Chat on WhatsApp|Before the Inbox/ }).map((b) => b.textContent);
    expect(names).toEqual(["Newest", "Chat on WhatsApp", "Before the Inbox"]);
    const row = screen.getByText("Newest").closest("tr") as HTMLElement;
    expect(within(row).getByText("Asked for a person")).toBeTruthy();
    expect(within(row).getByText("Needs attention")).toBeTruthy();
    expect(within(row).getByRole("link", { name: "Open in Inbox" }).getAttribute("href")).toMatch(/^\/dashboard\/inbox\/?\?c=11$/);
    const older = screen.getByText("Before the Inbox").closest("tr") as HTMLElement;
    expect(within(older).queryByRole("link", { name: "Open in Inbox" })).toBeNull();
    expect(within(screen.getByText("Chat on WhatsApp").closest("tr") as HTMLElement).getByText("A person has it")).toBeTruthy();
  });

  it("hides archived leads until Show archived is on", async () => {
    renderPage();
    await screen.findByText("Newest");
    expect(screen.queryByText("Shelved")).toBeNull();
    fireEvent.click(screen.getByRole("checkbox", { name: "Show archived" }));
    expect(screen.getByText("Shelved")).toBeTruthy();
  });

  it("filters by channel", async () => {
    renderPage();
    await screen.findByText("Newest");
    fireEvent.click(screen.getByRole("button", { name: "WhatsApp" }));
    expect(screen.queryByText("Newest")).toBeNull();
    expect(screen.getByText("Chat on WhatsApp")).toBeTruthy();
  });
});
