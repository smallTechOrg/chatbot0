import type { Metadata } from "next";
import { Suspense } from "react";
import AppShell from "@/components/app/AppShell";
import InboxPage from "@/components/inbox/InboxPage";

export const metadata: Metadata = { title: { absolute: "Inbox, chatbot0" }, robots: { index: false } };

export default function Page() {
  return (
    <AppShell layout="app">
      <Suspense fallback={<p className="p-5 text-sm text-muted">Loading…</p>}>
        <InboxPage />
      </Suspense>
    </AppShell>
  );
}
