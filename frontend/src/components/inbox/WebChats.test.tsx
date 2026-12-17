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
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.click(screen.getByRole("button", { name: "Web" }));
    await waitFor(() => expect(inbox.conversations).toHaveBeenCalledTimes(2));
    expect(vi.mocked(inbox.conversations).mock.calls[1][0]).toMatchObject({ channel: "web" });
    expect(screen.getByRole("button", { name: "Web" }).getAttribute("aria-pressed")).toBe("true");
    fireEvent.click(screen.getByRole("button", { name: "All channels" }));
    await waitFor(() => expect(inbox.conversations).toHaveBeenCalledTimes(3));
    expect(vi.mocked(inbox.conversations).mock.calls[2][0]?.channel).toBeUndefined();
  });
});

describe("a web thread", () => {
  it("is read-only: no mode bar, no composer, no window timer, one muted line", async () => {
    vi.mocked(inbox.open).mockResolvedValue({
      conversation: web(),
      messages: [
        msg({ id: 1, conversation_id: 5, body: "Do you ship?" }),
        msg({ id: 2, conversation_id: 5, direction: "out", sender: "bot", body: "Yes, worldwide.", status: "sent" }),
      ],
      has_more: false,
      since: "m0",
    });
    render(<Thread conversationId={5} me={user} onBack={vi.fn()} onConversation={vi.fn()} />);
    await screen.findByRole("heading", { name: "Web visitor ab12" });
    expect(screen.getByText("Do you ship?")).toBeTruthy();
    expect(screen.getByText("Yes, worldwide.")).toBeTruthy();
    expect(screen.getByText("Website chat · shop.example")).toBeTruthy();
    expect(screen.getByText("Replying to website chats is coming soon.")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Take over" })).toBeNull();
    expect(screen.queryByPlaceholderText("Write a reply")).toBeNull();
    expect(screen.queryByText(/Reply window/)).toBeNull();
  });
});
