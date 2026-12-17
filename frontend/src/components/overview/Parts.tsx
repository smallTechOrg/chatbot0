"use client";
// The smaller pieces of the Overview page: the bulk bar, the toast, the shortcuts popover, the loading skeleton,
// the empty states and the error banner.
import { useEffect, useRef, useState } from "react";
import { useScrollFade } from "@/hooks/useScrollFade";
import { alertError, btnSecondary } from "@/components/app/classes";
import type { EnquiryTab } from "@/lib/api";
import type { Toast } from "./useOverview";
import { ArchiveIcon, ArrowIcon, BanIcon, CheckCircleIcon, CloseIcon, InboxEmptyIcon, KeyboardIcon, LockIcon, RefreshIcon } from "./icons";

// ------------------------------------------------------------------ bulk bar

export type BulkChoice = "open" | "closed" | "archived" | "not" | "enquiry" | "delete";

const bulkBtn =
  "inline-flex min-h-10 shrink-0 items-center gap-1.5 rounded-md border border-line-strong px-3 text-sm font-semibold whitespace-nowrap hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold";

export function BulkBar({ count, tab, onChoose, onClear }: { count: number; tab: EnquiryTab; onChoose: (choice: BulkChoice) => void; onClear: () => void }) {
  const fade = useScrollFade<HTMLDivElement>();
  const buttons: { choice: BulkChoice; label: string; icon: React.ReactNode }[] =
    tab === "not"
      ? [{ choice: "enquiry", label: "Mark as enquiry", icon: <CheckCircleIcon className="h-4 w-4" /> }]
      : ([
          { choice: "open", label: "Open", icon: <ArrowIcon className="h-4 w-4" /> },
          { choice: "closed", label: "Close", icon: <LockIcon className="h-4 w-4" /> },
          { choice: "archived", label: "Archive", icon: <ArchiveIcon className="h-4 w-4" /> },
          { choice: "not", label: "Not an enquiry", icon: <BanIcon className="h-4 w-4" /> },
        ] as { choice: BulkChoice; label: string; icon: React.ReactNode }[]).filter((b) => b.choice !== tab);
  return (
    <div role="region" aria-label="Bulk actions" className="fixed inset-x-0 bottom-0 z-30 px-0 sm:px-4 sm:pb-4">
      <div className="mx-auto flex max-w-[960px] flex-wrap items-center gap-x-3 gap-y-2 border border-line-strong bg-raised px-4 py-3 pb-[max(0.75rem,env(safe-area-inset-bottom))] shadow-xl sm:flex-nowrap sm:rounded-xl">
        <span className="shrink-0 text-sm font-bold" aria-live="polite">
          {count} selected
        </span>
        <div ref={fade} className="order-3 -my-1 flex w-full min-w-0 items-center gap-2 overflow-x-auto py-1 sm:order-none sm:w-auto sm:flex-1">
          {buttons.map((b) => (
            <button key={b.choice} type="button" className={bulkBtn} onClick={() => onChoose(b.choice)}>
              {b.icon}
              {b.label}
            </button>
          ))}
          <button type="button" className={`${bulkBtn} border-bad text-bad`} onClick={() => onChoose("delete")}>
            Delete…
          </button>
        </div>
        <button type="button" className="ml-auto grid min-h-9 shrink-0 place-items-center rounded-md px-2 text-sm font-semibold text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-gold sm:ml-0" onClick={onClear} aria-label="Clear selection">
          <span className="hidden sm:inline">Clear</span>
          <CloseIcon className="h-4 w-4 sm:hidden" />
        </button>
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ toast

export function ToastView({ toast, raised, onDismiss }: { toast: Toast | null; raised: boolean; onDismiss: () => void }) {
  return (
    <div className={`pointer-events-none fixed inset-x-0 z-40 flex justify-center px-4 ${raised ? "bottom-24 sm:bottom-28" : "bottom-5"}`}>
      {toast && (
        <div
          key={toast.id}
          role={toast.tone === "error" ? "alert" : "status"}
          className={`pointer-events-auto flex max-w-md items-center gap-3 rounded-xl border bg-raised py-2 pr-2 pl-4 text-sm font-medium shadow-xl ${toast.tone === "error" ? "border-bad" : "border-line-strong"}`}
        >
          <span className={toast.tone === "error" ? "text-bad" : ""}>{toast.text}</span>
          {toast.undo && (
            <button
              type="button"
              onClick={toast.undo}
              className="min-h-9 rounded-md px-3 font-bold text-gold-text hover:bg-surface focus-visible:outline-2 focus-visible:outline-gold"
            >
              Undo
            </button>
          )}
          <button type="button" onClick={onDismiss} aria-label="Dismiss" className="grid h-9 w-9 place-items-center rounded-md text-muted hover:bg-surface hover:text-ink focus-visible:outline-2 focus-visible:outline-gold">
            <CloseIcon className="h-4 w-4" />
          </button>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ shortcuts

const SHORTCUTS: [string, string][] = [
  ["j / k", "Next / previous card"],
  ["x", "Select the card"],
  ["o or Enter", "Open the chat"],
  ["e", "Archive"],
  ["c", "Close"],
  ["Esc", "Clear the selection"],
];

export function Shortcuts() {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === "Escape" && setOpen(false);
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.key === "?" && !target?.closest("input, textarea, select, [contenteditable]")) setOpen((v) => !v);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);
  return (
    <div ref={root} className="relative hidden md:block">
      <button
        type="button"
        aria-expanded={open}
        aria-haspopup="dialog"
        onClick={() => setOpen((v) => !v)}
        className="inline-flex min-h-9 items-center gap-1.5 rounded-md px-2.5 text-sm font-semibold text-muted hover:bg-surface hover:text-ink focus-visible:outline-2 focus-visible:outline-gold"
      >
        <KeyboardIcon />
        <span className="sr-only">Keyboard shortcuts</span>
        <kbd aria-hidden="true" className="rounded border border-line-strong px-1.5 text-xs">?</kbd>
      </button>
      {open && (
        <div role="dialog" aria-label="Keyboard shortcuts" className="absolute top-full right-0 z-30 mt-2 w-72 rounded-xl border border-line bg-raised p-4 shadow-xl">
          <h2 className="mb-3 text-sm font-bold">Keyboard shortcuts</h2>
          <dl className="space-y-2 text-sm">
            {SHORTCUTS.map(([keys, what]) => (
              <div key={keys} className="flex items-center justify-between gap-3">
                <dt className="text-muted">{what}</dt>
                <dd>
                  <kbd className="rounded border border-line-strong bg-surface px-1.5 py-0.5 text-xs font-semibold">{keys}</kbd>
                </dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ loading, empty, error

function Bar({ className }: { className: string }) {
  return <div className={`animate-pulse rounded bg-ink/10 motion-reduce:animate-none ${className}`} />;
}

export function SkeletonCards({ count = 3 }: { count?: number }) {
  return (
    <ul className="space-y-3" aria-busy="true" aria-label="Loading enquiries">
      {Array.from({ length: count }, (_, i) => (
        <li key={i} className="rounded-xl border border-line bg-surface">
          <div className="border-b border-line/60 px-5 py-3">
            <Bar className="h-4 w-48" />
          </div>
          <div className="space-y-3 px-5 pt-4 pb-5">
            <Bar className="h-5 w-40" />
            <Bar className="h-3.5 w-56" />
            <div className="space-y-2 pt-1">
              <Bar className="h-4 w-full" />
              <Bar className="h-4 w-11/12" />
              <Bar className="h-4 w-2/3" />
            </div>
            <div className="flex gap-2 pt-2">
              <Bar className="h-10 w-28" />
              <Bar className="h-10 w-24" />
            </div>
          </div>
        </li>
      ))}
    </ul>
  );
}

const EMPTY: Record<EnquiryTab, { title: string; hint: string }> = {
  open: { title: "No open enquiries", hint: "When a visitor asks about your services, leaves their details or needs a person, it shows up here." },
  closed: { title: "No closed enquiries", hint: "Enquiries you close, or the AI sees as finished, are kept here." },
  archived: { title: "No archived enquiries", hint: "Enquiries with no activity for 30 days and nothing to do are archived for you." },
  not: { title: "No chats marked as not an enquiry", hint: "Chats that are not real enquiries, such as spam or small talk, are listed here." },
};

export function EmptyState({ tab, attention, filtered, onClear }: { tab: EnquiryTab; attention: boolean; filtered: boolean; onClear: () => void }) {
  const copy = filtered
    ? { title: "No enquiries match these filters", hint: "Try a different search, or remove a filter." }
    : attention
      ? { title: "Nothing needs you. Nice.", hint: "When a customer asks for a person or a reply is waiting, it shows here first." }
      : EMPTY[tab];
  return (
    <div className="grid place-items-center rounded-xl border border-dashed border-line-strong px-6 py-14 text-center">
      <span className="mb-4 grid h-12 w-12 place-items-center rounded-full bg-raised text-muted">{attention && !filtered ? <CheckCircleIcon className="h-6 w-6" /> : <InboxEmptyIcon className="h-6 w-6" />}</span>
      <h2 className="text-lg font-bold">{copy.title}</h2>
      <p className="mt-1 max-w-sm text-sm leading-relaxed text-muted">{copy.hint}</p>
      {filtered && (
        <button type="button" className={`${btnSecondary} mt-5`} onClick={onClear}>
          Clear filters
        </button>
      )}
    </div>
  );
}

export function ErrorBanner({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div role="alert" className={`${alertError} flex flex-wrap items-center justify-between gap-3`}>
      <span>{message}</span>
      <button type="button" className={btnSecondary} onClick={onRetry}>
        <RefreshIcon className="mr-1.5 h-4 w-4" />
        Retry
      </button>
    </div>
  );
}
