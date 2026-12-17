"use client";
// A small yes/no dialog for actions that hide or remove things. `danger` makes the confirm button red and puts the
// focus on Cancel, so Enter does not destroy anything by accident.
import { useEffect } from "react";
import { btnDangerSolid, btnPrimary, btnSecondary } from "@/components/app/classes";

export default function ConfirmDialog({
  title,
  message,
  confirmLabel,
  busy = false,
  error,
  danger = false,
  onConfirm,
  onCancel,
}: {
  title: string;
  message: string;
  confirmLabel: string;
  busy?: boolean;
  error?: string | null;
  danger?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !busy) onCancel();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onCancel, busy]);

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-scrim md:items-center md:p-4">
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="w-full space-y-3 rounded-t-2xl border border-line bg-surface p-5 shadow-xl md:max-w-md md:rounded-2xl"
      >
        <h2 className="text-lg font-bold">{title}</h2>
        <p className="text-sm leading-relaxed text-muted">{message}</p>
        {error && (
          <p role="alert" className="text-sm font-medium text-bad">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2 pt-1">
          <button type="button" className={btnSecondary} onClick={onCancel} disabled={busy} autoFocus={danger}>
            Cancel
          </button>
          <button type="button" className={danger ? btnDangerSolid : btnPrimary} onClick={onConfirm} disabled={busy} autoFocus={!danger}>
            {busy ? "Working…" : confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
