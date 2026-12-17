import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/lib/api", async () => {
  class ApiError extends Error {}
  return { ApiError, enquiries: { list: vi.fn(), stats: vi.fn(), update: vi.fn(), bulk: vi.fn(), events: vi.fn() } };
});
import { enquiries as api, type Enquiry, type Me } from "@/lib/api";
import { SessionProvider } from "@/components/app/SessionContext";
import OverviewPage from "./OverviewPage";

const NOW = Date.now();
const card = (id: string, over: Partial<Enquiry> = {}): Enquiry => ({
  session_id: id,
  conversation_id: 7,
  name: `Name ${id}`,
  contact: { email: "", phone: "", country: "" },
  channel: "web",
  site: "ACME",
  last_message_at: new Date(NOW - 5 * 60_000).toISOString(),
  created_at: new Date(NOW - 5 * 60_000).toISOString(),
  summary: `Summary of ${id}`,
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

const me = {
  user: { id: 1, email: "a@b.c", display_name: null, is_admin: false, tenant_id: 1 },
  tenant: { id: 1, name: "T", enabled: true, trial_conversation_limit: 20, trial_conversations_used: 0, plan: "free", plan_name: "Free", monthly_limit: 200, monthly_conversations_used: 3 },
  domains: [],
  csrf: "",
} as unknown as Me;

const stats = { open: 2, needing_action: 1, new_today: 1, counts: { open: 2, closed: 4, archived: 1, not: 0 } };

function renderPage() {
  return render(
    <SessionProvider value={{ me, refresh: vi.fn() }}>
      <OverviewPage />
    </SessionProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(api.list).mockResolvedValue({
    enquiries: [
      card("a", { action: { kind: "ai", text: "Send the quote", since: null }, update: { text: "Wants Friday", at: null }, contact: { email: "a@x.io", phone: "+91 1", country: "" } }),
      card("b", { conversation_id: null, summary: "" }),
    ],
    next_cursor: null,
  });
  vi.mocked(api.stats).mockResolvedValue(stats);
  vi.mocked(api.bulk).mockResolvedValue({});
  vi.mocked(api.update).mockResolvedValue(card("a"));
});
afterEach(cleanup);

describe("OverviewPage", () => {
  it("shows the action, the summary and the update on each card, and the counts in the tabs", async () => {
    renderPage();
    const a = await screen.findByRole("article", { name: /Name a/ });
    expect(within(a).getByText("Send the quote")).toBeTruthy();
    expect(within(a).getByText("Summary of a")).toBeTruthy();
    expect(within(a).getByText("Wants Friday")).toBeTruthy();
    expect(within(a).getByRole("link", { name: "Open chat" }).getAttribute("href")).toMatch(/\/dashboard\/inbox\/?\?c=7$/);
    const b = screen.getByRole("article", { name: /Name b/ });
    expect(within(b).getByText("Summary coming soon")).toBeTruthy();
    expect((within(b).getByRole("button", { name: "Open chat" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByRole("tab", { name: /Closed/ }).textContent).toContain("4");
    expect(screen.getByTestId("plan-usage").textContent).toContain("3 of 200");
  });

  it("asks the server for the filtered list: the Needs action toggle, then a tab", async () => {
    renderPage();
    await screen.findByRole("article", { name: /Name a/ });
    fireEvent.click(screen.getByRole("button", { name: "Needs action" }));
    await waitFor(() => expect(vi.mocked(api.list).mock.calls.at(-1)?.[0]).toMatchObject({ state: "open", attention: true }));
    fireEvent.click(screen.getByRole("tab", { name: /Archived/ }));
    await waitFor(() => expect(vi.mocked(api.list).mock.calls.at(-1)?.[0]).toMatchObject({ state: "archived" }));
    expect(vi.mocked(api.list).mock.calls.at(-1)?.[0]?.attention).toBeUndefined();
  });

  it("closes a card at once, offers Undo, and Undo puts the previous state back", async () => {
    renderPage();
    const a = await screen.findByRole("article", { name: /Name a/ });
    fireEvent.click(within(a).getByRole("button", { name: /Change state of Name a/ }));
    vi.mocked(api.bulk).mockImplementation(async () => {
      vi.mocked(api.list).mockResolvedValue({ enquiries: [card("b")], next_cursor: null }); // the server has moved it
      return {};
    });
    fireEvent.click(screen.getByRole("menuitem", { name: "Closed" }));
    expect(await screen.findByText("Enquiry closed")).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole("article", { name: /Name a/ })).toBeNull());
    expect(api.bulk).toHaveBeenCalledWith(["a"], "close");
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    });
    expect(api.bulk).toHaveBeenLastCalledWith(["a"], "open");
  });

  it("selects cards, shows the bulk bar, and asks before deleting", async () => {
    renderPage();
    await screen.findByRole("article", { name: /Name a/ });
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Name a" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Name b" }));
    const bar = screen.getByRole("region", { name: "Bulk actions" });
    expect(bar.textContent).toContain("2 selected");
    fireEvent.click(within(bar).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(api.bulk).toHaveBeenCalledWith(["a", "b"], "archive"));

    await screen.findByText("2 enquiries archived");
  });

  it("confirms a delete with the count and only then deletes", async () => {
    renderPage();
    await screen.findByRole("article", { name: /Name a/ });
    fireEvent.click(screen.getByRole("checkbox", { name: "Select all" }));
    fireEvent.click(within(screen.getByRole("region", { name: "Bulk actions" })).getByRole("button", { name: "Delete…" }));
    const dialog = screen.getByRole("dialog");
    expect(dialog.textContent).toContain("Delete 2 enquiries?");
    expect(api.bulk).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(api.bulk).toHaveBeenCalledWith(["a", "b"], "delete"));
  });

  it("saves notes when the box loses focus", async () => {
    renderPage();
    const a = await screen.findByRole("article", { name: /Name a/ });
    fireEvent.click(within(a).getByRole("button", { name: "Notes" }));
    const box = within(a).getByLabelText("Notes");
    fireEvent.change(box, { target: { value: "Call back" } });
    fireEvent.blur(box);
    await waitFor(() => expect(api.update).toHaveBeenCalledWith("a", { notes: "Call back" }));
    expect(await within(a).findByText("Saved")).toBeTruthy();
  });

  it("loads the history only when it is opened", async () => {
    vi.mocked(api.events).mockResolvedValue([{ id: 1, kind: "state", label: "Closed by Una", user: { id: 1, name: "Una" }, at: "2026-12-03T10:42:00Z" }]);
    renderPage();
    const a = await screen.findByRole("article", { name: /Name a/ });
    expect(api.events).not.toHaveBeenCalled();
    fireEvent.click(within(a).getByRole("button", { name: "History" }));
    expect(await within(a).findByText("Closed by Una")).toBeTruthy();
  });

  it("shows an error with Retry, and the friendly empty states", async () => {
    vi.mocked(api.list).mockRejectedValueOnce(new Error("x"));
    renderPage();
    expect(await screen.findByRole("alert")).toBeTruthy();
    vi.mocked(api.list).mockResolvedValue({ enquiries: [], next_cursor: null });
    fireEvent.click(screen.getByRole("button", { name: /Retry/ }));
    expect(await screen.findByText("No open enquiries")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Needs action" }));
    expect(await screen.findByText("Nothing needs you. Nice.")).toBeTruthy();
  });
});
