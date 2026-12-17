"use client";
// The inbox screen: the chat list on the left and the open thread on the right. On a phone only one pane shows at a
// time, chosen by the `c` query parameter (so the browser back button returns to the list).
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useMe } from "@/components/app/SessionContext";
import { usePoll } from "@/hooks/usePoll";
import { inbox, type InboxChannel, type InboxConversation, type InboxFilters, type InboxView } from "@/lib/api";
import { applyListChanges, matchesView } from "@/lib/inbox";
import ConversationList from "./ConversationList";
import NewChatDialog from "./NewChatDialog";
import Thread from "./Thread";

export const LIST_POLL_MS = 4000;
const PAGE_LIMIT = 30;

function message(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

export default function InboxPage() {
  const { me } = useMe();
  const router = useRouter();
  const params = useSearchParams();
  const raw = Number(params?.get("c"));
  const selectedId = Number.isInteger(raw) && raw > 0 ? raw : null;

  const [view, setView] = useState<InboxView>("all");
  const [q, setQ] = useState("");
  const [channel, setChannel] = useState<InboxChannel | "">("");
  const [rows, setRows] = useState<InboxConversation[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [newChat, setNewChat] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const sinceRef = useRef<string | null>(null);
  const generation = useRef(0);

  const filters: InboxFilters = { view, q, channel: channel || undefined };
  const filtersRef = useRef(filters);
  useEffect(() => {
    filtersRef.current = filters;
  });

  // First page, again whenever a filter changes. An older answer never overwrites a newer one.
  useEffect(() => {
    const mine = ++generation.current;
    setLoading(true);
    setError(null);
    inbox
      .conversations({ view, q, channel: channel || undefined }, { limit: PAGE_LIMIT })
      .then((result) => {
        if (mine !== generation.current) return;
        setRows(result.conversations);
        setNextCursor(result.next_cursor);
        sinceRef.current = result.since;
        setReconnecting(false);
        setLoading(false);
      })
      .catch((e: unknown) => {
        if (mine !== generation.current) return;
        setError(message(e, "Couldn't load the chats."));
        setLoading(false);
      });
  }, [view, q, channel]);

  const loadMore = async () => {
    if (!nextCursor || loadingMore) return;
    const mine = generation.current;
    setLoadingMore(true);
    try {
      const result = await inbox.conversations(filtersRef.current, { cursor: nextCursor, limit: PAGE_LIMIT });
      if (mine !== generation.current) return;
      setRows((current) => applyListChanges(current, result.conversations.map((c) => ({ ...c, matches: true }))));
      setNextCursor(result.next_cursor);
    } catch (e) {
      setError(message(e, "Couldn't load more chats."));
    } finally {
      setLoadingMore(false);
    }
  };

  const pollList = useCallback(async () => {
    const since = sinceRef.current;
    if (since === null) return;
    const mine = generation.current;
    try {
      const result = await inbox.changes(since, filtersRef.current);
      if (mine !== generation.current) return;
      sinceRef.current = result.since;
      if (result.conversations.length > 0) setRows((current) => applyListChanges(current, result.conversations));
      setReconnecting(false);
    } catch (e) {
      setReconnecting(true);
      throw e;
    }
  }, []);
  usePoll(pollList, LIST_POLL_MS);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);

  const select = (id: number) => router.push(`/dashboard/inbox/?c=${id}`);
  const back = () => router.push("/dashboard/inbox/");
  // A change made in the open chat (archived, restored, a reply): the row follows, or leaves when it no longer fits.
  const updateRow = useCallback((conversation: InboxConversation) => {
    const fits = matchesView(filtersRef.current.view ?? "all", conversation);
    setRows((current) =>
      current.some((r) => r.id === conversation.id)
        ? applyListChanges(current, [{ ...conversation, matches: fits }])
        : current,
    );
  }, []);
  // A chat started (or reused) from the dialog: put it in the list if missing and open it.
  const openStarted = (conversation: InboxConversation) => {
    setRows((current) => applyListChanges(current, [{ ...conversation, matches: true }]));
    setNewChat(false);
    select(conversation.id);
  };

  return (
    <div className="flex min-h-0 flex-1 bg-readme">
      {newChat && <NewChatDialog onClose={() => setNewChat(false)} onOpened={openStarted} />}
      <section
        aria-label="Chat list"
        className={`${selectedId === null ? "flex" : "hidden md:flex"} min-h-0 w-full flex-col border-r border-line md:w-[360px] md:shrink-0`}
      >
        <ConversationList
          rows={rows}
          loading={loading}
          error={error}
          reconnecting={reconnecting}
          hasMore={nextCursor !== null}
          loadingMore={loadingMore}
          onLoadMore={loadMore}
          selectedId={selectedId}
          onSelect={select}
          isAdmin={me.user.is_admin}
          now={now}
          view={view}
          onView={setView}
          onSearch={setQ}
          searching={q.trim() !== "" || channel !== ""}
          channel={channel}
          onChannel={setChannel}
          onNewChat={() => setNewChat(true)}
        />
      </section>
      <section
        aria-label="Chat"
        className={`${selectedId === null ? "hidden md:flex" : "flex"} min-h-0 min-w-0 flex-1 flex-col`}
      >
        {selectedId === null ? (
          <div className="m-auto max-w-xs px-6 text-center">
            <p className="text-base font-semibold">Pick a chat</p>
            <p className="mt-1 text-sm text-muted">Choose a conversation on the left to read it and reply.</p>
          </div>
        ) : (
          <Thread
            key={selectedId}
            conversationId={selectedId}
            me={me.user}
            onBack={back}
            onConversation={updateRow}
          />
        )}
      </section>
    </div>
  );
}
