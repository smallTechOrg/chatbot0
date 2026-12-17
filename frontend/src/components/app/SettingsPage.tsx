"use client";
// Settings: one page, tabs for Slack and WhatsApp. The tab is in the address (?tab=whatsapp) so it can be linked and
// the old /dashboard/whatsapp/ address can redirect to it.
import { useRouter, useSearchParams } from "next/navigation";
import SlackSettings from "./SlackSettings";
import WhatsAppPage from "./WhatsAppPage";

export const SETTINGS_TABS = [
  { id: "slack", label: "Slack" },
  { id: "whatsapp", label: "WhatsApp" },
] as const;
type TabId = (typeof SETTINGS_TABS)[number]["id"];

export default function SettingsPage() {
  const router = useRouter();
  const params = useSearchParams();
  const requested = params?.get("tab");
  const tab: TabId = SETTINGS_TABS.some((t) => t.id === requested) ? (requested as TabId) : "slack";

  const choose = (id: TabId) => router.replace(`/dashboard/settings/?tab=${id}`, { scroll: false });
  const move = (event: React.KeyboardEvent, index: number) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    const next = SETTINGS_TABS[(index + step + SETTINGS_TABS.length) % SETTINGS_TABS.length];
    choose(next.id);
    document.getElementById(`settings-tab-${next.id}`)?.focus();
  };

  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-bold tracking-tight sm:text-3xl">Settings</h1>
      <div role="tablist" aria-label="Settings" className="flex gap-1 border-b border-line">
        {SETTINGS_TABS.map((t, index) => {
          const selected = t.id === tab;
          return (
            <button
              key={t.id}
              id={`settings-tab-${t.id}`}
              type="button"
              role="tab"
              aria-selected={selected}
              aria-controls={`settings-panel-${t.id}`}
              tabIndex={selected ? 0 : -1}
              onClick={() => choose(t.id)}
              onKeyDown={(event) => move(event, index)}
              className={`relative -mb-px rounded-t-md px-4 py-2.5 text-sm font-semibold focus-visible:outline-2 focus-visible:outline-gold ${
                selected ? "text-ink" : "text-muted hover:text-ink"
              }`}
            >
              {t.label}
              {selected && <span aria-hidden="true" className="absolute inset-x-3 bottom-0 h-0.5 rounded-full bg-gold" />}
            </button>
          );
        })}
      </div>
      <div role="tabpanel" id={`settings-panel-${tab}`} aria-labelledby={`settings-tab-${tab}`}>
        {tab === "slack" ? <SlackSettings /> : <WhatsAppPage />}
      </div>
    </div>
  );
}
