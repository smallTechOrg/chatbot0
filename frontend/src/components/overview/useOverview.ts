"use client";
// The Overview page's data: the list (first page, "load more", a quiet refresh every 30 s that merges by session_id),
// the stats, the selection, and the changes (optimistic: the card leaves at once, an Undo toast lasts 5 s).
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePoll } from "@/hooks/usePoll";
import { ApiError, enquiries as api, type Enquiry, type EnquiryState, type EnquiryTab, type OverviewStats } from "@/lib/api";
import { DEFAULT_FILTERS, mergeFirstPage, shiftCounts, STATE_BULK, toQuery, without, type OverviewFilters } from "@/lib/enquiries";
import type { StateTarget } from "./EnquiryCard";

export const OVERVIEW_POLL_MS = 30_000;
export const UNDO_MS = 5_000;
export const LEAVE_MS = 200;

export interface Toast {
  id: number;
  text: string;
  tone: "info" | "error";
  undo?: () => void;
}

function reducedMotion(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function messageOf(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** The value after it stopped changing for `ms`. */
function useDebounced<T>(value: T, ms: number): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), ms);
    return () => clearTimeout(timer);
  }, [value, ms]);
  return debounced;
}

/** Where a card goes when it takes `target`: the tab it lands in (null: it leaves every tab). */
function landing(target: StateTarget | "delete"): EnquiryTab | null {
  if (target === "delete") return null;
  if (target === "enquiry") return "open";
  return target;
}

const TARGET_TEXT: Record<StateTarget | "delete", string> = {
  open: "reopened",
  closed: "closed",
  archived: "archived",
  not: "marked as not an enquiry",
  enquiry: "marked as an enquiry",
  delete: "deleted",
};

export function useOverview() {
  const [filters, setFilters] = useState<OverviewFilters>(DEFAULT_FILTERS);
  const q = useDebounced(filters.q, 300);
  const applied = useMemo(() => ({ ...filters, q }), [filters, q]);
  const key = JSON.stringify(applied);

  const [items, setItems] = useState<Enquiry[] | null>(null);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [stats, setStats] = useState<OverviewStats | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const [selected, setSelected] = useState<ReadonlySet<string>>(new Set());
  const [leaving, setLeaving] = useState<ReadonlySet<string>>(new Set());
  const [toast, setToast] = useState<Toast | null>(null);

  const appliedRef = useRef(applied);
  const generation = useRef(0);
  const hidden = useRef(new Set<string>());
  const toastTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const itemsRef = useRef<Enquiry[] | null>(null);
  useEffect(() => {
    appliedRef.current = applied;
    itemsRef.current = items;
  });

  const showToast = useCallback((text: string, tone: Toast["tone"] = "info", undo?: () => void) => {
    if (toastTimer.current) clearTimeout(toastTimer.current);
    const id = Date.now() + Math.random();
    setToast({ id, text, tone, undo });
    toastTimer.current = setTimeout(() => setToast((t) => (t?.id === id ? null : t)), tone === "error" ? 8000 : UNDO_MS);
  }, []);
  const dismissToast = useCallback(() => {
    if (toastTimer.current) clearTimeout(toastTimer.current);
    setToast(null);
  }, []);
  useEffect(() => () => void (toastTimer.current && clearTimeout(toastTimer.current)), []);

  /** Load the first page and the stats. `quiet`: a refresh that merges into what is on screen and shows no errors. */
  const load = useCallback(async (quiet: boolean) => {
    const mine = ++generation.current;
    const filtersNow = appliedRef.current;
    if (!quiet) {
      setItems(null);
      setError(null);
    }
    try {
      const [page, overall] = await Promise.all([api.list(toQuery(filtersNow, Date.now())), api.stats()]);
      if (mine !== generation.current) return;
      const fresh = page.enquiries.filter((e) => !hidden.current.has(e.session_id));
      setItems((current) => (quiet && current ? mergeFirstPage(current, fresh, page.next_cursor !== null) : fresh));
      if (!quiet || !itemsRef.current) setNextCursor(page.next_cursor);
      else setNextCursor((cursor) => (page.next_cursor === null ? null : (cursor ?? page.next_cursor)));
      setStats(overall);
      setNow(Date.now());
      setError(null);
    } catch (err) {
      if (mine !== generation.current || quiet) return;
      setError(messageOf(err, "Could not load your enquiries."));
    }
  }, []);

  useEffect(() => {
    setSelected(new Set());
    void load(false);
  }, [key, load]);

  usePoll(() => load(true), OVERVIEW_POLL_MS);

  const loadMore = useCallback(async () => {
    if (!nextCursor || loadingMore) return;
    setLoadingMore(true);
    try {
      const page = await api.list(toQuery(appliedRef.current, Date.now(), nextCursor));
      setItems((current) => {
        const have = new Set((current ?? []).map((e) => e.session_id));
        return [...(current ?? []), ...page.enquiries.filter((e) => !have.has(e.session_id) && !hidden.current.has(e.session_id))];
      });
      setNextCursor(page.next_cursor);
    } catch (err) {
      showToast(messageOf(err, "Could not load more."), "error");
    } finally {
      setLoadingMore(false);
    }
  }, [nextCursor, loadingMore, showToast]);

  // ---------------------------------------------------------------- selection
  const toggleSelect = useCallback((id: string) => {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }, []);
  const selectAll = useCallback((on: boolean) => setSelected(on && itemsRef.current ? new Set(itemsRef.current.map((e) => e.session_id)) : new Set()), []);
  const clearSelection = useCallback(() => setSelected(new Set()), []);

  // ---------------------------------------------------------------- changes
  /** Take the cards off the page (with the leaving animation) and keep the tab counts honest. */
  const takeOff = useCallback(async (ids: string[], target: StateTarget | "delete", from: EnquiryTab) => {
    for (const id of ids) hidden.current.add(id);
    setLeaving((current) => new Set([...current, ...ids]));
    await sleep(reducedMotion() ? 0 : LEAVE_MS);
    const gone = new Set(ids);
    setItems((current) => (current ? without(current, gone) : current));
    setSelected((current) => new Set([...current].filter((id) => !gone.has(id))));
    setLeaving((current) => new Set([...current].filter((id) => !gone.has(id))));
    setStats((current) => (current ? { ...current, counts: shiftCounts(current.counts, from, landing(target), ids.length) } : current));
  }, []);

  const settle = useCallback(
    async (ids: string[]) => {
      for (const id of ids) hidden.current.delete(id);
      await load(true);
    },
    [load],
  );

  /** Send one change for these cards. Returns whether it worked. */
  const send = useCallback(async (cards: Enquiry[], target: StateTarget | "delete"): Promise<void> => {
    const ids = cards.map((c) => c.session_id);
    if (target === "not") await api.bulk(ids, "not_enquiry");
    else if (target === "delete") await api.bulk(ids, "delete");
    else if (target === "enquiry") await Promise.all(ids.map((id) => api.update(id, { is_enquiry: true })));
    else await api.bulk(ids, STATE_BULK[target]);
  }, []);

  /** Undo: put the cards back where they were. */
  const restore = useCallback(
    async (cards: Enquiry[], target: StateTarget | "delete") => {
      dismissToast();
      for (const card of cards) hidden.current.delete(card.session_id);
      try {
        if (target === "not") await Promise.all(cards.map((c) => api.update(c.session_id, { is_enquiry: true })));
        else if (target === "enquiry") await Promise.all(cards.map((c) => api.update(c.session_id, { is_enquiry: false })));
        else {
          const byState = new Map<EnquiryState, string[]>();
          for (const card of cards) byState.set(card.state, [...(byState.get(card.state) ?? []), card.session_id]);
          for (const [state, ids] of byState) await api.bulk(ids, STATE_BULK[state]);
        }
      } catch (err) {
        showToast(messageOf(err, "Could not undo."), "error");
      }
      await load(true);
    },
    [dismissToast, load, showToast],
  );

  const change = useCallback(
    async (cards: Enquiry[], target: StateTarget | "delete") => {
      if (cards.length === 0) return;
      const ids = cards.map((c) => c.session_id);
      const from = appliedRef.current.tab;
      const many = cards.length > 1;
      const subject = many ? `${cards.length} enquiries` : "Enquiry";
      const undoable = target !== "delete";
      showToast(`${subject} ${TARGET_TEXT[target]}`, "info", undoable ? () => void restore(cards, target) : undefined);
      const moved = takeOff(ids, target, from);
      try {
        await send(cards, target);
        await moved;
        await settle(ids);
      } catch (err) {
        await moved;
        showToast(messageOf(err, "That did not work. Nothing was changed."), "error");
        await settle(ids);
      }
    },
    [restore, send, settle, showToast, takeOff],
  );

  const saveNotes = useCallback(async (sessionId: string, notes: string) => {
    const updated = await api.update(sessionId, { notes });
    setItems((current) => current?.map((e) => (e.session_id === sessionId ? { ...e, notes: updated.notes } : e)) ?? current);
  }, []);

  const reload = useCallback(() => load(false), [load]);

  return {
    filters,
    setFilters,
    items,
    stats,
    error,
    hasMore: nextCursor !== null,
    loadingMore,
    now,
    selected,
    leaving,
    toast,
    dismissToast,
    showToast,
    toggleSelect,
    selectAll,
    clearSelection,
    loadMore,
    reload,
    change,
    saveNotes,
  };
}
