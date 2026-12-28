// One message: customer on the left (white), bot and people on the right (grey / green) with a label and a delivery line.
import type { InboxMessage } from "@/lib/api";
import DeliveryStatus from "./DeliveryStatus";
import MediaView from "./MediaView";
import { clockTime } from "./format";

const MEDIA_LABEL: Record<string, string> = {
  image: "[Photo]",
  audio: "[Voice message]",
  video: "[Video]",
  document: "[Document]",
  sticker: "[Sticker]",
  location: "[Location]",
  contacts: "[Contact]",
  unsupported: "[Unsupported message]",
};
const FILE_KINDS = new Set(["image", "audio", "video", "document", "sticker"]);

const STALE_PENDING_MS = 2 * 60 * 1000;

/** A customer file still "pending" long after it arrived: its download never finished. */
function stalePending(message: InboxMessage, now: number): boolean {
  if (message.direction !== "in" || message.media?.status !== "pending") return false;
  return now - new Date(message.updated_at).getTime() > STALE_PENDING_MS;
}

export default function MessageBubble({
  message,
  currentUserId,
  now,
  web = false,
}: {
  message: InboxMessage;
  currentUserId: number;
  now: number;
  /** A website chat: no delivery line (nothing is sent to Meta; the visitor's widget shows it on its next poll). */
  web?: boolean;
}) {
  const mine = message.direction === "out";
  const mediaLabel = MEDIA_LABEL[message.kind];
  let label: string | null = null;
  if (mine) {
    if (message.sender === "bot") label = "Bot";
    else if (message.template_name) label = `Template: ${message.template_name}`;
    else label = message.sender_user_id === currentUserId ? "You" : message.sender_name?.trim() || "Staff";
  }
  const tone = !mine ? "bg-bubble-in" : message.sender === "bot" ? "bg-bubble-bot" : "bg-bubble-out";
  return (
    <div className={`my-1 flex ${mine ? "justify-end" : "justify-start"}`} data-sender={message.sender}>
      <div className="max-w-[80%]">
        <div className={`rounded-2xl border border-line px-3 py-2 text-sm shadow-sm ${tone}`}>
          {label && <p className="mb-0.5 text-[11px] font-semibold text-muted">{label}</p>}
          {message.media ? (
            <div className="mb-1">
              <MediaView kind={message.kind} media={message.media} stale={stalePending(message, now)} />
            </div>
          ) : (
            mediaLabel && (
              <p className="mb-1 rounded-md bg-line/60 px-2 py-1 text-xs font-semibold">
                {mediaLabel}
                {FILE_KINDS.has(message.kind) && <span className="block font-normal text-muted">File not available</span>}
              </p>
            )
          )}
          {message.body && <p className="whitespace-pre-wrap break-words">{message.body}</p>}
          <p className="mt-1 text-right text-[10px] text-muted">{clockTime(message.created_at)}</p>
        </div>
        {mine && !web && <DeliveryStatus message={message} now={now} />}
      </div>
    </div>
  );
}
