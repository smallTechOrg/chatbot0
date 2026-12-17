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

const rows = [conv({ id: 1, display_name: "Ravi" }), conv({ id: 2, display_name: "Asha" }), conv({ id: 3, display_name: "Bo" })];

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(inbox.filters).mockResolvedValue({ connections: [], domain_keys: [] });
  vi.mocked(inbox.conversations).mockResolvedValue({ conversations: rows, next_cursor: null, since: "t0" });
  vi.mocked(inbox.changes).mockResolvedValue({ conversations: [], since: "t1" });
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

describe("the Inbox is only for chatting", () => {
  it("has no select mode, bulk bar, archive or delete controls and no filters panel", async () => {
    renderPage();
    await screen.findByText("Ravi");
    for (const name of ["Select", "Filters", "Archive", "Delete", "Restore"]) {
      expect(screen.queryByRole("button", { name })).toBeNull();
    }
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByRole("tab", { name: "Archived" })).toBeNull();
    expect(screen.getAllByRole("tab").map((t) => t.textContent)).toEqual(["All", "Needs you", "Mine"]);
  });

  it("keeps search, the channel choice and New chat", async () => {
    renderPage();
    await screen.findByText("Ravi");
    expect(screen.getByPlaceholderText("Search name or number")).toBeTruthy();
    expect(screen.getByRole("button", { name: "New chat" })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "WhatsApp" }));
    await waitFor(() => expect(vi.mocked(inbox.conversations).mock.calls.at(-1)?.[0]).toMatchObject({ channel: "whatsapp" }));
  });

  it("shows a count on the Needs you tab", async () => {
    vi.mocked(inbox.conversations).mockResolvedValue({
      conversations: [conv({ id: 1, needs_reply: true }), conv({ id: 2, display_name: "Asha", needs_reply: true }), conv({ id: 3, display_name: "Bo" })],
      next_cursor: null,
      since: "t0",
    });
    renderPage();
    expect(await screen.findByRole("tab", { name: "Needs you 2" })).toBeTruthy();
  });
});

describe("the open chat", () => {
  const open = (over = {}) =>
    vi.mocked(inbox.open).mockResolvedValue({ conversation: conv(over), messages: [msg()], has_more: false, since: "m0" });

  it("has no Actions menu, but says when the chat is archived", async () => {
    open({ archived_at: "2026-12-17T10:00:00Z" });
    vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv({ archived_at: "2026-12-17T10:00:00Z" }), messages: [], since: "m1" });
    render(<Thread conversationId={1} me={user} onBack={vi.fn()} onConversation={vi.fn()} />);
    await screen.findByRole("heading", { name: "Ravi Kumar" });
    expect(screen.queryByRole("button", { name: "Actions" })).toBeNull();
    expect(screen.getByText(/This chat is archived/)).toBeTruthy();
  });

  it("is read-only when its number was removed", async () => {
    open({ connection_removed: true });
    vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv({ connection_removed: true }), messages: [], since: "m1" });
    render(<Thread conversationId={1} me={user} onBack={vi.fn()} onConversation={vi.fn()} />);
    await screen.findByRole("heading", { name: "Ravi Kumar" });
    expect(screen.getByText("This number was removed.")).toBeTruthy();
    expect(screen.queryByPlaceholderText(/message/i)).toBeNull();
    expect(screen.queryByRole("button", { name: /take over/i })).toBeNull();
  });
});
