import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useChat } from "./useChat";

vi.mock("@/lib/api", () => ({ fetchHistory: vi.fn(), fetchUpdates: vi.fn(), sendChat: vi.fn() }));
import { fetchHistory, fetchUpdates, sendChat, type UpdatesResult } from "@/lib/api";

const ORIGIN = "https://example.com";

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  vi.spyOn(console, "error").mockImplementation(() => {});
  vi.mocked(fetchHistory).mockResolvedValue({ ok: true, status: 200, history: [], lastId: 0 });
  vi.mocked(fetchUpdates).mockResolvedValue(updates());
});

function updates(over: Partial<UpdatesResult> = {}): UpdatesResult {
  return { ok: true, status: 200, active: true, mode: "bot", agent: null, messages: [], more: false, lastId: 0, ...over };
}

async function ready(host = ORIGIN) {
  const hook = renderHook(() => useChat(host));
  await waitFor(() => expect(hook.result.current.isBotProcessing).toBe(false));
  return hook;
}

describe("useChat", () => {
  it("loads the history for the session, passing the host website as origin", async () => {
    vi.mocked(fetchHistory).mockResolvedValue({
      ok: true,
      status: 200,
      history: [
        { type: "human", content: "hi" },
        { type: "ai", content: "hello" },
      ],
      lastId: 0,
    });
    const { result } = await ready();
    expect(fetchHistory).toHaveBeenCalledWith(expect.stringMatching(/^[0-9a-f-]{36}$/), ORIGIN);
    expect(result.current.messages).toEqual([
      { sender: "You", text: "hi" },
      { sender: "Bot", text: "hello" },
    ]);
  });

  it("sends a message to /chat with the same session and origin, and shows the reply", async () => {
    vi.mocked(sendChat).mockResolvedValue({ success: true, response: "Hi there", status: 200 });
    const { result } = await ready();

    await act(() => result.current.sendMessageDirect("  hello  "));

    const [input, session, origin] = vi.mocked(sendChat).mock.calls[0];
    expect([input, origin]).toEqual(["hello", ORIGIN]);
    expect(vi.mocked(fetchHistory).mock.calls[0][0]).toBe(session);
    expect(result.current.messages).toEqual([
      { sender: "You", text: "hello" },
      { sender: "Bot", text: "Hi there" },
    ]);
  });

  it("shows the API's error text when the reply is not successful", async () => {
    vi.mocked(sendChat).mockResolvedValue({ success: false, error: "Sorry", status: 500 });
    const { result } = await ready();
    await act(() => result.current.sendMessageDirect("hello"));
    expect(result.current.messages.at(-1)).toEqual({ sender: "Error", text: "Sorry" });
  });

  it("shows a network error when the request fails", async () => {
    vi.mocked(sendChat).mockRejectedValue(new TypeError("fetch failed"));
    const { result } = await ready();
    await act(() => result.current.sendMessageDirect("hello"));
    expect(result.current.messages.at(-1)).toEqual({ sender: "Error", text: "Network or server issue." });
    expect(result.current.isBotProcessing).toBe(false);
  });

  it("shows a timeout message when the request is aborted", async () => {
    const abort = Object.assign(new Error("aborted"), { name: "AbortError" });
    vi.mocked(sendChat).mockRejectedValue(abort);
    const { result } = await ready();
    await act(() => result.current.sendMessageDirect("hello"));
    expect(result.current.messages.at(-1)).toEqual({ sender: "Error", text: "Request timed out. Please try again." });
  });

  it("ignores empty messages", async () => {
    const { result } = await ready();
    await act(() => result.current.sendMessageDirect("   "));
    expect(sendChat).not.toHaveBeenCalled();
  });

  it("still works when the history cannot be loaded", async () => {
    vi.mocked(fetchHistory).mockRejectedValue(new Error("down"));
    const { result } = await ready();
    expect(result.current.messages).toEqual([]);
  });

  it("tells the parent page about the first message once per session", async () => {
    vi.mocked(sendChat).mockResolvedValue({ success: true, response: "ok", status: 200 });
    const post = vi.spyOn(window.parent, "postMessage").mockImplementation(() => {});
    const { result } = await ready();
    await act(() => result.current.sendMessageDirect("one"));
    await act(() => result.current.sendMessageDirect("two"));
    // jsdom's window.parent is the window itself, so nothing is posted; the flag is still set once.
    expect(post).not.toHaveBeenCalled();
    expect(Object.keys(localStorage).filter((k) => k.startsWith("chat_first_sent_"))).toHaveLength(1);
  });
});


describe("useChat: a team member's replies", () => {
  const tick = (ms: number) =>
    act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  const setHidden = (hidden: boolean) => {
    Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event("visibilitychange"));
  };
  async function readyFake(open = true) {
    const hook = renderHook(({ on }) => useChat(ORIGIN, on), { initialProps: { on: open } });
    await tick(0);
    expect(hook.result.current.isBotProcessing).toBe(false);
    return hook;
  }

  beforeEach(() => {
    vi.useFakeTimers();
    Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  });
  afterEach(() => {
    cleanup();
    vi.useRealTimers();
  });

  it("polls every 3 seconds from the history's cursor and shows the team member's reply with their name", async () => {
    vi.mocked(fetchHistory).mockResolvedValue({ ok: true, status: 200, history: [], lastId: 41 });
    vi.mocked(fetchUpdates).mockResolvedValue(
      updates({
        mode: "human",
        agent: "Asha",
        lastId: 42,
        messages: [{ id: 42, sender: "team", name: "Asha", content: "Hi, Asha here", created_at: "2026-12-28T10:00:00Z" }],
      }),
    );
    const { result } = await readyFake();
    expect(fetchUpdates).not.toHaveBeenCalled();
    await tick(3000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
    expect(vi.mocked(fetchUpdates).mock.calls[0].slice(1, 3)).toEqual([ORIGIN, 41]);
    expect(result.current.messages).toEqual([{ sender: "Team", text: "Hi, Asha here", name: "Asha", id: 42 }]);
    expect(result.current.handler).toEqual({ human: true, agent: "Asha" });
    await tick(3000); // the next poll starts after the newest message
    expect(vi.mocked(fetchUpdates).mock.calls[1][2]).toBe(42);
    expect(result.current.messages).toHaveLength(1); // the same message is not shown twice
  });

  it("shows team messages from the history with the name", async () => {
    vi.mocked(fetchHistory).mockResolvedValue({
      ok: true,
      status: 200,
      history: [
        { type: "human", content: "hi" },
        { type: "ai", content: "Hello from the team", sender: "team", name: "Asha" },
      ],
      lastId: 3,
    });
    const { result } = await readyFake();
    expect(result.current.messages).toEqual([
      { sender: "You", text: "hi" },
      { sender: "Team", text: "Hello from the team", name: "Asha" },
    ]);
  });

  it("does not poll while the widget is closed, and starts when it opens", async () => {
    const { rerender } = await readyFake(false);
    await tick(10_000);
    expect(fetchUpdates).not.toHaveBeenCalled();
    rerender({ on: true });
    await tick(3000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
    rerender({ on: false });
    await tick(10_000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
  });

  it("does not poll while the tab is hidden and asks again at once when it is visible", async () => {
    await readyFake();
    setHidden(true);
    await tick(10_000);
    expect(fetchUpdates).not.toHaveBeenCalled();
    setHidden(false);
    await tick(0);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
  });

  it("stops when the session has no conversation, and starts again after the visitor writes", async () => {
    vi.mocked(fetchUpdates).mockResolvedValue(updates({ active: false }));
    vi.mocked(sendChat).mockResolvedValue({ success: true, response: "Hi", message_id: 5, status: 200 });
    const { result } = await readyFake();
    await tick(3000);
    await tick(30_000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
    vi.mocked(fetchUpdates).mockResolvedValue(updates());
    await act(() => result.current.sendMessageDirect("hello"));
    await tick(3000);
    expect(fetchUpdates).toHaveBeenCalledTimes(2);
  });

  it("backs off after a server error and stops on a client error", async () => {
    vi.mocked(fetchUpdates).mockResolvedValue(updates({ ok: false, status: 503 }));
    await readyFake();
    await tick(3000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
    await tick(3000); // the wait doubled: nothing yet
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
    await tick(3000);
    expect(fetchUpdates).toHaveBeenCalledTimes(2);

    cleanup();
    vi.mocked(fetchUpdates).mockReset().mockResolvedValue(updates({ ok: false, status: 400 }));
    await readyFake();
    await tick(3000);
    await tick(60_000);
    expect(fetchUpdates).toHaveBeenCalledTimes(1);
  });

  it("does not poll while a message is being sent", async () => {
    let finish: (v: Awaited<ReturnType<typeof sendChat>>) => void = () => {};
    vi.mocked(sendChat).mockReturnValue(new Promise((resolve) => (finish = resolve)));
    const { result } = await readyFake();
    act(() => void result.current.sendMessageDirect("hello"));
    await tick(10_000);
    expect(fetchUpdates).not.toHaveBeenCalled();
    await act(async () => finish({ success: true, response: "Hi", status: 200 }));
  });

  it("shows no bot reply when a person has the chat, and the reply appears once even if a poll got it first", async () => {
    vi.mocked(sendChat).mockResolvedValueOnce({ success: true, response: null, human: true, status: 200 });
    const { result } = await readyFake();
    await act(() => result.current.sendMessageDirect("anyone there?"));
    expect(result.current.messages).toEqual([{ sender: "You", text: "anyone there?" }]);
    expect(result.current.handler.human).toBe(true);

    // a bot reply whose id a poll already delivered is not added again
    vi.mocked(fetchUpdates).mockResolvedValueOnce(
      updates({ lastId: 9, messages: [{ id: 9, sender: "bot", name: null, content: "Back with the bot", created_at: "x" }] }),
    );
    await tick(3000);
    expect(result.current.messages.at(-1)).toEqual({ sender: "Bot", text: "Back with the bot", id: 9 });
    vi.mocked(sendChat).mockResolvedValueOnce({ success: true, response: "Back with the bot", message_id: 9, status: 200 });
    await act(() => result.current.sendMessageDirect("thanks"));
    expect(result.current.messages.filter((m) => m.text === "Back with the bot")).toHaveLength(1);
    expect(result.current.handler.human).toBe(false);
  });
});
