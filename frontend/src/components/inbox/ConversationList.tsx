"use client";
// The left pane: tabs, search, the chat rows, empty states and "Load more".
import type { InboxChannel, InboxConversation, InboxView } from "@/lib/api";
import { btnSecondary } from "@/components/app/classes";
import ConversationItem from "./ConversationItem";
import FiltersBar from "./FiltersBar";

export function emptyText(view: InboxView, searching: boolean): string {
  if (searching) return "No chats match.";
  if (view === "needs_reply") return "Nobody is waiting for you. New requests show up here.";
  if (view === "mine") return "You haven't worked on any chat yet.";
  return "No chats yet.";
}

export default function ConversationList({
  rows,
  loading,
  error,
  reconnecting,
  hasMore,
  loadingMore,
  onLoadMore,
  selectedId,
  onSelect,
  isAdmin,
  now,
  view,
  onView,
  onSearch,
  searching,
  channel,
  onChannel,
  onNewChat,
}: {
  rows: InboxConversation[];
  loading: boolean;
  error: string | null;
  reconnecting: boolean;
  hasMore: boolean;
  loadingMore: boolean;
  onLoadMore: () => void;
  selectedId: number | null;
  onSelect: (id: number) => void;
  isAdmin: boolean;
  now: number;
  view: InboxView;
  onView: (view: InboxView) => void;
  onSearch: (q: string) => void;
  searching: boolean;
  channel: InboxChannel | "";
  onChannel: (channel: InboxChannel | "") => void;
  onNewChat: () => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <FiltersBar
        view={view}
        onView={onView}
        needsReplyCount={rows.filter((r) => r.needs_reply).length}
        onSearch={onSearch}
        channel={channel}
        onChannel={onChannel}
        onNewChat={onNewChat}
      />
      {reconnecting && (
        <div role="status" className="bg-gold/20 px-3 py-1 text-center text-xs font-semibold">
          Reconnecting...
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto">
        {loading ? (
          <div aria-busy="true" aria-label="Loading chats" role="status">
            {[0, 1, 2, 3, 4].map((i) => (
              <div key={i} className="flex items-start gap-3 border-b border-line px-4 py-3" aria-hidden="true">
                <span className="h-10 w-10 shrink-0 animate-pulse rounded-full bg-raised" />
                <span className="flex-1 space-y-2 pt-1">
                  <span className="block h-3 w-1/2 animate-pulse rounded bg-raised" />
                  <span className="block h-3 w-4/5 animate-pulse rounded bg-raised" />
                </span>
              </div>
            ))}
            <span className="sr-only">Loading chats…</span>
          </div>
        ) : error ? (
          <p role="alert" className="m-3 rounded-md border border-bad p-3 text-sm font-medium text-bad">
            {error}
          </p>
        ) : rows.length === 0 ? (
          <p className="px-6 py-10 text-center text-sm text-muted">{emptyText(view, searching)}</p>
        ) : (
          <ul aria-label="Chats">
            {rows.map((row) => (
              <ConversationItem
                key={row.id}
                conversation={row}
                selected={row.id === selectedId}
                showTenant={isAdmin}
                now={now}
                onSelect={onSelect}
              />
            ))}
          </ul>
        )}
        {hasMore && !loading && (
          <div className="p-3 text-center">
            <button type="button" className={btnSecondary} onClick={onLoadMore} disabled={loadingMore}>
              {loadingMore ? "Loading…" : "Load more"}
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
