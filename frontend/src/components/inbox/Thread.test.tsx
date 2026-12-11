import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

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
      open: vi.fn(),
      messages: vi.fn(),
      threadChanges: vi.fn(),
      takeover: vi.fn(),
      handback: vi.fn(),
      send: vi.fn(),
      sendTemplate: vi.fn(),
      sendMedia: vi.fn(),
    },
    whatsapp: { templates: vi.fn() },
  };
});
import { ApiError, inbox, whatsapp } from "@/lib/api";
import Thread from "./Thread";
import { conv, msg, user } from "./testkit";

// A local time on today's date, so the "Today" day label does not depend on the run date.
function todayAt(h: number, m: number) {
  const d = new Date();
  d.setHours(h, m, 0, 0);
  return d.toISOString();
}

const onBack = vi.fn();
const onConversation = vi.fn();

function open(conversation = conv(), messages = [msg()], hasMore = false) {
  vi.mocked(inbox.open).mockResolvedValue({ conversation, messages, has_more: hasMore, since: "m0" });
}
async function mount() {
  render(<Thread conversationId={1} me={user} onBack={onBack} onConversation={onConversation} />);
  await screen.findByRole("heading", { name: /Ravi|Asha/ });
}
const box = () => screen.getByPlaceholderText("Write a reply") as HTMLTextAreaElement;

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv(), messages: [], since: "m1" });
});
afterEach(cleanup);

describe("messages", () => {
  it("renders bubbles by sender with labels, times of day and event lines", async () => {
    open(conv(), [
      msg({ id: 1, body: "Hi from customer" }),
      msg({ id: 2, direction: "out", sender: "bot", body: "Bot answer", status: "sent" }),
      msg({ id: 3, direction: "out", sender: "human", sender_user_id: 7, sender_name: "Mina", body: "Mine", status: "delivered" }),
      msg({ id: 4, direction: "out", sender: "human", sender_user_id: 9, sender_name: "Asha", body: "Theirs", status: "read" }),
      msg({ id: 5, direction: "event", sender: "system", event: "takeover", sender_name: "Asha", body: null, status: null, created_at: todayAt(10, 42) }),
      msg({ id: 6, direction: "event", sender: "system", event: "person_requested", body: null, status: null }),
      msg({ id: 7, direction: "event", sender: "system", event: "handback", sender_name: "Asha", body: null, status: null }),
    ]);
    await mount();
    expect(screen.getByText("Hi from customer").closest("[data-sender]")?.getAttribute("data-sender")).toBe("customer");
    expect(screen.getByText("Bot answer").closest("[data-sender]")?.getAttribute("data-sender")).toBe("bot");
    expect(screen.getByText("Bot")).toBeTruthy();
    expect(screen.getByText("You")).toBeTruthy();
    expect(screen.getByText("Asha")).toBeTruthy();
    expect(screen.getByText("Asha took over · 10:42")).toBeTruthy();
    expect(screen.getByText(/Customer asked for a person/)).toBeTruthy();
    expect(screen.getByText(/Asha handed the chat back to the bot/)).toBeTruthy();
    expect(screen.getByText("Sent")).toBeTruthy();
    expect(screen.getByText("Delivered")).toBeTruthy();
    expect(screen.getByText("Read")).toBeTruthy();
    expect(screen.getByText("Today")).toBeTruthy();
  });

  it("shows delivery words, a failure with code and hint, and nothing for imported history", async () => {
    open(conv(), [
      msg({ id: 1, direction: "out", sender: "bot", body: "a", status: "accepted" }),
      msg({
        id: 2,
        direction: "out",
        sender: "bot",
        body: "b",
        status: "failed",
        error: "Re-engagement message",
        error_code: 131047,
        hint: "Use a template.",
      }),
      msg({ id: 3, direction: "out", sender: "bot", body: "old", status: null }),
      msg({ id: 4, direction: "out", sender: "bot", body: "stale", status: "pending", created_at: new Date(Date.now() - 600_000).toISOString() }),
    ]);
    await mount();
    expect(screen.getByText("Accepted by WhatsApp, not delivered yet")).toBeTruthy();
    expect(screen.getByText(/Not delivered: Re-engagement message \(code 131047\)/)).toBeTruthy();
    expect(screen.getByText("Use a template.")).toBeTruthy();
    expect(screen.getByText("Not confirmed - may not have been sent")).toBeTruthy();
    expect(screen.getByText("old")).toBeTruthy();
  });

  it("renders stored files: image inline, voice note and video players, document chip", async () => {
    const media = (over: object) => ({ url: "/api/inbox/media/1", mime: "x/y", filename: null, size: null, status: "stored", ...over });
    open(conv(), [
      msg({ id: 1, kind: "image", body: "My receipt", media: media({ url: "/api/inbox/media/1", filename: "image.jpg" }) }),
      msg({ id: 2, kind: "audio", body: null, media: media({ url: "/api/inbox/media/2", filename: "audio.ogg" }) }),
      msg({ id: 3, kind: "document", body: null, media: media({ url: "/api/inbox/media/3", filename: "Order 12.pdf", size: 48213 }) }),
      msg({ id: 4, kind: "video", body: null, media: media({ url: "/api/inbox/media/4", filename: "video.mp4" }) }),
    ]);
    await mount();
    const img = screen.getByAltText("image.jpg") as HTMLImageElement;
    expect(img.getAttribute("src")).toBe("/api/inbox/media/1");
    expect(screen.getByRole("link", { name: "Open image.jpg full size" }).getAttribute("target")).toBe("_blank");
    expect(screen.getByText("My receipt")).toBeTruthy();
    expect(document.querySelector("audio")?.getAttribute("src")).toBe("/api/inbox/media/2");
    expect(document.querySelector("video")?.getAttribute("src")).toBe("/api/inbox/media/4");
    const doc = screen.getByRole("link", { name: /Order 12\.pdf/ });
    expect(doc.getAttribute("href")).toBe("/api/inbox/media/3");
    expect(doc.hasAttribute("download")).toBe(true);
    expect(screen.getByText("47 KB")).toBeTruthy();
  });

  it("says in words when a file could not be kept", async () => {
    const media = (status: string) => ({ url: "/api/inbox/media/9", mime: "image/jpeg", filename: "a.jpg", size: null, status });
    open(conv(), [
      msg({ id: 1, kind: "image", body: null, media: media("failed") }),
      msg({ id: 2, kind: "video", body: null, media: media("too_large") }),
      msg({ id: 3, kind: "image", body: null, media: media("pending") }),
    ]);
    await mount();
    expect(screen.getByText("Couldn't save this file")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Try again" }).getAttribute("href")).toBe("/api/inbox/media/9");
    expect(screen.getByText("File too large to keep")).toBeTruthy();
    expect(screen.getByText("Loading photo…")).toBeTruthy();
  });

  it("offers a retry for a customer file stuck pending for minutes", async () => {
    open(conv(), [
      msg({ id: 1, kind: "image", body: null, updated_at: "2020-01-01T00:00:00Z", media: { url: "/api/inbox/media/5", mime: "image/jpeg", filename: "a.jpg", size: null, status: "pending" } }),
    ]);
    await mount();
    expect(screen.getByRole("link", { name: "Try again" }).getAttribute("href")).toBe("/api/inbox/media/5");
  });

  it("falls back to the failure line when an image does not load", async () => {
    open(conv(), [msg({ id: 1, kind: "image", body: null, media: { url: "/api/inbox/media/1", mime: "image/jpeg", filename: "a.jpg", size: 1, status: "stored" } })]);
    await mount();
    fireEvent.error(screen.getByAltText("a.jpg"));
    expect(screen.getByText("Couldn't save this file")).toBeTruthy();
  });

  it("keeps a plain label for customer media from before files were kept", async () => {
    open(conv(), [msg({ id: 1, kind: "image", body: null }), msg({ id: 2, kind: "location", body: null })]);
    await mount();
    expect(screen.getByText("[Photo]")).toBeTruthy();
    expect(screen.getByText("File not available")).toBeTruthy();
    expect(screen.getByText("[Location]")).toBeTruthy();
  });

  it("loads earlier messages and merges them above", async () => {
    open(conv(), [msg({ id: 10, body: "newer" })], true);
    vi.mocked(inbox.messages).mockResolvedValue({ messages: [msg({ id: 5, body: "older" })], has_more: false });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Load earlier messages" }));
    await screen.findByText("older");
    expect(inbox.messages).toHaveBeenCalledWith(1, 10);
    expect(screen.queryByRole("button", { name: "Load earlier messages" })).toBeNull();
    const texts = screen.getAllByText(/older|newer/).map((e) => e.textContent);
    expect(texts).toEqual(["older", "newer"]);
  });

  it("merges polled messages into the thread every 3 seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      open();
      vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: conv(), messages: [msg({ id: 2, body: "Fresh one" })], since: "m1" });
      await mount();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      expect(screen.getByText("Fresh one")).toBeTruthy();
      expect(inbox.threadChanges).toHaveBeenCalledWith(1, "m0");
    } finally {
      vi.useRealTimers();
    }
  });

  it("shows Reconnecting... when the poll fails", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      open();
      vi.mocked(inbox.threadChanges).mockRejectedValue(new Error("down"));
      await mount();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(3100);
      });
      expect(screen.getByText("Reconnecting...")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("header, mode bar and window timer", () => {
  it("shows the bot mode bar and takes over with the button", async () => {
    open();
    vi.mocked(inbox.takeover).mockResolvedValue({
      conversation: conv({ mode: "human", mode_changed_by_name: "Mina", mode_changed_at: todayAt(10, 42) }),
      changed: true,
    });
    await mount();
    expect(screen.getByText("The bot is replying")).toBeTruthy();
    expect(screen.getByText("+919876543210 · shop.example · 15550001111")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Take over" }));
    await screen.findByText("A person is replying - taken over by Mina, 10:42");
    expect(inbox.takeover).toHaveBeenCalledWith(1, "button");
    expect(onConversation).toHaveBeenCalled();
  });

  it("hands back to the bot from human mode", async () => {
    open(conv({ mode: "human", mode_changed_by_name: "Asha", mode_changed_at: todayAt(9, 5) }));
    vi.mocked(inbox.handback).mockResolvedValue({ conversation: conv(), changed: true, bot_replied: false });
    await mount();
    expect(screen.getByText("A person is replying - taken over by Asha, 09:05")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Hand back to bot" }));
    await screen.findByText("The bot is replying");
  });

  it("says 'Handing back…' while the bot answers a waiting message", async () => {
    open(conv({ mode: "human", mode_changed_by_name: "Asha", mode_changed_at: todayAt(9, 5) }));
    let finish: (value: Awaited<ReturnType<typeof inbox.handback>>) => void = () => {};
    vi.mocked(inbox.handback).mockReturnValue(new Promise((resolve) => (finish = resolve)));
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Hand back to bot" }));
    const pending = await screen.findByRole("button", { name: "Handing back…" });
    expect((pending as HTMLButtonElement).disabled).toBe(true);
    await act(async () => finish({ conversation: conv(), changed: true, bot_replied: true }));
    await screen.findByText("The bot is replying");
  });

  it("shows the window timer for open, closing, closed and never-wrote", async () => {
    open(conv({ last_inbound_at: new Date(Date.now() - 20.5 * 3600_000).toISOString() }));
    await mount();
    expect(screen.getByText(/Reply window: 3 h \d+ min left/)).toBeTruthy();
    cleanup();
    open(conv({ last_inbound_at: new Date(Date.now() - (23.5 * 3600_000)).toISOString() }));
    await mount();
    expect(screen.getByText(/Reply window: \d+ min left/).getAttribute("data-window")).toBe("closing");
    cleanup();
    open(conv({ last_inbound_at: new Date(Date.now() - 26 * 3600_000).toISOString() }));
    await mount();
    expect(screen.getByText("Reply window closed 2 h ago")).toBeTruthy();
    cleanup();
    open(conv({ last_inbound_at: null }));
    await mount();
    expect(screen.getByText("No message from the customer yet")).toBeTruthy();
  });

  it("updates the window timer every 30 seconds", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const c = conv({ last_inbound_at: new Date(Date.now() - 24 * 3600_000 + 125_000).toISOString() });
      open(c);
      vi.mocked(inbox.threadChanges).mockResolvedValue({ conversation: c, messages: [], since: "m1" });
      await mount();
      expect(screen.getByText("Reply window: 3 min left")).toBeTruthy();
      await act(async () => {
        await vi.advanceTimersByTimeAsync(31_000);
      });
      expect(screen.getByText("Reply window: 2 min left")).toBeTruthy();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("composer", () => {
  it("takes over once on the first keystroke in bot mode and shows the notice", async () => {
    open();
    let resolve: (v: { conversation: ReturnType<typeof conv>; changed: boolean }) => void = () => undefined;
    vi.mocked(inbox.takeover).mockReturnValue(new Promise((r) => (resolve = r)));
    await mount();
    fireEvent.change(box(), { target: { value: "H" } });
    fireEvent.change(box(), { target: { value: "He" } });
    resolve({ conversation: conv({ mode: "human", mode_changed_by_name: "Mina" }), changed: true });
    await screen.findByText("You took over. The bot is paused until you hand back.");
    fireEvent.change(box(), { target: { value: "Hey" } });
    expect(inbox.takeover).toHaveBeenCalledTimes(1);
    expect(inbox.takeover).toHaveBeenCalledWith(1, "typing");
    expect(screen.getByText("A person is replying - taken over by Mina")).toBeTruthy();
  });

  it("does not take over when already in human mode", async () => {
    open(conv({ mode: "human", mode_changed_by_name: "Mina" }));
    await mount();
    fireEvent.change(box(), { target: { value: "Hey" } });
    expect(inbox.takeover).not.toHaveBeenCalled();
  });

  it("sends with Enter on desktop, shows Sending... at once, then the confirmed message", async () => {
    open(conv({ mode: "human" }));
    let resolve: (v: { message: ReturnType<typeof msg>; conversation: ReturnType<typeof conv> }) => void = () => undefined;
    vi.mocked(inbox.send).mockReturnValue(new Promise((r) => (resolve = r)));
    await mount();
    fireEvent.change(box(), { target: { value: "On my way" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect(await screen.findByText("Sending...")).toBeTruthy();
    expect(screen.getByText("On my way")).toBeTruthy();
    expect(box().value).toBe("");
    expect(inbox.send).toHaveBeenCalledWith(1, "On my way");
    resolve({
      message: msg({ id: 20, direction: "out", sender: "human", sender_user_id: 7, sender_name: "Mina", body: "On my way", status: "accepted" }),
      conversation: conv({ mode: "human" }),
    });
    await screen.findByText("Accepted by WhatsApp, not delivered yet");
    expect(screen.getAllByText("On my way")).toHaveLength(1);
    expect(screen.queryByText("Sending...")).toBeNull();
  });

  it("does not send on Shift+Enter, and the Send button works", async () => {
    open(conv({ mode: "human" }));
    vi.mocked(inbox.send).mockResolvedValue({ message: msg({ id: 21, direction: "out", sender: "human", body: "x", status: "sent" }), conversation: conv({ mode: "human" }) });
    await mount();
    fireEvent.change(box(), { target: { value: "x" } });
    fireEvent.keyDown(box(), { key: "Enter", shiftKey: true });
    expect(inbox.send).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(inbox.send).toHaveBeenCalledTimes(1));
  });

  it("keeps Enter as a new line on a phone", async () => {
    const original = window.matchMedia;
    window.matchMedia = (() => ({ matches: false })) as unknown as typeof window.matchMedia;
    try {
      open(conv({ mode: "human" }));
      await mount();
      fireEvent.change(box(), { target: { value: "line" } });
      fireEvent.keyDown(box(), { key: "Enter" });
      expect(inbox.send).not.toHaveBeenCalled();
    } finally {
      window.matchMedia = original;
    }
  });

  it("shows the server message above the composer and puts the text back when a send fails", async () => {
    open(conv({ mode: "human" }));
    vi.mocked(inbox.send).mockRejectedValue(new ApiError(502, "WhatsApp is not reachable"));
    await mount();
    fireEvent.change(box(), { target: { value: "retry me" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toBe("WhatsApp is not reachable");
    await waitFor(() => expect(box().value).toBe("retry me"));
    expect(screen.queryByText("Sending...")).toBeNull();
  });

  it("switches to the closed-window panel when the server says window_closed", async () => {
    open(conv({ mode: "human" }));
    vi.mocked(inbox.send).mockRejectedValue(new ApiError(409, "The reply window is closed.", "window_closed"));
    await mount();
    fireEvent.change(box(), { target: { value: "late" } });
    fireEvent.keyDown(box(), { key: "Enter" });
    expect((await screen.findByRole("alert")).textContent).toBe("The reply window is closed.");
    expect(await screen.findByText("The 24-hour reply window is closed. WhatsApp only allows an approved template now.")).toBeTruthy();
  });

  const closedChat = () => open(conv({ last_inbound_at: new Date(Date.now() - 30 * 3600_000).toISOString() }));
  const template = {
    name: "promo",
    language: "en",
    status: "APPROVED",
    category: "MARKETING",
    header: "",
    body: "Hi {{1}}",
    footer: "",
    header_params: 0,
    body_params: 1,
    sendable: true,
    problem: null,
  };

  it("replaces the text box with the closed-window panel and a template button", async () => {
    closedChat();
    await mount();
    expect(screen.getByText("The 24-hour reply window is closed. WhatsApp only allows an approved template now.")).toBeTruthy();
    expect(screen.queryByPlaceholderText("Write a reply")).toBeNull();
    expect(screen.queryByRole("button", { name: /coming next/ })).toBeNull();
    expect((screen.getByRole("button", { name: "Choose a template" }) as HTMLButtonElement).disabled).toBe(false);
  });

  it("sends a template from the closed-window panel and shows the message", async () => {
    closedChat();
    vi.mocked(whatsapp.templates).mockResolvedValue({ templates: [template] });
    vi.mocked(inbox.sendTemplate).mockResolvedValue({
      message: msg({ id: 20, direction: "out", sender: "human", kind: "template", template_name: "promo", body: "Hi Ann", status: "accepted" }),
      conversation: conv({ mode: "human" }),
    });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Choose a template" }));
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    expect(screen.getByRole("note").textContent).toContain("Marketing template");
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "Ann" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    expect(await screen.findByText("Template: promo")).toBeTruthy();
    expect(inbox.sendTemplate).toHaveBeenCalledWith(1, { template: "promo", language: "en", header_params: [], body_params: ["Ann"] });
  });

  it("shows Meta's refusal and its hint in plain words when the template fails", async () => {
    closedChat();
    vi.mocked(whatsapp.templates).mockResolvedValue({ templates: [template] });
    vi.mocked(inbox.sendTemplate).mockResolvedValue({
      message: msg({
        id: 21,
        direction: "out",
        sender: "human",
        kind: "template",
        template_name: "promo",
        status: "failed",
        error: "Message undeliverable",
        error_code: 131049,
        hint: "Meta did not deliver this marketing message.",
      }),
      conversation: conv({ mode: "human" }),
    });
    await mount();
    fireEvent.click(screen.getByRole("button", { name: "Choose a template" }));
    fireEvent.click(await screen.findByRole("button", { name: /promo/ }));
    fireEvent.change(screen.getByLabelText("Body value 1"), { target: { value: "Ann" } });
    fireEvent.click(screen.getByRole("button", { name: "Send template" }));
    const alerts = await screen.findAllByText("Not delivered: Message undeliverable (code 131049)");
    expect(alerts.length).toBeGreaterThan(0);
    expect(screen.getAllByText("Meta did not deliver this marketing message.").length).toBeGreaterThan(0);
  });

  describe("attaching a file", () => {
    const attach = (file: File) => fireEvent.change(screen.getByTestId("attach-input"), { target: { files: [file] } });
    const pdf = (size = 2048, name = "Invoice.pdf") => {
      const f = new File(["x"], name, { type: "application/pdf" });
      Object.defineProperty(f, "size", { value: size });
      return f;
    };

    it("offers an enabled attach button", async () => {
      open();
      await mount();
      expect((screen.getByRole("button", { name: "Attach an image or file" }) as HTMLButtonElement).disabled).toBe(false);
      expect(screen.queryByText(/coming soon/)).toBeNull();
    });

    it("previews the file, sends it with the caption and clears the preview", async () => {
      open();
      vi.mocked(inbox.sendMedia).mockResolvedValue({
        message: msg({ id: 50, direction: "out", sender: "human", kind: "document", body: "Here you go", status: "accepted",
          media: { url: "/api/inbox/media/50", mime: "application/pdf", filename: "Invoice.pdf", size: 2048, status: "stored" } }),
        conversation: conv({ mode: "human" }),
      });
      await mount();
      const file = pdf();
      attach(file);
      expect(screen.getByText("Invoice.pdf")).toBeTruthy();
      expect(screen.getByText("2 KB")).toBeTruthy();
      fireEvent.change(screen.getByLabelText("Caption (optional)"), { target: { value: "Here you go" } });
      fireEvent.click(screen.getByRole("button", { name: "Send file" }));
      await waitFor(() => expect(inbox.sendMedia).toHaveBeenCalledWith(1, file, "Here you go"));
      await screen.findByText("Here you go");
      await waitFor(() => expect(screen.queryByTestId("attachment-preview")).toBeNull());
      expect(screen.getByPlaceholderText("Write a reply")).toBeTruthy();
    });

    it("refuses a .zip and a file over 16 MB before anything is sent", async () => {
      open();
      await mount();
      attach(new File(["x"], "archive.zip"));
      expect(screen.getByRole("alert").textContent).toBe("This file type can't be sent on WhatsApp.");
      expect(screen.queryByTestId("attachment-preview")).toBeNull();
      attach(pdf(20 * 1024 * 1024, "big.pdf"));
      expect(screen.getByRole("alert").textContent).toBe("That file is too large. The limit is 16 MB.");
      expect(inbox.sendMedia).not.toHaveBeenCalled();
    });

    it("keeps the file attached and shows the error when the server refuses", async () => {
      open();
      vi.mocked(inbox.sendMedia).mockRejectedValue(new ApiError(502, "Couldn't save the file, so nothing was sent. Try again in a moment.", "storage_unavailable"));
      await mount();
      attach(pdf());
      fireEvent.click(screen.getByRole("button", { name: "Send file" }));
      await screen.findByText(/nothing was sent/);
      expect(screen.getByTestId("attachment-preview")).toBeTruthy();
    });

    it("can remove the attachment", async () => {
      open();
      await mount();
      attach(pdf());
      fireEvent.click(screen.getByRole("button", { name: "Remove" }));
      expect(screen.queryByTestId("attachment-preview")).toBeNull();
    });
  });
});
