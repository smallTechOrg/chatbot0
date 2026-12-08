"use client";
// Calls `callback` every `intervalMs` while the tab is visible. Paused while the tab is hidden and run at once when
// it becomes visible again; never two calls at the same time; after an error the wait doubles up to 30 s and
// returns to `intervalMs` after the next success. It does not call on mount (the caller loads the first page itself).
import { useEffect, useRef } from "react";

export const MAX_BACKOFF_MS = 30_000;

/** Wait before the next poll after `failures` errors in a row. */
export function pollDelay(intervalMs: number, failures: number): number {
  if (failures <= 0) return intervalMs;
  return Math.max(intervalMs, Math.min(intervalMs * 2 ** failures, MAX_BACKOFF_MS));
}

export function usePoll(callback: () => Promise<unknown> | unknown, intervalMs: number, enabled = true): void {
  const callbackRef = useRef(callback);
  useEffect(() => {
    callbackRef.current = callback;
  });

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let running = false;
    let failures = 0;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const hidden = () => typeof document !== "undefined" && document.hidden;
    const clear = () => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    };
    const schedule = () => {
      clear();
      if (cancelled || hidden()) return;
      timer = setTimeout(run, pollDelay(intervalMs, failures));
    };
    async function run() {
      clear();
      if (cancelled || running || hidden()) return;
      running = true;
      try {
        await callbackRef.current();
        failures = 0;
      } catch {
        failures += 1;
      } finally {
        running = false;
      }
      schedule();
    }
    const onVisibility = () => {
      if (hidden()) clear();
      else if (!running) void run();
    };

    document.addEventListener("visibilitychange", onVisibility);
    schedule();
    return () => {
      cancelled = true;
      clear();
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [intervalMs, enabled]);
}
