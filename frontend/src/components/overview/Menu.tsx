"use client";
// A small button that opens a list of actions (role=menu): arrow keys move, Enter picks, Escape closes and returns the
// focus to the button, a click outside closes it.
import { useEffect, useId, useRef, useState, type ReactNode } from "react";

export interface MenuItem {
  key: string;
  label: string;
  onSelect: () => void;
  icon?: ReactNode;
  danger?: boolean;
  /** The current choice: shown with a tick, not selectable. */
  current?: boolean;
  /** A rule above this item. */
  divider?: boolean;
}

export default function Menu({
  label,
  trigger,
  items,
  triggerClassName,
  placement = "down",
}: {
  /** The accessible name of the button, e.g. "Change state, now Open". */
  label: string;
  trigger: ReactNode;
  items: MenuItem[];
  triggerClassName: string;
  placement?: "up" | "down";
}) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLSpanElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const id = useId();

  useEffect(() => {
    if (!open) return;
    const onDown = (event: MouseEvent) => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  useEffect(() => {
    if (open) root.current?.querySelector<HTMLButtonElement>('[role="menuitem"]:not(:disabled)')?.focus();
  }, [open]);

  const close = (refocus: boolean) => {
    setOpen(false);
    if (refocus) button.current?.focus();
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (!open) return;
    const entries = [...(root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? [])];
    const at = entries.indexOf(document.activeElement as HTMLButtonElement);
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      close(true);
    } else if (event.key === "ArrowDown") {
      event.preventDefault();
      entries[(at + 1) % entries.length]?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      entries[(at - 1 + entries.length) % entries.length]?.focus();
    } else if (event.key === "Tab") {
      setOpen(false);
    }
  };

  return (
    <span ref={root} className="relative inline-block" onKeyDown={onKeyDown}>
      <button
        ref={button}
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={label}
        className={triggerClassName}
        onClick={() => setOpen((v) => !v)}
      >
        {trigger}
      </button>
      {open && (
        <div
          id={id}
          role="menu"
          aria-label={label}
          className={`absolute left-0 z-30 min-w-52 rounded-xl border border-line bg-raised p-1 shadow-xl ${placement === "up" ? "bottom-full mb-1.5" : "top-full mt-1.5"}`}
        >
          {items.map((item) => (
            <div key={item.key}>
              {item.divider && <div role="separator" className="my-1 border-t border-line" />}
              <button
                type="button"
                role="menuitem"
                disabled={item.current}
                onClick={() => {
                  close(true);
                  item.onSelect();
                }}
                className={`flex min-h-10 w-full items-center gap-2.5 rounded-lg px-3 py-2 text-left text-sm font-medium focus-visible:bg-surface focus-visible:outline-none enabled:hover:bg-surface disabled:cursor-default ${
                  item.danger ? "text-bad" : "text-ink"
                }`}
              >
                <span className="grid h-4 w-4 place-items-center text-muted">{item.icon}</span>
                <span className="flex-1">{item.label}</span>
                {item.current && (
                  <svg viewBox="0 0 24 24" className="h-4 w-4 text-gold-text" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                    <path d="m5 12.5 4.5 4.5L19 7.5" />
                  </svg>
                )}
              </button>
            </div>
          ))}
        </div>
      )}
    </span>
  );
}
