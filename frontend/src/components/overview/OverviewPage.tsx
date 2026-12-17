"use client";
// Overview: where the work happens. What needs the business first, each enquiry as a card that says what the chat was
// about and what to do, and the organising (state, archive, delete, filters) in one place.
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { useMe } from "@/components/app/SessionContext";
import ConfirmDialog from "@/components/inbox/ConfirmDialog";
import type { Enquiry } from "@/lib/api";
import { DEFAULT_FILTERS, filterChips, type OverviewFilters } from "@/lib/enquiries";
import { planUsageMessage, planUsagePercent } from "@/lib/plan";
import EnquiryCard, { type StateTarget } from "./EnquiryCard";
import { BulkBar, EmptyState, ErrorBanner, Shortcuts, SkeletonCards, ToastView, type BulkChoice } from "./Parts";
import { Controls, StateTabs, StatsStrip } from "./Toolbar";
import { useOverview } from "./useOverview";

const TYPING = "input, textarea, select, [contenteditable='true']";

export default function OverviewPage() {
  const { me } = useMe();
  const router = useRouter();
  const o = useOverview();
  const { filters, setFilters, items, selected } = o;
  const panelId = useId();
  const [confirming, setConfirming] = useState<Enquiry[] | null>(null);
  const usage = planUsageMessage({ ...me.tenant });
  const percent = planUsagePercent(me.tenant);
  const filtered = filterChips({ ...filters, attention: false }).length > 0;
  const tab = filters.attention ? "open" : filters.tab;

  const pickTab = (next: OverviewFilters["tab"]) => setFilters((f) => ({ ...f, tab: next, attention: false }));

  const choose = useCallback(
    (cards: Enquiry[], choice: BulkChoice) => {
      if (choice === "delete") setConfirming(cards);
      else void o.change(cards, choice as StateTarget);
    },
    [o],
  );
  const selectedCards = useMemo(() => (items ?? []).filter((e) => selected.has(e.session_id)), [items, selected]);

  // keyboard: j/k move between cards, x selects, o/Enter opens the chat, e archives, c closes, Esc clears the selection
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      if (event.metaKey || event.ctrlKey || event.altKey) return;
      if (target?.closest(TYPING) || document.querySelector("[role='dialog'], [role='menu']")) return;
      const cards = [...document.querySelectorAll<HTMLElement>("[data-card]")];
      const focused = (document.activeElement as HTMLElement | null)?.closest<HTMLElement>("[data-card]") ?? null;
      const index = focused ? cards.indexOf(focused) : -1;
      const card = focused ? (items ?? []).find((e) => e.session_id === focused.dataset.id) : undefined;
      const go = (to: number) => {
        const next = cards[Math.min(cards.length - 1, Math.max(0, to))];
        next?.focus();
        next?.scrollIntoView({ block: "nearest", behavior: window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      };
      switch (event.key) {
        case "j":
          event.preventDefault();
          go(index + 1);
          break;
        case "k":
          event.preventDefault();
          go(index < 0 ? 0 : index - 1);
          break;
        case "x":
          if (card) o.toggleSelect(card.session_id);
          break;
        case "o":
          if (card?.conversation_id) router.push(`/dashboard/inbox/?c=${card.conversation_id}`);
          break;
        case "Enter":
          if (card?.conversation_id && document.activeElement === focused) router.push(`/dashboard/inbox/?c=${card.conversation_id}`);
          break;
        case "e":
          if (card && card.is_enquiry !== false && card.state !== "archived") void o.change([card], "archived");
          break;
        case "c":
          if (card && card.is_enquiry !== false && card.state !== "closed") void o.change([card], "closed");
          break;
        case "Escape":
          if (selected.size > 0) o.clearSelection();
          break;
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [items, o, router, selected.size]);

  const allSelected = items !== null && items.length > 0 && items.every((e) => selected.has(e.session_id));
  const selecting = selected.size > 0;
  const confirmText = confirming
    ? confirming.length === 1
      ? "Delete this enquiry? It is hidden from Overview and its chat is removed from the Inbox. This cannot be undone here."
      : `Delete ${confirming.length} enquiries? They are hidden from Overview and their chats are removed from the Inbox. This cannot be undone here.`
    : "";

  return (
    <div className={`mx-auto max-w-[960px] space-y-5 ${selecting ? "pb-24" : ""}`}>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h1 className="text-2xl font-bold sm:text-3xl">Overview</h1>
          <p className="mt-1 text-sm text-muted">What your visitors asked about, and what needs you.</p>
        </div>
        <Shortcuts />
      </div>

      <StatsStrip stats={o.stats} filters={filters} onPick={setFilters} />

      {usage && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-muted" data-testid="plan-usage-row">
          <span data-testid="plan-usage">{usage}</span>
          {percent !== null && <progress className="h-1.5 w-28" max={100} value={percent} aria-label="Share of this month's conversations used" />}
        </div>
      )}

      <div className="space-y-3">
        <StateTabs filters={filters} stats={o.stats} onPick={pickTab} panelId={panelId} />
        <Controls filters={filters} setFilters={setFilters} sites={me.domains} />
      </div>

      <section id={panelId} role="tabpanel" aria-labelledby={`tab-${tab}`} className="space-y-3">
        {o.error ? (
          <ErrorBanner message={o.error} onRetry={o.reload} />
        ) : items === null ? (
          <SkeletonCards />
        ) : items.length === 0 ? (
          <EmptyState tab={tab} attention={filters.attention} filtered={filtered || filters.q.trim() !== ""} onClear={() => setFilters((f) => ({ ...DEFAULT_FILTERS, tab: f.tab }))} />
        ) : (
          <>
            <div className="flex items-center justify-between px-1 text-sm">
              <label className="flex min-h-9 cursor-pointer items-center gap-2.5 font-semibold text-muted hover:text-ink">
                <input type="checkbox" className="h-[18px] w-[18px] cursor-pointer accent-gold" checked={allSelected} onChange={(e) => o.selectAll(e.target.checked)} />
                Select all
              </label>
              <span className="text-xs text-muted" aria-live="polite">
                {items.length}
                {o.hasMore ? "+" : ""} shown, newest activity first
              </span>
            </div>
            <ul aria-label="Enquiries">
              {items.map((enquiry) => (
                <EnquiryCard
                  key={enquiry.session_id}
                  enquiry={enquiry}
                  now={o.now}
                  selected={selected.has(enquiry.session_id)}
                  selecting={selecting}
                  leaving={o.leaving.has(enquiry.session_id)}
                  showTenant={me.user.is_admin}
                  onToggleSelect={o.toggleSelect}
                  onChange={(card, target) => void o.change([card], target)}
                  onDelete={(card) => setConfirming([card])}
                  onSaveNotes={o.saveNotes}
                />
              ))}
            </ul>
            {o.hasMore && (
              <div className="flex justify-center pt-1 pb-2">
                <button
                  type="button"
                  disabled={o.loadingMore}
                  onClick={() => void o.loadMore()}
                  className="inline-flex min-h-11 items-center rounded-md border border-outline px-6 text-sm font-semibold hover:bg-raised focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold disabled:opacity-60"
                >
                  {o.loadingMore ? "Loading…" : "Load more"}
                </button>
              </div>
            )}
          </>
        )}
      </section>

      {selecting && <BulkBar count={selected.size} tab={tab} onChoose={(choice) => choose(selectedCards, choice)} onClear={o.clearSelection} />}
      <ToastView toast={o.toast} raised={selecting} onDismiss={o.dismissToast} />
      {confirming && (
        <ConfirmDialog
          title={confirming.length === 1 ? "Delete enquiry?" : `Delete ${confirming.length} enquiries?`}
          message={confirmText}
          confirmLabel="Delete"
          danger
          onCancel={() => setConfirming(null)}
          onConfirm={() => {
            const cards = confirming;
            setConfirming(null);
            void o.change(cards, "delete");
          }}
        />
      )}
    </div>
  );
}
