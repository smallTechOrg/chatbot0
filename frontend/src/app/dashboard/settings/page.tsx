import type { Metadata } from "next";
import { Suspense } from "react";
import AppShell from "@/components/app/AppShell";
import SettingsPage from "@/components/app/SettingsPage";

export const metadata: Metadata = { title: { absolute: "Settings, chatbot0" }, robots: { index: false } };

export default function Page() {
  return (
    <AppShell>
      <Suspense fallback={<p className="text-sm text-muted">Loading…</p>}>
        <SettingsPage />
      </Suspense>
    </AppShell>
  );
}
