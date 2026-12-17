// Class names shared by the signed-in pages, so buttons, fields and cards look the same everywhere.
// Colours are theme tokens (globals.css / styles/site.css): dark by default, light with data-theme="light".

const focus = "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold";

export const btnPrimary =
  "inline-flex min-h-10 items-center justify-center rounded-md bg-gold px-4 py-2 text-sm font-semibold text-on-gold " +
  `hover:bg-gold-60 ${focus} disabled:cursor-not-allowed disabled:bg-line disabled:text-muted`;

export const btnSecondary =
  "inline-flex min-h-10 items-center justify-center rounded-md border border-outline px-4 py-2 text-sm font-semibold text-ink " +
  `hover:bg-raised ${focus} disabled:cursor-not-allowed disabled:opacity-50`;

/** A destructive action (remove, delete): a red outline, never the primary gold. */
export const btnDanger =
  "inline-flex min-h-10 items-center justify-center rounded-md border border-bad px-4 py-2 text-sm font-semibold text-bad " +
  `hover:bg-raised ${focus} disabled:cursor-not-allowed disabled:opacity-50`;

export const btnDangerSolid =
  "inline-flex min-h-10 items-center justify-center rounded-md bg-bad px-4 py-2 text-sm font-semibold text-on-bad " +
  `hover:opacity-90 ${focus} disabled:cursor-not-allowed disabled:opacity-50`;

export const input =
  "w-full min-h-10 rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink placeholder:text-faint " +
  "focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-gold disabled:opacity-60";

export const label = "mb-1 block text-sm font-semibold text-ink";
export const card = "rounded-2xl border border-line bg-surface p-5";
export const alertError = "rounded-md border border-bad bg-surface px-4 py-3 text-sm font-medium text-bad";
export const alertOk = "rounded-md border border-ok bg-surface px-4 py-3 text-sm font-medium text-ok";
export const link = "font-semibold underline decoration-gold decoration-2 underline-offset-2 hover:decoration-ink";
