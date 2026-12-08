import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { pollDelay, usePoll } from "./usePoll";

function setHidden(hidden: boolean) {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  document.dispatchEvent(new Event("visibilitychange"));
}

beforeEach(() => {
  vi.useFakeTimers();
  Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
});
afterEach(() => {
  vi.useRealTimers();
});

const tick = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms); });

describe("pollDelay", () => {
  it("is the interval without errors and doubles up to 30 s", () => {
    expect(pollDelay(4000, 0)).toBe(4000);
    expect(pollDelay(4000, 1)).toBe(8000);
    expect(pollDelay(4000, 2)).toBe(16000);
    expect(pollDelay(4000, 3)).toBe(30000);
    expect(pollDelay(4000, 20)).toBe(30000);
  });
  it("never goes below an interval that is already longer than the cap", () => {
    expect(pollDelay(45000, 3)).toBe(45000);
  });
});

describe("usePoll", () => {
  it("calls on every interval and not on mount", async () => {
    const cb = vi.fn().mockResolvedValue(undefined);
    renderHook(() => usePoll(cb, 1000));
    expect(cb).not.toHaveBeenCalled();
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(1);
    await tick(3000);
    expect(cb).toHaveBeenCalledTimes(4);
  });

  it("does nothing while disabled and starts when enabled", async () => {
    const cb = vi.fn().mockResolvedValue(undefined);
    const { rerender } = renderHook(({ on }) => usePoll(cb, 1000, on), { initialProps: { on: false } });
    await tick(5000);
    expect(cb).not.toHaveBeenCalled();
    rerender({ on: true });
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(1);
    rerender({ on: false });
    await tick(5000);
    expect(cb).toHaveBeenCalledTimes(1);
  });

  it("pauses while the tab is hidden and runs at once when it is visible again", async () => {
    const cb = vi.fn().mockResolvedValue(undefined);
    renderHook(() => usePoll(cb, 1000));
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(1);
    act(() => setHidden(true));
    await tick(10_000);
    expect(cb).toHaveBeenCalledTimes(1);
    await act(async () => setHidden(false));
    expect(cb).toHaveBeenCalledTimes(2);
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(3);
  });

  it("does not poll when it was hidden while a call was in flight", async () => {
    let finish: () => void = () => {};
    const cb = vi.fn(() => new Promise<void>((resolve) => { finish = resolve; }));
    renderHook(() => usePoll(cb, 1000));
    await tick(1000);
    expect(cb).toHaveBeenCalledTimes(1);
    act(() => setHidden(true));
    await act(async () => finish());
    await tick(10_000);
    expect(cb).toHaveBeenCalledTimes(1);
  });

  it("backs off on errors toward 30 s and resets after a success", async () => {
    const cb = vi.fn().mockRejectedValue(new Error("down"));
    renderHook(() => usePoll(cb, 4000));
    await tick(4000); // call 1 fails, next in 8 s
    expect(cb).toHaveBeenCalledTimes(1);
    await tick(7999);
    expect(cb).toHaveBeenCalledTimes(1);
    await tick(1); // call 2 fails, next in 16 s
    expect(cb).toHaveBeenCalledTimes(2);
    await tick(16000); // call 3 fails, next in 30 s (capped)
    expect(cb).toHaveBeenCalledTimes(3);
    await tick(29999);
    expect(cb).toHaveBeenCalledTimes(3);
    await tick(1);
    expect(cb).toHaveBeenCalledTimes(4);
    cb.mockResolvedValue(undefined);
    await tick(30000); // call 5 succeeds
    expect(cb).toHaveBeenCalledTimes(5);
    await tick(4000); // back to the normal interval
    expect(cb).toHaveBeenCalledTimes(6);
  });

  it("also backs off when the callback throws synchronously", async () => {
    const cb = vi.fn(() => { throw new Error("sync"); });
    renderHook(() => usePoll(cb, 1000));
    await tick(1000);
    await tick(1999);
    expect(cb).toHaveBeenCalledTimes(1);
    await tick(1);
    expect(cb).toHaveBeenCalledTimes(2);
  });

  it("never overlaps calls", async () => {
    let active = 0;
    let max = 0;
    const cb = vi.fn(async () => {
      active += 1;
      max = Math.max(max, active);
      await new Promise((r) => setTimeout(r, 3500));
      active -= 1;
    });
    renderHook(() => usePoll(cb, 1000));
    await tick(1000);
    // visibility changes while a call is running must not start a second one
    await act(async () => setHidden(false));
    await tick(10_000);
    expect(max).toBe(1);
    expect(cb.mock.calls.length).toBeGreaterThan(1);
  });

  it("stops on unmount, even with a call in flight", async () => {
    let finish: () => void = () => {};
    const cb = vi.fn(() => new Promise<void>((resolve) => { finish = resolve; }));
    const { unmount } = renderHook(() => usePoll(cb, 1000));
    await tick(1000);
    unmount();
    await act(async () => finish());
    await tick(10_000);
    expect(cb).toHaveBeenCalledTimes(1);
    act(() => setHidden(true));
    await act(async () => setHidden(false));
    expect(cb).toHaveBeenCalledTimes(1);
  });

  it("uses the latest callback without restarting the timer", async () => {
    const first = vi.fn().mockResolvedValue(undefined);
    const second = vi.fn().mockResolvedValue(undefined);
    const { rerender } = renderHook(({ cb }) => usePoll(cb, 1000), { initialProps: { cb: first } });
    await tick(500);
    rerender({ cb: second });
    await tick(500);
    expect(first).not.toHaveBeenCalled();
    expect(second).toHaveBeenCalledTimes(1);
  });
});
