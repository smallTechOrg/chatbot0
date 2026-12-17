// "Reply window: 3 h 12 min left" (amber under an hour), "Reply window closed 2 h ago" (grey) or "No message from the customer yet".
import { windowState } from "@/lib/inbox";

export default function WindowTimer({ lastInboundAt, now }: { lastInboundAt: string | null; now: number }) {
  const state = windowState(lastInboundAt, now);
  const tone = state.kind === "closing" ? "text-gold-text font-semibold" : state.kind === "open" ? "text-ink" : "text-muted";
  return (
    <p className={`text-xs ${tone}`} data-window={state.kind}>
      {state.label}
    </p>
  );
}
