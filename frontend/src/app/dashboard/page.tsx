import type { Metadata } from "next";
import AppShell from "@/components/app/AppShell";
import OverviewPage from "@/components/overview/OverviewPage";

export const metadata: Metadata = { title: { absolute: "Overview, chatbot0" }, robots: { index: false } };

export default function Page() {
  return (
    <AppShell>
      <OverviewPage />
    </AppShell>
  );
}
