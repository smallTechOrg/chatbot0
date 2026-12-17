"use client";
// The left pane: filters, the chat rows, empty states and "Load more".
import type { InboxChannel, InboxConversation, InboxConnectionOption, InboxView } from "@/lib/api";
import { btnSecondary } from "@/components/app/classes";
import BulkBar from "./BulkBar";
import ConversationItem from "./ConversationItem";
import FiltersBar, { type DateChoice } from "./FiltersBar";

export function emptyText(view: InboxView, searching: boolean): string {
  if (searching) return "No chats match.";
  if (view === "needs_reply") return "No chats need attention.";
  if (view === "archived") return "No archived chats.";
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
  connections,
  domainKeys,
  connectionId,
  domain,
  channel,
  date,
  selecting,
  selected,
  bulkBusy,
  onConnection,
  onDomain,
  onChannel,
  onDate,
  onSelecting,
  onToggle,
  onSelectAll,
  onBulk,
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
  connections: InboxConnectionOption[];
  domainKeys: string[];
  connectionId: string;
  domain: string;
  channel: InboxChannel | "";
  date: DateChoice;
  selecting: boolean;
  /** Ids of the chosen chats. */
  selected: ReadonlySet<number>;
  bulkBusy: boolean;
  onConnection: (id: string) => void;
  onDomain: (key: string) => void;
  onChannel: (channel: InboxChannel | "") => void;
  onDate: (date: DateChoice) => void;
  onSelecting: (on: boolean) => void;
  onToggle: (id: number) => void;
  onSelectAll: () => void;
  onBulk: (action: "archive" | "unarchive" | "delete") => void;
  onNewChat: () => void;
}) {
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <FiltersBar
        view={view}
        onView={onView}
        needsReplyCount={rows.filter((r) => r.needs_reply).length}
        onSearch={onSearch}
        connections={connections}
        domainKeys={domainKeys}
        connectionId={connectionId}
        domain={domain}
        channel={channel}
        date={date}
        selecting={selecting}
        onConnection={onConnection}
        onDomain={onDomain}
        onChannel={onChannel}
        onDate={onDate}
        onSelecting={onSelecting}
        onNewChat={onNewChat}
      />
      {selecting && (
        <BulkBar
          view={view}
          count={selected.size}
          total={rows.length}
          busy={bulkBusy}
          onSelectAll={onSelectAll}
          onArchive={() => onBulk("archive")}
          onRestore={() => onBulk("unarchive")}
          onDelete={() => onBulk("delete")}
          onCancel={() => onSelecting(false)}
        />
      )}
      {reconnecting && (
        <div role="status" className="bg-gold/20 px-3 py-1 text-center text-xs font-semibold">
          Reconnecting...
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto">
        {loading ? (
          <p className="p-4 text-sm text-muted" aria-busy="true">
            Loading chats…
          </p>
        ) : error ? (
          <p role="alert" className="m-3 rounded-md border border-bad p-3 text-sm font-medium text-bad">
            {error}
          </p>
        ) : rows.length === 0 ? (
          <p className="p-4 text-sm text-muted">{emptyText(view, searching)}</p>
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
                selecting={selecting}
                checked={selected.has(row.id)}
                onToggle={onToggle}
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
