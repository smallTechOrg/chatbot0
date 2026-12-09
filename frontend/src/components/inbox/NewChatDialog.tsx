"use client";
// "New chat": choose the WhatsApp number to write from and the number to write to, then send a template.
// When that number already has a chat with this business number, the template goes into that chat.
import { useEffect, useId, useState } from "react";
import { alertError, btnPrimary, btnSecondary, input, label as labelClass } from "@/components/app/classes";
import { inbox, whatsapp, type InboxConversation, type InboxMessage, type WhatsAppConnection } from "@/lib/api";
import { normalizeRecipient, RECIPIENT_ERROR, RECIPIENT_PLACEHOLDER } from "@/lib/inbox";
import TemplatePicker from "./TemplatePicker";

type StartResult = { conversation: InboxConversation; message: InboxMessage };

function connectionName(c: WhatsAppConnection): string {
  const number = c.display_number || c.phone_number_id;
  return c.verified_name ? `${number} - ${c.verified_name}` : number;
}

export default function NewChatDialog({
  onClose,
  onOpened,
}: {
  onClose: () => void;
  /** Called with the chat to show: after a successful send, or from "Open chat" after a refusal. */
  onOpened: (conversation: InboxConversation) => void;
}) {
  const uid = useId();
  const [connections, setConnections] = useState<WhatsAppConnection[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [touched, setTouched] = useState(false);
  const [refused, setRefused] = useState<StartResult | null>(null);

  useEffect(() => {
    let alive = true;
    whatsapp
      .list()
      .then((result) => {
        if (!alive) return;
        const usable = result.connections.filter((c) => !!c.waba_id);
        setConnections(usable);
        if (usable.length === 1) setFrom(usable[0].id);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setConnections([]);
        setLoadError(e instanceof Error && e.message ? e.message : "Could not load your WhatsApp numbers.");
      });
    return () => {
      alive = false;
    };
  }, []);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);

  const digits = normalizeRecipient(to);
  const toError = touched && to.trim() !== "" && digits === null ? RECIPIENT_ERROR : null;

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-ink/40 md:items-center">
      <div
        role="dialog"
        aria-modal="true"
        aria-label="New chat"
        className="flex max-h-[100dvh] w-full flex-col rounded-t-2xl bg-readme p-4 shadow-xl md:max-h-[90dvh] md:max-w-xl md:rounded-2xl"
      >
        <div className="mb-3 flex shrink-0 items-center">
          <h2 className="flex-1 text-lg font-bold">New chat</h2>
          <button type="button" className={btnSecondary} onClick={onClose}>
            Close
          </button>
        </div>

        {connections === null && (
          <p className="text-sm text-muted" aria-busy="true">
            Loading numbers…
          </p>
        )}
        {loadError && (
          <p role="alert" className={alertError}>
            {loadError}
          </p>
        )}
        {connections && connections.length === 0 && !loadError && (
          <p className="text-sm text-muted">
            No WhatsApp number can send templates yet. Add its WhatsApp Business Account ID on the WhatsApp page.
          </p>
        )}
        {connections && connections.length > 0 && (
          <div className="flex min-h-0 flex-1 flex-col gap-3">
            <div className="shrink-0">
              <label className={labelClass} htmlFor={`${uid}-from`}>
                From
              </label>
              <select id={`${uid}-from`} className={input} value={from} onChange={(e) => setFrom(e.target.value)}>
                <option value="">Choose a number</option>
                {connections.map((c) => (
                  <option key={c.id} value={c.id}>
                    {connectionName(c)}
                  </option>
                ))}
              </select>
            </div>
            <div className="shrink-0">
              <label className={labelClass} htmlFor={`${uid}-to`}>
                To
              </label>
              <input
                id={`${uid}-to`}
                className={input}
                inputMode="tel"
                placeholder={RECIPIENT_PLACEHOLDER}
                value={to}
                onChange={(e) => setTo(e.target.value)}
                onBlur={() => setTouched(true)}
                aria-invalid={toError !== null}
              />
              {toError && (
                <p role="alert" className="mt-1 text-sm font-medium text-bad">
                  {toError}
                </p>
              )}
            </div>
            {from ? (
              <TemplatePicker<StartResult>
                connectionId={from}
                className="min-h-0 flex-1"
                canSubmit={digits !== null}
                submit={(template) => inbox.startChat({ ...template, connection_id: from, to: digits ?? "" })}
                onSent={(result) => onOpened(result.conversation)}
                onFailed={setRefused}
              />
            ) : (
              <p className="text-sm text-muted">Choose the number to write from, then pick a template.</p>
            )}
            {refused && (
              <div className="flex shrink-0 items-center gap-2">
                <p className="flex-1 text-sm text-muted">The chat was created, but WhatsApp did not deliver this message.</p>
                <button type="button" className={btnPrimary} onClick={() => onOpened(refused.conversation)}>
                  Open chat
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
