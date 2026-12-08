// The delivery line under a bot or human bubble. Always words, never only an icon.
import type { InboxMessage } from "@/lib/api";
import { statusLabel, type StatusTone } from "@/lib/inbox";

const TONE: Record<StatusTone, string> = {
  muted: "text-muted",
  warn: "text-gold-60",
  ok: "text-ok",
  read: "text-blue-600",
  error: "text-bad font-semibold",
};

export default function DeliveryStatus({ message, now }: { message: InboxMessage; now: number }) {
  const label = statusLabel(message, now);
  if (!label) return null;
  return (
    <p className={`mt-0.5 text-[11px] ${TONE[label.tone]}`}>
      {label.tone === "error" && (
        <span aria-hidden="true" className="mr-1 inline-grid h-3.5 w-3.5 place-items-center rounded-full bg-bad text-[9px] text-white">
          !
        </span>
      )}
      {label.text}
      {label.hint && <span className="block font-normal text-muted">{label.hint}</span>}
    </p>
  );
}
