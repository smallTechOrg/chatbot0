"use client";
// The reply box: typing in bot mode takes over; Enter sends on desktop; a closed window shows a panel instead.
import { useLayoutEffect, useRef, useState } from "react";
import { btnPrimary, btnSecondary } from "@/components/app/classes";
import type { ConversationMode, InboxConversation, InboxMessage, InboxTemplateInput } from "@/lib/api";
import { isDesktop } from "./format";
import TemplatePicker from "./TemplatePicker";

const MAX_HEIGHT_PX = 144; // 6 lines

export default function Composer({
  mode,
  windowOpen,
  connectionId,
  error,
  notice,
  onTyping,
  onSend,
  onSendTemplate,
}: {
  mode: ConversationMode;
  windowOpen: boolean;
  /** The chat's WhatsApp number, whose templates the closed-window panel offers. */
  connectionId: string;
  error: string | null;
  notice: string | null;
  onTyping: () => void;
  /** Resolves false when the send failed, so the text can be put back. */
  onSend: (text: string) => Promise<boolean>;
  /** Sends a template into this chat. A Meta refusal resolves with message.status "failed". */
  onSendTemplate: (input: InboxTemplateInput) => Promise<{ message: InboxMessage; conversation: InboxConversation }>;
}) {
  const [picking, setPicking] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);

  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT_PX)}px`;
  }, [text]);

  const submit = async () => {
    const value = text.trim();
    if (!value || sending) return;
    setSending(true);
    setText("");
    const ok = await onSend(value);
    if (!ok) setText((current) => current || value);
    setSending(false);
  };

  return (
    <div className="border-t border-line bg-readme p-3">
      {error && (
        <p role="alert" className="mb-2 text-sm font-medium text-bad">
          {error}
        </p>
      )}
      {notice && (
        <p role="status" className="mb-2 text-sm text-muted">
          {notice}
        </p>
      )}
      {windowOpen ? (
        <div className="flex items-end gap-2">
          <button
            type="button"
            disabled
            title="Images and files - coming soon"
            aria-label="Images and files - coming soon"
            className="grid h-10 w-10 shrink-0 place-items-center rounded-md border border-line text-muted disabled:cursor-not-allowed disabled:opacity-60"
          >
            <span aria-hidden="true">📎</span>
          </button>
          <textarea
            ref={box}
            rows={1}
            value={text}
            aria-label="Write a reply"
            placeholder="Write a reply"
            className="max-h-36 min-h-10 flex-1 resize-none rounded-md border border-line bg-surface px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ink"
            onChange={(event) => {
              setText(event.target.value);
              if (mode === "bot" && event.target.value.length > 0) onTyping();
            }}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing && isDesktop()) {
                event.preventDefault();
                void submit();
              }
            }}
          />
          <button type="button" className={btnPrimary} disabled={sending || text.trim() === ""} onClick={() => void submit()}>
            Send
          </button>
        </div>
      ) : (
        <div className="rounded-md border border-line bg-surface p-3 text-sm">
          <p>The 24-hour reply window is closed. WhatsApp only allows an approved template now.</p>
          {picking ? (
            <div className="mt-3">
              <TemplatePicker
                connectionId={connectionId}
                submit={onSendTemplate}
                onSent={() => setPicking(false)}
                onCancel={() => setPicking(false)}
              />
            </div>
          ) : (
            <button type="button" className={`${btnSecondary} mt-2`} onClick={() => setPicking(true)}>
              Choose a template
            </button>
          )}
        </div>
      )}
    </div>
  );
}
