"use client";
// The reply box: typing in bot mode takes over; Enter sends on desktop; a closed window shows a panel instead.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { btnPrimary, btnSecondary } from "@/components/app/classes";
import type { ConversationMode, InboxConversation, InboxMessage, InboxTemplateInput } from "@/lib/api";
import EmojiPicker from "@/components/common/EmojiPicker";
import AttachButton from "./AttachButton";
import { isDesktop } from "./format";
import { fileProblem, fileSize, isImageFile, MAX_CAPTION } from "./media";
import TemplatePicker from "./TemplatePicker";

const MAX_HEIGHT_PX = 144; // 6 lines

export default function Composer({
  web = false,
  mode,
  windowOpen,
  connectionId,
  error,
  notice,
  onTyping,
  onSend,
  onSendTemplate,
  onSendMedia,
}: {
  /** A website chat: no files, no 24-hour window and no templates (the visitor reads it in the chat widget). */
  web?: boolean;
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
  /** Sends an image or document with an optional caption. Resolves false when it failed, so the file stays attached. */
  onSendMedia: (file: File, caption: string) => Promise<boolean>;
}) {
  const [picking, setPicking] = useState(false);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const box = useRef<HTMLTextAreaElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [caption, setCaption] = useState("");
  const [pickError, setPickError] = useState<string | null>(null);
  const [preview, setPreview] = useState<string | null>(null);

  // A thumbnail of a chosen picture (not available in every browser or test environment).
  useEffect(() => {
    if (!file || !isImageFile(file.name) || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
      setPreview(null);
      return;
    }
    const url = URL.createObjectURL(file);
    setPreview(url);
    return () => URL.revokeObjectURL?.(url);
  }, [file]);

  const pick = (chosen: File) => {
    const problem = fileProblem(chosen);
    setPickError(problem);
    setFile(problem ? null : chosen);
    setCaption("");
  };

  const submitFile = async () => {
    if (!file || sending) return;
    setSending(true);
    const ok = await onSendMedia(file, caption.trim());
    if (ok) {
      setFile(null);
      setCaption("");
    }
    setSending(false);
  };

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
    <div className="flex min-h-0 max-h-[60%] min-w-0 flex-col border-t border-line bg-readme p-3">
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
      {pickError && windowOpen && (
        <p role="alert" className="mb-2 text-sm font-medium text-bad">
          {pickError}
        </p>
      )}
      {windowOpen ? (
        file ? (
          <div className="space-y-2" data-testid="attachment-preview">
            <div className="flex items-center gap-3 rounded-md border border-line bg-surface p-2">
              {preview ? (
                // eslint-disable-next-line @next/next/no-img-element -- a local preview of the chosen file
                <img src={preview} alt="" className="h-12 w-12 rounded object-cover" />
              ) : (
                <span aria-hidden="true" className="grid h-12 w-12 place-items-center rounded bg-line/60 text-xl">
                  {isImageFile(file.name) ? "🖼" : "📄"}
                </span>
              )}
              <div className="min-w-0 flex-1 text-sm">
                <p className="truncate font-semibold">{file.name}</p>
                <p className="text-xs text-muted">{fileSize(file.size)}</p>
              </div>
              <button type="button" className={btnSecondary} disabled={sending} onClick={() => setFile(null)}>
                Remove
              </button>
            </div>
            <div className="flex items-end gap-2">
              <input
                type="text"
                value={caption}
                maxLength={MAX_CAPTION}
                aria-label="Caption (optional)"
                placeholder="Add a caption (optional)"
                className="min-h-10 flex-1 rounded-md border border-line bg-surface px-3 py-2 text-sm focus-visible:outline-2 focus-visible:outline-ink"
                onChange={(event) => setCaption(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === "Enter" && !event.nativeEvent.isComposing && isDesktop()) {
                    event.preventDefault();
                    void submitFile();
                  }
                }}
              />
              <button type="button" className={btnPrimary} disabled={sending} onClick={() => void submitFile()}>
                {sending ? "Sending…" : "Send file"}
              </button>
            </div>
          </div>
        ) : (
          <div className="flex items-end gap-2">
            {!web && <AttachButton onPick={pick} />}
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
            <EmojiPicker
              fieldRef={box}
              align="right"
              value={text}
              disabled={sending}
              onChange={(next) => {
                setText(next);
                if (mode === "bot" && next.length > 0) onTyping();
              }}
              buttonClassName="grid h-10 w-10 shrink-0 place-items-center rounded-md border border-line text-muted hover:text-ink disabled:cursor-not-allowed disabled:opacity-60 focus-visible:outline-2 focus-visible:outline-ink"
              popoverClassName="rounded-md border border-line bg-surface p-2 text-ink shadow-lg"
              emojiClassName="rounded hover:bg-line/60 focus-visible:outline-2 focus-visible:outline-ink"
              groupLabelClassName="text-muted"
            />
            <button type="button" className={btnPrimary} disabled={sending || text.trim() === ""} onClick={() => void submit()}>
              Send
            </button>
          </div>
        )
      ) : (
        <div className="flex min-h-0 flex-col rounded-md border border-line bg-surface p-3 text-sm">
          <p className="shrink-0">The 24-hour reply window is closed. WhatsApp only allows an approved template now.</p>
          {picking ? (
            <div className="mt-3 flex min-h-0 flex-1 flex-col">
              <TemplatePicker
                className="min-h-0 flex-1"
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
