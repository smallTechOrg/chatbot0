import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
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
      bulk: vi.fn(),
      archive: vi.fn(),
      unarchive: vi.fn(),
      remove: vi.fn(),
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

describe("choosing chats", () => {
  it("archives the chosen chats after a confirm that names the count", async () => {
    vi.mocked(inbox.bulk).mockResolvedValue({ results: { "1": "changed", "2": "changed" } });
    renderPage();
    await screen.findByText("Ravi");
    expect(screen.queryByRole("checkbox")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Select" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Ravi" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Asha" }));
    expect(screen.getByText("2 selected")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    const dialog = screen.getByRole("dialog", { name: "Archive 2 chats?" });
    fireEvent.click(within(dialog).getByRole("button", { name: "Archive" }));
    await waitFor(() => expect(inbox.bulk).toHaveBeenCalledWith([1, 2], "archive"));
    await waitFor(() => expect(screen.queryByText("Ravi")).toBeNull());
    expect(screen.queryByText("Asha")).toBeNull();
    expect(screen.getByText("Bo")).toBeTruthy();
    expect(screen.getByText("2 chats archived.")).toBeTruthy();
  });

  it("clicking a row in select mode chooses it instead of opening it", async () => {
    renderPage();
    await screen.findByText("Ravi");
    fireEvent.click(screen.getByRole("button", { name: "Select" }));
    fireEvent.click(screen.getByText("Bo"));
    expect(push).not.toHaveBeenCalled();
    expect(screen.getByText("1 selected")).toBeTruthy();
  });

  it("asks before deleting, says it hides the chats for everyone, and Cancel changes nothing", async () => {
    renderPage();
    await screen.findByText("Ravi");
    fireEvent.click(screen.getByRole("button", { name: "Select" }));
    fireEvent.click(screen.getByRole("button", { name: "Select all 3" }));
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete 3 chats?" });
    expect(dialog.textContent).toContain("hides them for everyone");
    fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(inbox.bulk).not.toHaveBeenCalled();
    expect(screen.getByText("Ravi")).toBeTruthy();
  });

  it("offers Restore, not Archive, in the Archived view", async () => {
    renderPage();
    await screen.findByText("Ravi");
    fireEvent.click(screen.getByRole("tab", { name: "Archived" }));
    await waitFor(() => expect(vi.mocked(inbox.conversations).mock.calls.at(-1)?.[0]).toMatchObject({ view: "archived" }));
    fireEvent.click(screen.getByRole("button", { name: "Select" }));
    expect(screen.getByRole("button", { name: "Restore" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Archive" })).toBeNull();
  });

  it("shows the server's error in the dialog and keeps the chats", async () => {
    vi.mocked(inbox.bulk).mockRejectedValue(new Error("Choose at most 100 chats at a time."));
    renderPage();
    await screen.findByText("Ravi");
    fireEvent.click(screen.getByRole("button", { name: "Select" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Select Ravi" }));
    fireEvent.click(screen.getByRole("button", { name: "Archive" }));
    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Archive" }));
    expect(await screen.findByText("Choose at most 100 chats at a time.")).toBeTruthy();
    expect(screen.getByText("Ravi")).toBeTruthy();
  });
});

describe("filters on a phone-sized bar", () => {
  it("keeps channel, number, site and date behind one Filters button and counts the active ones", async () => {
    renderPage();
    await screen.findByText("Ravi");
    expect(screen.queryByRole("group", { name: "Channel" })).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Filters" }));
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "7d" } });
    await waitFor(() => expect(vi.mocked(inbox.conversations).mock.calls.at(-1)?.[0]?.from).toBeTruthy());
    expect(vi.mocked(inbox.conversations).mock.calls.at(-1)?.[0]?.to).toBeUndefined();
    expect(screen.getByRole("button", { name: "Filters (1)" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Date"), { target: { value: "custom" } });
    fireEvent.change(screen.getByLabelText("From"), { target: { value: "2026-12-01" } });
    fireEvent.change(screen.getByLabelText("To"), { target: { value: "2026-12-05" } });
    await waitFor(() => expect(vi.mocked(inbox.conversations).mock.calls.at(-1)?.[0]?.to).toBeTruthy());
  });
});

describe("the open chat", () => {
  const open = (over = {}) =>
    vi.mocked(inbox.open).mockResolvedValue({ conversation: conv(over), messages: [msg()], has_more: false, since: "m0" });

  it("archives from the Actions menu and shows the archived note, then restores", async () => {
    open();
    vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv(), messages: [], since: "m1" });
    const archived = conv({ archived_at: "2026-12-17T10:00:00Z" });
    vi.mocked(inbox.archive).mockResolvedValue({ conversation: archived, changed: true });
    vi.mocked(inbox.unarchive).mockResolvedValue({ conversation: conv(), changed: true });
    const onConversation = vi.fn();
    render(<Thread conversationId={1} me={user} onBack={vi.fn()} onConversation={onConversation} />);
    await screen.findByRole("heading", { name: "Ravi Kumar" });
    fireEvent.click(screen.getByRole("button", { name: "Actions" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Archive" }));
    expect(await screen.findByText(/This chat is archived/)).toBeTruthy();
    expect(onConversation).toHaveBeenCalledWith(archived);
    fireEvent.click(screen.getByRole("button", { name: "Actions" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Restore" }));
    await waitFor(() => expect(screen.queryByText(/This chat is archived/)).toBeNull());
  });

  it("deletes after a confirm and tells the page", async () => {
    open();
    vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv(), messages: [], since: "m1" });
    vi.mocked(inbox.remove).mockResolvedValue({ changed: true });
    const onDeleted = vi.fn();
    render(<Thread conversationId={1} me={user} onBack={vi.fn()} onConversation={vi.fn()} onDeleted={onDeleted} />);
    await screen.findByRole("heading", { name: "Ravi Kumar" });
    fireEvent.click(screen.getByRole("button", { name: "Actions" }));
    fireEvent.click(screen.getByRole("menuitem", { name: "Delete" }));
    const dialog = screen.getByRole("dialog", { name: "Delete this chat?" });
    expect(inbox.remove).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(onDeleted).toHaveBeenCalledWith(1));
  });
});
