import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const push = vi.fn();
vi.mock("next/navigation", () => ({
  useRouter: () => ({ push, replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(""),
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
    },
    whatsapp: { list: vi.fn(), templates: vi.fn() },
  };
});
import { SessionProvider } from "@/components/app/SessionContext";
import { inbox, type Me } from "@/lib/api";
import InboxPage from "./InboxPage";
import Thread from "./Thread";
import { conv, msg, user } from "./testkit";

const web = (over = {}) =>
  conv({
    id: 5,
    channel: "web",
    connection_id: null,
    business_number: null,
    wa_id: null,
    contact_name: null,
    display_name: "Web visitor ab12",
    domain_key: "shop.example",
    window_closes_at: null,
    ...over,
  });

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(inbox.filters).mockResolvedValue({ connections: [], domain_keys: ["shop.example"] });
  vi.mocked(inbox.conversations).mockResolvedValue({ conversations: [], next_cursor: null, since: "t0" });
  vi.mocked(inbox.changes).mockResolvedValue({ conversations: [], since: "t1" });
  vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: web(), messages: [], since: "m1" });
});
afterEach(cleanup);

function renderPage() {
  const me = { user, tenant: {}, domains: [], csrf: "" } as unknown as Me;
  return render(
    <SessionProvider value={{ me, refresh: async () => undefined }}>
      <InboxPage />
    </SessionProvider>,
  );
}

describe("web chats in the list", () => {
  it("shows the Web badge, the site and the visitor name", async () => {
    vi.mocked(inbox.conversations).mockResolvedValue({
      conversations: [web(), conv({ id: 6 })],
      next_cursor: null,
      since: "t0",
    });
    renderPage();
    const row = (await screen.findByText("Web visitor ab12")).closest("li") as HTMLElement;
    expect(row.textContent).toContain("Web");
    expect(row.textContent).toContain("shop.example");
    const whatsappRow = screen.getByText("Ravi Kumar").closest("li") as HTMLElement;
    expect(whatsappRow.textContent).not.toContain("Web");
  });

  it("asks the API for one channel when a channel button is pressed", async () => {
    renderPage();
    await waitFor(() => expect(inbox.conversations).toHaveBeenCalledTimes(1));
    fireEvent.click(screen.getByRole("button", { name: "Web" }));
    await waitFor(() => expect(inbox.conversations).toHaveBeenCalledTimes(2));
    expect(vi.mocked(inbox.conversations).mock.calls[1][0]).toMatchObject({ channel: "web" });
    expect(screen.getByRole("button", { name: "Web" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "All" }));
    await waitFor(() => expect(inbox.conversations).toHaveBeenCalledTimes(3));
    expect(vi.mocked(inbox.conversations).mock.calls[2][0]?.channel).toBeUndefined();
  });
});

describe("a web thread", () => {
  const webMessages = [
    msg({ id: 1, conversation_id: 5, body: "Do you ship?" }),
    msg({ id: 2, conversation_id: 5, direction: "out", sender: "bot", body: "Yes, worldwide.", status: "sent" }),
  ];
  const openWeb = (conversation = web(), messages = webMessages) =>
    vi.mocked(inbox.open).mockResolvedValue({ conversation, messages, has_more: false, since: "m0" });
  const mount = async () => {
    render(<Thread conversationId={5} me={user} onBack={vi.fn()} onConversation={vi.fn()} />);
    await screen.findByRole("heading", { name: "Web visitor ab12" });
  };

  it("has the same controls as WhatsApp: mode bar, take over, and a reply box", async () => {
    openWeb();
    await mount();
    expect(screen.getByText("Do you ship?")).toBeTruthy();
    expect(screen.getByText("Yes, worldwide.")).toBeTruthy();
    expect(screen.getByText("Website chat · shop.example")).toBeTruthy();
    expect(screen.getByText("The bot is replying")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Take over" })).toBeTruthy();
    expect(screen.getByPlaceholderText("Write a reply")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Add emoji" })).toBeTruthy();
  });

  it("hides what only WhatsApp has: the window timer, attachments, templates and delivery lines", async () => {
    // an old chat: on WhatsApp the 24-hour window would be closed and only a template could be sent
    openWeb(web({ last_inbound_at: new Date(Date.now() - 5 * 24 * 3600_000).toISOString() }));
    await mount();
    expect(screen.queryByText(/Reply window/)).toBeNull();
    expect(screen.queryByText(/No message from the customer yet/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Choose a template/ })).toBeNull();
    expect(screen.queryByText(/24-hour reply window is closed/)).toBeNull();
    expect(screen.queryByLabelText(/Attach/i)).toBeNull();
    expect(screen.queryByText("Sent")).toBeNull();
    expect(screen.getByPlaceholderText("Write a reply")).toBeTruthy();
  });

  it("takes over on the first keystroke, sends a reply and hands back", async () => {
    openWeb();
    vi.mocked(inbox.takeover).mockResolvedValue({
      conversation: web({ mode: "human", mode_changed_by_name: "Mina" }),
      changed: true,
    });
    vi.mocked(inbox.send).mockResolvedValue({
      message: msg({ id: 9, conversation_id: 5, direction: "out", sender: "human", sender_user_id: 7, sender_name: "Mina", body: "Happy to help", status: "sent" }),
      conversation: web({ mode: "human", mode_changed_by_name: "Mina" }),
    });
    vi.mocked(inbox.handback).mockResolvedValue({ conversation: web(), changed: true, bot_replied: true });
    await mount();
    const box = screen.getByPlaceholderText("Write a reply") as HTMLTextAreaElement;
    fireEvent.change(box, { target: { value: "Happy to help" } });
    await screen.findByText(/A person is replying - taken over by Mina/);
    expect(inbox.takeover).toHaveBeenCalledWith(5, "typing");
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(inbox.send).toHaveBeenCalledWith(5, "Happy to help"));
    await screen.findByText("Happy to help", { selector: "p" });
    expect(screen.queryByText("Sent")).toBeNull(); // no WhatsApp delivery line under the reply
    fireEvent.click(screen.getByRole("button", { name: "Hand back to bot" }));
    await screen.findByText("The bot is replying");
  });
});
