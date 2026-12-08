// Small text helpers for the inbox components: clock times and day separators.
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "10:42" in the browser's time zone; "" for a missing or invalid time. */
export function clockTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return `${String(date.getHours()).padStart(2, "0")}:${String(date.getMinutes()).padStart(2, "0")}`;
}

function dayKey(date: Date): number {
  return Math.round(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000);
}

/** A key that is equal for two times on the same local day. */
export function sameDayKey(iso: string): number {
  return dayKey(new Date(iso));
}

/** "Today", "Yesterday", else "Mon 7 Dec". */
export function dayLabel(iso: string, now: Date | number): string {
  const date = new Date(iso);
  const ago = dayKey(new Date(now)) - dayKey(date);
  if (ago === 0) return "Today";
  if (ago === 1) return "Yesterday";
  return `${WEEKDAYS[date.getDay()]} ${date.getDate()} ${MONTHS[date.getMonth()]}`;
}

/** "AB" from "Asha Bhat"; "#" when the name has no letters or digits (e.g. "+9198..."). */
export function initials(name: string): string {
  const words = name.split(/\s+/).map((w) => w.replace(/[^\p{L}\p{N}]/gu, "")).filter(Boolean);
  if (words.length === 0) return "#";
  const letters = words.length === 1 ? words[0].slice(0, 2) : words[0][0] + words[1][0];
  return letters.toUpperCase();
}

/** True on a desktop-width screen; assumed when the browser cannot tell. */
export function isDesktop(): boolean {
  return typeof window === "undefined" || typeof window.matchMedia !== "function" || window.matchMedia("(min-width: 768px)").matches;
}
