"use client";
// The stats strip, the state tabs, search, the "Needs action" toggle, the Filters popover (a bottom sheet on a phone)
// and the chips of the filters that are on.
import { useEffect, useId, useRef, useState } from "react";
import { useScrollFade } from "@/hooks/useScrollFade";
import type { OverviewStats, Site } from "@/lib/api";
import { clearChip, DEFAULT_FILTERS, filterChips, popoverFilterCount, TABS, type OverviewFilters } from "@/lib/enquiries";
import { DATE_PRESETS, type DatePreset } from "@/lib/inbox";
import { input } from "@/components/app/classes";
import { CloseIcon, FilterIcon, SearchIcon } from "./icons";

type SetFilters = (update: (current: OverviewFilters) => OverviewFilters) => void;

// ------------------------------------------------------------------ stats

export function StatsStrip({ stats, filters, onPick }: { stats: OverviewStats | null; filters: OverviewFilters; onPick: (next: OverviewFilters) => void }) {
  const tiles = [
    {
      key: "open",
      label: "Open enquiries",
      short: "Open",
      value: stats?.open,
      active: filters.tab === "open" && !filters.attention && filters.preset === "any",
      next: { ...DEFAULT_FILTERS },
      hot: false,
    },
    {
      key: "action",
      label: "Need action",
      short: "Need action",
      value: stats?.needing_action,
      active: filters.attention,
      next: { ...DEFAULT_FILTERS, attention: true },
      hot: (stats?.needing_action ?? 0) > 0,
    },
    {
      key: "today",
      label: "New chats today",
      short: "New today",
      value: stats?.new_today,
      active: !filters.attention && filters.preset === "today" && filters.tab === "open",
      next: { ...DEFAULT_FILTERS, preset: "today" as DatePreset },
      hot: false,
    },
  ];
  return (
    <ul className="grid grid-cols-3 gap-2.5 sm:gap-3" aria-label="At a glance">
      {tiles.map((tile) => (
        <li key={tile.key}>
          <button
            type="button"
            aria-pressed={tile.active}
            onClick={() => onPick(tile.next)}
            className={`flex h-full w-full flex-col items-start rounded-xl border px-3 py-3 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold sm:px-4 ${
              tile.active ? "border-gold bg-gold/10" : "border-line bg-surface hover:border-line-strong"
            }`}
          >
            <span className={`text-2xl leading-none font-bold tabular-nums sm:text-3xl ${tile.hot ? "text-gold-text" : ""}`}>
              {tile.value === undefined ? <span className="inline-block h-6 w-8 animate-pulse rounded bg-ink/10 motion-reduce:animate-none" aria-label="Loading" /> : tile.value}
            </span>
            <span className="mt-1.5 text-xs leading-tight font-semibold text-muted sm:text-[13px]">
              <span className="sm:hidden">{tile.short}</span>
              <span className="hidden sm:inline">{tile.label}</span>
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

// ------------------------------------------------------------------ tabs

export function StateTabs({ filters, stats, onPick, panelId }: { filters: OverviewFilters; stats: OverviewStats | null; onPick: (tab: OverviewFilters["tab"]) => void; panelId: string }) {
  const current = filters.attention ? "open" : filters.tab;
  const onKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const at = TABS.findIndex((t) => t.value === current);
    const next = TABS[(at + step + TABS.length) % TABS.length];
    onPick(next.value);
    event.currentTarget.querySelector<HTMLButtonElement>(`[data-tab="${next.value}"]`)?.focus();
  };
  const fade = useScrollFade<HTMLDivElement>();
  return (
    <div ref={fade} role="tablist" aria-label="Enquiry state" onKeyDown={onKeyDown} className="-mx-4 flex gap-1 overflow-x-auto border-b border-line px-4 sm:mx-0 sm:px-0">
      {TABS.map((tab) => {
        const selected = tab.value === current;
        const count = stats?.counts[tab.value];
        return (
          <button
            key={tab.value}
            id={`tab-${tab.value}`}
            data-tab={tab.value}
            type="button"
            role="tab"
            aria-selected={selected}
            aria-controls={panelId}
            tabIndex={selected ? 0 : -1}
            onClick={() => onPick(tab.value)}
            className={`relative flex min-h-11 shrink-0 items-center gap-2 px-3 text-sm font-semibold whitespace-nowrap focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-gold ${
              selected ? "text-ink" : "text-muted hover:text-ink"
            }`}
          >
            {tab.label}
            {count !== undefined && (
              <span className={`min-w-6 rounded-full px-1.5 text-center text-xs leading-5 font-bold tabular-nums ${selected ? "bg-gold text-on-gold" : "bg-raised text-muted"}`}>{count}</span>
            )}
            {selected && <span aria-hidden="true" className="absolute inset-x-2 -bottom-px h-0.5 rounded-full bg-gold" />}
          </button>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ filters popover

const seg = (on: boolean) =>
  `min-h-10 rounded-md border px-3 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold ${
    on ? "border-gold bg-gold/12 text-ink" : "border-line text-muted hover:border-line-strong hover:text-ink"
  }`;

function FiltersPanel({ filters, setFilters, sites, onClose }: { filters: OverviewFilters; setFilters: SetFilters; sites: Site[]; onClose: () => void }) {
  const set = (patch: Partial<OverviewFilters>) => setFilters((f) => ({ ...f, ...patch }));
  const id = useId();
  return (
    <div className="space-y-5">
      <div className="flex items-center justify-between">
        <h2 className="text-base font-bold">Filters</h2>
        <button type="button" onClick={onClose} aria-label="Close filters" className="grid h-9 w-9 place-items-center rounded-md text-muted hover:bg-surface hover:text-ink focus-visible:outline-2 focus-visible:outline-gold">
          <CloseIcon />
        </button>
      </div>
      <fieldset>
        <legend className="mb-2 text-sm font-semibold">Channel</legend>
        <div className="flex gap-2">
          {([["", "All"], ["whatsapp", "WhatsApp"], ["web", "Web"]] as const).map(([value, label]) => (
            <button key={value} type="button" aria-pressed={filters.channel === value} className={seg(filters.channel === value)} onClick={() => set({ channel: value })}>
              {label}
            </button>
          ))}
        </div>
      </fieldset>
      {sites.length > 1 && (
        <div>
          <label htmlFor={`${id}-site`} className="mb-2 block text-sm font-semibold">
            Website
          </label>
          <select id={`${id}-site`} className={input} value={filters.site} onChange={(e) => set({ site: e.target.value })}>
            <option value="">All websites</option>
            {sites.map((s) => (
              <option key={s.key} value={s.key}>
                {s.key}
              </option>
            ))}
          </select>
        </div>
      )}
      <fieldset>
        <legend className="mb-2 text-sm font-semibold">Last activity</legend>
        <div className="flex flex-wrap gap-2">
          {DATE_PRESETS.map((p) => (
            <button key={p.value} type="button" aria-pressed={filters.preset === p.value} className={seg(filters.preset === p.value)} onClick={() => set({ preset: p.value })}>
              {p.label}
            </button>
          ))}
        </div>
        {filters.preset === "custom" && (
          <div className="mt-3 grid grid-cols-2 gap-3">
            <div>
              <label htmlFor={`${id}-from`} className="mb-1 block text-xs font-semibold text-muted">
                From
              </label>
              <input id={`${id}-from`} type="date" className={input} value={filters.customFrom} onChange={(e) => set({ customFrom: e.target.value })} />
            </div>
            <div>
              <label htmlFor={`${id}-to`} className="mb-1 block text-xs font-semibold text-muted">
                To
              </label>
              <input id={`${id}-to`} type="date" className={input} value={filters.customTo} onChange={(e) => set({ customTo: e.target.value })} />
            </div>
          </div>
        )}
      </fieldset>
      <div className="flex justify-between gap-2 border-t border-line pt-4">
        <button
          type="button"
          className="min-h-10 rounded-md px-3 text-sm font-semibold text-muted hover:text-ink focus-visible:outline-2 focus-visible:outline-gold"
          onClick={() => set({ channel: "", site: "", preset: "any", customFrom: "", customTo: "" })}
        >
          Reset
        </button>
        <button type="button" className="min-h-10 rounded-md bg-gold px-5 text-sm font-semibold text-on-gold hover:bg-gold-60 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold" onClick={onClose}>
          Done
        </button>
      </div>
    </div>
  );
}

function FiltersButton({ filters, setFilters, sites }: { filters: OverviewFilters; setFilters: SetFilters; sites: Site[] }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const count = popoverFilterCount(filters);

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setOpen(false);
        button.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div ref={root} className="relative">
      <button
        ref={button}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
        className="inline-flex min-h-10 items-center gap-2 rounded-full border border-line-strong px-3.5 text-sm font-semibold hover:bg-surface focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold aria-expanded:bg-surface"
      >
        <FilterIcon />
        Filters
        {count > 0 && <span className="grid h-5 min-w-5 place-items-center rounded-full bg-gold px-1 text-xs font-bold text-on-gold">{count}</span>}
      </button>
      {open && (
        <>
          <div aria-hidden="true" className="fixed inset-0 z-40 bg-scrim md:hidden" />
          <div
            role="dialog"
            aria-label="Filters"
            className="fixed inset-x-0 bottom-0 z-50 max-h-[85dvh] overflow-y-auto rounded-t-2xl border border-line bg-raised p-5 pb-[max(1.25rem,env(safe-area-inset-bottom))] shadow-xl md:absolute md:inset-x-auto md:right-0 md:bottom-auto md:top-full md:mt-2 md:w-[22rem] md:rounded-xl md:pb-5"
          >
            <FiltersPanel filters={filters} setFilters={setFilters} sites={sites} onClose={() => setOpen(false)} />
          </div>
        </>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ the row of controls

export function Controls({ filters, setFilters, sites }: { filters: OverviewFilters; setFilters: SetFilters; sites: Site[] }) {
  const chips = filterChips(filters);
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-full flex-1 sm:min-w-56">
          <SearchIcon className="pointer-events-none absolute top-1/2 left-3 h-4 w-4 -translate-y-1/2 text-muted" />
          <input
            type="search"
            aria-label="Search enquiries"
            placeholder="Search name, contact or summary"
            value={filters.q}
            maxLength={100}
            onChange={(e) => setFilters((f) => ({ ...f, q: e.target.value }))}
            className={`${input} rounded-full pl-9`}
          />
        </div>
        <button
          type="button"
          aria-pressed={filters.attention}
          onClick={() => setFilters((f) => ({ ...f, attention: !f.attention, tab: "open" }))}
          className={`inline-flex min-h-10 items-center gap-2 rounded-full border px-3.5 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold ${
            filters.attention ? "border-gold bg-gold text-on-gold" : "border-line-strong hover:bg-surface"
          }`}
        >
          <span aria-hidden="true" className={`h-2 w-2 rounded-full ${filters.attention ? "bg-on-gold" : "bg-gold"}`} />
          Needs action
        </button>
        <FiltersButton filters={filters} setFilters={setFilters} sites={sites} />
      </div>
      {chips.length > 0 && (
        <ul className="flex flex-wrap items-center gap-2" aria-label="Active filters">
          {chips.map((chip) => (
            <li key={chip.key}>
              <button
                type="button"
                onClick={() => setFilters((f) => clearChip(f, chip.key))}
                aria-label={`Remove filter: ${chip.label}`}
                className="inline-flex min-h-8 items-center gap-1.5 rounded-full bg-raised px-3 text-xs font-semibold ring-1 ring-line hover:ring-line-strong focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold"
              >
                {chip.label}
                <CloseIcon className="h-3 w-3 text-muted" />
              </button>
            </li>
          ))}
          {chips.length > 1 && (
            <li>
              <button
                type="button"
                onClick={() => setFilters((f) => ({ ...DEFAULT_FILTERS, tab: f.tab }))}
                className="min-h-8 px-1 text-xs font-semibold text-muted underline underline-offset-2 hover:text-ink focus-visible:outline-2 focus-visible:outline-gold"
              >
                Clear all
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
