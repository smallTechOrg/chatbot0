"use client";
// The inbox screen: the chat list on the left and the open thread on the right. On a phone only one pane shows at a
// time, chosen by the `c` query parameter (so the browser back button returns to the list).
import { useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { useMe } from "@/components/app/SessionContext";
import { usePoll } from "@/hooks/usePoll";
import {
  inbox,
  type InboxBulkAction,
  type InboxChannel,
  type InboxConnectionOption,
  type InboxConversation,
  type InboxFilters,
  type InboxView,
} from "@/lib/api";
import { applyListChanges, dateRange, matchesView } from "@/lib/inbox";
import ConfirmDialog from "./ConfirmDialog";
import ConversationList from "./ConversationList";
import type { DateChoice } from "./FiltersBar";
import NewChatDialog from "./NewChatDialog";
import Thread from "./Thread";

export const LIST_POLL_MS = 4000;
const PAGE_LIMIT = 30;

/** What each bulk action asks before it runs, and what it says afterwards. */
export function bulkWords(action: InboxBulkAction, count: number) {
  const chats = `${count} ${count === 1 ? "chat" : "chats"}`;
  switch (action) {
    case "archive":
      return {
        title: `Archive ${chats}?`,
        body: "They leave the list and show under Archived. A new message from the customer brings a chat back.",
        label: "Archive",
        done: `${chats} archived.`,
      };
    case "unarchive":
      return { title: `Restore ${chats}?`, body: "They go back to the list.", label: "Restore", done: `${chats} restored.` };
    default:
      return {
        title: `Delete ${chats}?`,
        body: "This hides them for everyone on your team. They cannot be brought back from the Inbox.",
        label: "Delete",
        done: `${chats} deleted.`,
      };
  }
}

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
  const [connectionId, setConnectionId] = useState("");
  const [domain, setDomain] = useState("");
  const [channel, setChannel] = useState<InboxChannel | "">("");
  const [date, setDate] = useState<DateChoice>({ preset: "any", from: "", to: "" });
  const [selecting, setSelecting] = useState(false);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [confirm, setConfirm] = useState<{ action: InboxBulkAction; ids: number[] } | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [bulkError, setBulkError] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);
  const [rows, setRows] = useState<InboxConversation[]>([]);
  const [nextCursor, setNextCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadingMore, setLoadingMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [connections, setConnections] = useState<InboxConnectionOption[]>([]);
  const [domainKeys, setDomainKeys] = useState<string[]>([]);
  const [newChat, setNewChat] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const sinceRef = useRef<string | null>(null);
  const generation = useRef(0);

  const range = dateRange(date.preset, date.from, date.to, Date.now());
  const filters: InboxFilters = {
    view,
    q,
    channel: channel || undefined,
    connection_id: connectionId || undefined,
    domain: domain || undefined,
    from: range.from,
    to: range.to,
  };
  const filtersRef = useRef(filters);
  useEffect(() => {
    filtersRef.current = filters;
  });

  useEffect(() => {
    let alive = true;
    inbox
      .filters()
      .then((result) => {
        if (!alive) return;
        setConnections(result.connections);
        setDomainKeys(result.domain_keys);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  // First page, again whenever a filter changes. An older answer never overwrites a newer one.
  useEffect(() => {
    const mine = ++generation.current;
    setLoading(true);
    setError(null);
    inbox
      .conversations(
        {
          view,
          q,
          channel: channel || undefined,
          connection_id: connectionId || undefined,
          domain: domain || undefined,
          from: range.from,
          to: range.to,
        },
        { limit: PAGE_LIMIT },
      )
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
    setSelected(new Set());
  }, [view, q, channel, connectionId, domain, range.from, range.to]);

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
  const removeRows = useCallback((ids: number[]) => {
    const gone = new Set(ids);
    setRows((current) => current.filter((r) => !gone.has(r.id)));
    setSelected((current) => new Set([...current].filter((id) => !gone.has(id))));
  }, []);
  const onDeleted = useCallback(
    (id: number) => {
      removeRows([id]);
      router.push("/dashboard/inbox/");
    },
    [removeRows, router],
  );

  const toggle = (id: number) =>
    setSelected((current) => {
      const next = new Set(current);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  const setSelectingMode = (on: boolean) => {
    setSelecting(on);
    if (!on) setSelected(new Set());
  };
  const askBulk = (action: InboxBulkAction) => {
    setBulkError(null);
    setConfirm({ action, ids: rows.filter((r) => selected.has(r.id)).map((r) => r.id) });
  };
  const runBulk = async () => {
    if (!confirm || bulkBusy) return;
    setBulkBusy(true);
    setBulkError(null);
    try {
      await inbox.bulk(confirm.ids, confirm.action);
      // Whatever the answer for an id (changed, already so, or gone), it no longer belongs in this list.
      removeRows(confirm.ids);
      setToast(bulkWords(confirm.action, confirm.ids.length).done);
      setConfirm(null);
      if (selectedId !== null && confirm.ids.includes(selectedId) && confirm.action === "delete") router.push("/dashboard/inbox/");
    } catch (e) {
      setBulkError(message(e, "Couldn't change these chats."));
    } finally {
      setBulkBusy(false);
    }
  };
  useEffect(() => {
    if (toast === null) return;
    const timer = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(timer);
  }, [toast]);

  // A chat started (or reused) from the dialog: put it in the list if missing and open it.
  const openStarted = (conversation: InboxConversation) => {
    setRows((current) => applyListChanges(current, [{ ...conversation, matches: true }]));
    setNewChat(false);
    select(conversation.id);
  };

  return (
    <div className="flex min-h-0 flex-1 bg-readme">
      {confirm && (
        <ConfirmDialog
          title={bulkWords(confirm.action, confirm.ids.length).title}
          message={bulkWords(confirm.action, confirm.ids.length).body}
          confirmLabel={bulkWords(confirm.action, confirm.ids.length).label}
          busy={bulkBusy}
          error={bulkError}
          onConfirm={() => void runBulk()}
          onCancel={() => setConfirm(null)}
        />
      )}
      {toast && (
        <p role="status" className="fixed bottom-4 left-1/2 z-50 -translate-x-1/2 rounded-md bg-ink px-4 py-2 text-sm font-semibold text-readme shadow-lg">
          {toast}
        </p>
      )}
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
          searching={q.trim() !== "" || channel !== "" || connectionId !== "" || domain !== "" || date.preset !== "any"}
          connections={connections}
          domainKeys={domainKeys}
          connectionId={connectionId}
          domain={domain}
          channel={channel}
          date={date}
          selecting={selecting}
          selected={selected}
          bulkBusy={bulkBusy}
          onConnection={setConnectionId}
          onDomain={setDomain}
          onChannel={setChannel}
          onDate={setDate}
          onSelecting={setSelectingMode}
          onToggle={toggle}
          onSelectAll={() => setSelected(new Set(rows.map((r) => r.id)))}
          onBulk={askBulk}
          onNewChat={() => setNewChat(true)}
        />
      </section>
      <section
        aria-label="Chat"
        className={`${selectedId === null ? "hidden md:flex" : "flex"} min-h-0 min-w-0 flex-1 flex-col`}
      >
        {selectedId === null ? (
          <p className="m-auto text-sm text-muted">Pick a chat</p>
        ) : (
          <Thread
            key={selectedId}
            conversationId={selectedId}
            me={me.user}
            onBack={back}
            onConversation={updateRow}
            onDeleted={onDeleted}
          />
        )}
      </section>
    </div>
  );
}
