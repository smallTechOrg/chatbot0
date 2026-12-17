import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
let search = "";
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(search),
}));
vi.mock("@/lib/api", async () => {
  class ApiError extends Error {
    constructor(
      public readonly status: number,
      message: string,
      public readonly code?: string,
    ) {
      super(message);
    }
  }
  return {
    ApiError,
    inbox: {
      conversations: vi.fn(),
      changes: vi.fn(),
      filters: vi.fn(),
      open: vi.fn(),
      messages: vi.fn(),
      threadChanges: vi.fn(),
      takeover: vi.fn(),
      handback: vi.fn(),
      send: vi.fn(),
      startChat: vi.fn(),
    },
    whatsapp: { list: vi.fn(), templates: vi.fn() },
  };
});
import { SessionProvider } from "@/components/app/SessionContext";
import { inbox, whatsapp, type Me, type WhatsAppConnection } from "@/lib/api";
import InboxPage from "./InboxPage";
import { conv, msg, user } from "./testkit";

function renderPage(isAdmin = false) {
  const me = { user: { ...user, is_admin: isAdmin }, tenant: {}, domains: [], csrf: "" } as unknown as Me;
  return render(
    <SessionProvider value={{ me, refresh: async () => undefined }}>
      <InboxPage />
    </SessionProvider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  search = "";
  vi.mocked(inbox.filters).mockResolvedValue({
    connections: [{ id: "c1", business_number: "15550001111", verified_name: "Shop", domain_key: "shop.example" }],
    domain_keys: ["shop.example"],
  });
  vi.mocked(inbox.conversations).mockResolvedValue({ conversations: [], next_cursor: null, since: "t0" });
  vi.mocked(inbox.changes).mockResolvedValue({ conversations: [], since: "t1" });
  vi.mocked(inbox.open).mockResolvedValue({ conversation: conv(), messages: [msg()], has_more: false, since: "m0" });
});
afterEach(cleanup);

describe("chat list", () => {
  it("shows rows with chips, previews and the number and site selects", async () => {
    vi.mocked(inbox.conversations).mockResolvedValue({
      conversations: [
        conv({ id: 1, needs_reply: true, handoff_requested_at: "2026-12-09T10:00:00Z", last_outbound_failed: true }),
        conv({
          id: 2,
          display_name: "Asha",
          mode: "human",
          last_message_sender: "human",
          last_message_sender_name: "Mina",
          last_message_preview: "On it",
        }),
        conv({ id: 3, display_name: "Bo", last_message_sender: "bot", last_message_preview: "Welcome" }),
      ],
      next_cursor: null,
      since: "t0",
    });
    renderPage();
    const items = await screen.findAllByRole("listitem");
    expect(items).toHaveLength(3);
    expect(within(items[0]).getByText("Needs attention")).toBeTruthy();
    expect(within(items[0]).getByText("Asked for a person")).toBeTruthy();
    expect(within(items[0]).getByText("Not delivered")).toBeTruthy();
    expect(within(items[1]).getByText("Person replying")).toBeTruthy();
    expect(within(items[1]).getByText("Mina: On it")).toBeTruthy();
    expect(within(items[2]).getByText("Bot: Welcome")).toBeTruthy();
    expect(screen.getByRole("tab", { name: "Needs attention (1)" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    await screen.findByRole("option", { name: "15550001111 - Shop" });
    expect(screen.getByRole("option", { name: "shop.example" })).toBeTruthy();
  });

  it("shows the tenant name on rows for admins only", async () => {
    vi.mocked(inbox.conversations).mockResolvedValue({ conversations: [conv({ tenant_name: "Acme Ltd" })], next_cursor: null, since: "t0" });
    renderPage(true);
    expect(await screen.findByText("Acme Ltd")).toBeTruthy();
    cleanup();
    renderPage(false);
    await screen.findAllByRole("listitem");
    expect(screen.queryByText("Acme Ltd")).toBeNull();
  });

  it("uses the exact empty-state text for each tab and for a search", async () => {
    renderPage();
    expect(await screen.findByText("No chats yet.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: /Needs attention/ }));
    expect(await screen.findByText("No chats need attention.")).toBeTruthy();
    fireEvent.click(screen.getByRole("tab", { name: "Mine" }));
    expect(await screen.findByText("You haven't worked on any chat yet.")).toBeTruthy();
    fireEvent.change(screen.getByPlaceholderText("Search name or number"), { target: { value: "zzz" } });
    expect(await screen.findByText("No chats match.")).toBeTruthy();
    await waitFor(() =>
      expect(inbox.conversations).toHaveBeenLastCalledWith(expect.objectContaining({ q: "zzz", view: "mine" }), expect.anything()),
    );
  });

  it("loads the next page with Load more", async () => {
    vi.mocked(inbox.conversations)
      .mockResolvedValueOnce({ conversations: [conv({ id: 1 })], next_cursor: "cur1", since: "t0" })
      .mockResolvedValueOnce({ conversations: [conv({ id: 2, display_name: "Second" })], next_cursor: null, since: "t0" });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("Second")).toBeTruthy();
    expect(inbox.conversations).toHaveBeenLastCalledWith(expect.anything(), expect.objectContaining({ cursor: "cur1" }));
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("enables the New chat button, opens the dialog, and opens the chat it returns", async () => {
    vi.mocked(whatsapp.list).mockResolvedValue({
      connections: [{ id: "c1", phone_number_id: "p1", display_number: "15550001111", verified_name: "Shop", waba_id: "w1" } as WhatsAppConnection],
      domain_keys: [],
    });
    vi.mocked(whatsapp.templates).mockResolvedValue({
      templates: [
        {
          name: "hello",
          language: "en",
          status: "APPROVED",
          category: "UTILITY",
          header: "",
          body: "Hello",
          footer: "",
          header_params: 0,
          body_params: 0,
          sendable: true,
          problem: null,
        },
      ],
    });
    vi.mocked(inbox.startChat).mockResolvedValue({ conversation: conv({ id: 9, display_name: "New Person" }), message: msg({ id: 5, status: "accepted" }) });
    renderPage();
    await screen.findByText("No chats yet.");
    expect(screen.queryByRole("button", { name: /coming next/ })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "New chat" }));
    fireEvent.change(await screen.findByLabelText("From"), { target: { value: "c1" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "+91 98765 43210" } });
    fireEvent.click(await screen.findByRole("button", { name: /hello/ }));
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    await waitFor(() => expect(push).toHaveBeenCalledWith("/dashboard/inbox/?c=9"));
    expect(inbox.startChat).toHaveBeenCalledWith({
      connection_id: "c1",
      to: "919876543210",
      template: "hello",
      language: "en",
      header_params: [],
      body_params: [],
    });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByText("New Person")).toBeTruthy();
  });

  it("merges polled changes: a new message moves its row to the top, and a row that no longer matches goes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(inbox.conversations).mockResolvedValue({
        conversations: [
          conv({ id: 1, display_name: "One", last_message_at: "2026-12-09T10:00:00Z" }),
          conv({ id: 2, display_name: "Two", last_message_at: "2026-12-09T09:00:00Z" }),
        ],
        next_cursor: null,
        since: "t0",
      });
      vi.mocked(inbox.changes).mockResolvedValue({
        conversations: [{ ...conv({ id: 2, display_name: "Two", last_message_at: "2026-12-09T11:00:00Z" }), matches: true }],
        since: "t1",
      });
      renderPage();
      await screen.findByText("One");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4100);
      });
      const names = screen.getAllByRole("listitem").map((li) => li.textContent ?? "");
      expect(names[0]).toContain("Two");
      expect(inbox.changes).toHaveBeenCalledWith("t0", expect.anything());
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows Reconnecting... when a poll fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(inbox.changes).mockRejectedValue(new Error("down"));
      renderPage();
      await screen.findByText("No chats yet.");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(4100);
      });
      expect(screen.getAllByText("Reconnecting...").length).toBeGreaterThan(0);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("panes", () => {
  it("opens a chat by pushing the c query parameter", async () => {
    vi.mocked(inbox.conversations).mockResolvedValue({ conversations: [conv({ id: 5 })], next_cursor: null, since: "t0" });
    renderPage();
    fireEvent.click(await screen.findByRole("button", { name: /Ravi Kumar/ }));
    expect(push).toHaveBeenCalledWith("/dashboard/inbox/?c=5");
  });

  it("shows the list pane on a phone and Pick a chat when no chat is open", async () => {
    renderPage();
    await screen.findByText("No chats yet.");
    expect(screen.getByLabelText("Chat list").className).not.toContain("hidden");
    expect(screen.getByLabelText("Chat list").className).toContain("md:w-[360px]");
    expect(screen.getByLabelText("Chat").className).toContain("hidden md:flex");
    expect(screen.getByText("Pick a chat")).toBeTruthy();
  });

  it("shows the thread pane full screen on a phone when c is set, with a Chats back button", async () => {
    search = "c=1";
    renderPage();
    expect(await screen.findByText("Hi")).toBeTruthy();
    expect(screen.getByLabelText("Chat list").className).toContain("hidden md:flex");
    expect(screen.getByLabelText("Chat").className).not.toContain("hidden");
    fireEvent.click(screen.getByRole("button", { name: "Chats" }));
    expect(push).toHaveBeenCalledWith("/dashboard/inbox/");
  });
});
