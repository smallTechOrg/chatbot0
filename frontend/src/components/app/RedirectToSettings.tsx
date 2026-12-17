"use client";
// The WhatsApp page moved into Settings (a tab): old links and bookmarks land here and are sent on.
import { useRouter } from "next/navigation";
import { useEffect } from "react";

export default function RedirectToSettings({ tab }: { tab: string }) {
  const router = useRouter();
  useEffect(() => {
    router.replace(`/dashboard/settings/?tab=${tab}`);
  }, [router, tab]);
  return <p className="p-5 text-sm text-muted">Taking you to Settings…</p>;
}
