"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import ThemeToggle from "@/components/site/ThemeToggle";
import Wordmark from "@/components/site/Wordmark";
import { usePoll } from "@/hooks/usePoll";
import { useScrollFade } from "@/hooks/useScrollFade";
import { useSession } from "@/hooks/useSession";
import { auth, inbox } from "@/lib/api";
import { trialMessage } from "@/lib/plan";
import { btnSecondary } from "./classes";
import { SessionProvider } from "./SessionContext";

export const ATTENTION_POLL_MS = 30_000;

const NAV = [
  { href: "/dashboard/", label: "Overview" },
  { href: "/dashboard/inbox/", label: "Inbox", badge: true },
  { href: "/dashboard/sites/", label: "Sites" },
  { href: "/dashboard/settings/", label: "Settings" },
] as const;

/** The number of chats waiting for a person, for the badge on the Inbox item. Quiet on errors: the badge just stays. */
function useAttentionCount(enabled: boolean): number {
  const [count, setCount] = useState(0);
  const load = useCallback(async () => {
    const result = await inbox.attention();
    setCount(result.count);
  }, []);
  useEffect(() => {
    if (enabled) load().catch(() => undefined);
  }, [enabled, load]);
  usePoll(load, ATTENTION_POLL_MS, enabled);
  return count;
}

/** The frame of every signed-in page: sends visitors without a session to /login/, shows the nav and the trial banner. */
export default function AppShell({
  children,
  adminOnly = false,
  layout = "page",
}: {
  children: React.ReactNode;
  adminOnly?: boolean;
  /** "page" (default): a centred column with padding. "app": full width, no padding, fills the screen below the header. */
  layout?: "page" | "app";
}) {
  const fill = layout === "app";
  const { state, refresh } = useSession();
  const router = useRouter();
  const pathname = usePathname() ?? "";
  const ready = state.status === "signed-in" && (!adminOnly || state.me.user.is_admin);
  const attention = useAttentionCount(ready);
  const navRef = useScrollFade<HTMLElement>();

  useEffect(() => {
    if (state.status === "anonymous") router.replace("/login/");
    if (state.status === "signed-in" && adminOnly && !state.me.user.is_admin) router.replace("/dashboard/");
  }, [state, adminOnly, router]);

  if (state.status !== "signed-in" || (adminOnly && !state.me.user.is_admin)) {
    return (
      <main className="grid min-h-screen place-items-center bg-readme text-muted" aria-busy="true">
        Loading…
      </main>
    );
  }

  const { me } = state;
  const banner = trialMessage(me.tenant);
  const signOut = async () => {
    try {
      await auth.logout();
    } finally {
      router.replace("/login/");
    }
  };
  const items: readonly { href: string; label: string; badge?: boolean }[] = [
    ...NAV,
    ...(me.user.is_admin ? [{ href: "/admin/", label: "Admin" }] : []),
  ];

  return (
    <SessionProvider value={{ me, refresh }}>
      <div className={`${fill ? "flex h-dvh flex-col overflow-hidden" : "min-h-screen"} bg-readme font-[family-name:var(--font-montserrat)] text-ink`}>
        <header className="sticky top-0 z-40 shrink-0 border-b border-line bg-readme">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-8 px-4 sm:px-5">
            <Link href="/" aria-label="chatbot0 home" className="py-3">
              <Wordmark />
            </Link>
            <div className="order-2 ml-auto flex items-center gap-2 py-2 text-sm sm:order-3">
              <span className="hidden max-w-[16rem] truncate text-muted lg:inline">{me.user.email}</span>
              <ThemeToggle iconOnly />
              <button type="button" className={btnSecondary} onClick={signOut}>
                Sign out
              </button>
            </div>
            <nav ref={navRef} aria-label="Dashboard" className="order-3 -mx-4 flex w-[calc(100%+2rem)] gap-1 overflow-x-auto px-3 text-sm font-semibold sm:order-2 sm:mx-0 sm:w-auto sm:px-0">
              {items.map((item) => {
                const current = pathname === item.href || pathname === item.href.slice(0, -1);
                return (
                  <Link
                    key={item.href}
                    href={item.href}
                    aria-current={current ? "page" : undefined}
                    className={`relative flex items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-3 focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-gold ${
                      current ? "text-ink" : "text-muted hover:text-ink"
                    }`}
                  >
                    {item.label}
                    {item.badge && attention > 0 && (
                      <>
                        <span aria-hidden="true" className="min-w-5 rounded-full bg-gold px-1.5 text-center text-[11px] leading-5 font-bold text-on-gold">
                          {attention > 99 ? "99+" : attention}
                        </span>
                        <span className="sr-only">({attention} need you)</span>
                      </>
                    )}
                    {current && <span aria-hidden="true" className="absolute inset-x-2.5 bottom-0 sm:inset-x-3 h-0.5 rounded-full bg-gold" />}
                  </Link>
                );
              })}
            </nav>
          </div>
        </header>
        {banner && (
          <div role="status" className="border-b border-gold bg-surface px-5 py-2 text-center text-sm font-medium">
            {banner}
          </div>
        )}
        {fill ? (
          <main className="flex min-h-0 flex-1 flex-col">{children}</main>
        ) : (
          <main className="mx-auto max-w-6xl px-4 py-6 sm:px-5 sm:py-8">{children}</main>
        )}
      </div>
    </SessionProvider>
  );
}
