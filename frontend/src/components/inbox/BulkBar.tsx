"use client";
// The toolbar over the chat list while choosing chats: how many are chosen and what to do with them.
import { btnSecondary } from "@/components/app/classes";
import type { InboxView } from "@/lib/api";

export default function BulkBar({
  view,
  count,
  total,
  busy,
  onSelectAll,
  onArchive,
  onRestore,
  onDelete,
  onCancel,
}: {
  view: InboxView;
  count: number;
  total: number;
  busy: boolean;
  onSelectAll: () => void;
  onArchive: () => void;
  onRestore: () => void;
  onDelete: () => void;
  onCancel: () => void;
}) {
  const none = count === 0 || busy;
  return (
    <div role="toolbar" aria-label="Chat actions" className="flex flex-wrap items-center gap-2 border-b border-line bg-surface px-3 py-2 text-sm">
      <span className="mr-auto font-semibold" aria-live="polite">
        {count} selected
      </span>
      {count < total && (
        <button type="button" className="font-semibold underline" onClick={onSelectAll}>
          Select all {total}
        </button>
      )}
      {view === "archived" ? (
        <button type="button" className={btnSecondary} disabled={none} onClick={onRestore}>
          Restore
        </button>
      ) : (
        <button type="button" className={btnSecondary} disabled={none} onClick={onArchive}>
          Archive
        </button>
      )}
      <button type="button" className={btnSecondary} disabled={none} onClick={onDelete}>
        Delete
      </button>
      <button type="button" className="font-semibold underline" onClick={onCancel}>
        Cancel
      </button>
    </div>
  );
}
