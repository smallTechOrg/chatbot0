"use client";

import { useCallback, useEffect, useState } from "react";
import { ApiError, whatsapp, type MessageTemplate, type OutboundMessage, type WhatsAppConnection } from "@/lib/api";
import { alertError, alertOk, btnSecondary, input, label } from "./classes";

/** accepted = Meta took it; sent, delivered and read follow from its webhook; failed carries Meta's reason. */
export const STATUS_TEXT: Record<string, string> = {
  accepted: "Accepted by Meta",
  sent: "Sent",
  delivered: "Delivered",
  read: "Read",
  failed: "Failed",
};

/** A message still waiting for Meta's next update. */
export function isPending(status: string): boolean {
  return status === "accepted" || status === "sent";
}

export const REFRESH_MS = 10_000;

const keyOf = (t: MessageTemplate) => `${t.name}|${t.language}`;

function errorText(err: unknown, fallback: string): string {
  return err instanceof ApiError ? err.message : fallback;
}

/** "Not sent: <reason>." plus Meta's plain-words hint when there is one. */
export function notSentText(error?: string | null, hint?: string | null): string {
  const reason = (error ?? "").trim().replace(/[.\s]+$/, "") || "unknown error";
  const advice = (hint ?? "").trim();
  return advice ? `Not sent: ${reason}. ${advice}` : `Not sent: ${reason}.`;
}

/** Send an approved message template to one number, and watch what happens to the messages sent from this number. */
export default function OutreachPanel({ connection, onChanged }: { connection: WhatsAppConnection; onChanged?: () => void }) {
  const id = connection.id;
  const [templates, setTemplates] = useState<MessageTemplate[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [chosen, setChosen] = useState("");
  const [values, setValues] = useState<string[]>([]);
  const [to, setTo] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ ok: boolean; text: string } | null>(null);
  const [outbound, setOutbound] = useState<OutboundMessage[]>([]);
  const [waba, setWaba] = useState(connection.waba_id ?? "");

  const loadTemplates = useCallback(async () => {
    setLoadError(null);
    try {
      setTemplates((await whatsapp.templates(id)).templates);
    } catch (err) {
      setTemplates([]);
      setLoadError(errorText(err, "Could not load the templates."));
    }
  }, [id]);

  const loadOutbound = useCallback(async () => {
    try {
      setOutbound((await whatsapp.outbound(id)).outbound);
    } catch {
      /* the list is a convenience: keep what is shown */
    }
  }, [id]);

  useEffect(() => {
    void loadTemplates();
    void loadOutbound();
  }, [loadTemplates, loadOutbound]);

  const waiting = outbound.some((m) => isPending(m.status));
  useEffect(() => {
    if (!waiting) return;
    const timer = setInterval(() => void loadOutbound(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [waiting, loadOutbound]);

  const template = templates?.find((t) => keyOf(t) === chosen) ?? null;
  const headerCount = template?.header_params ?? 0;

  const choose = (key: string) => {
    setChosen(key);
    const t = templates?.find((x) => keyOf(x) === key);
    setValues(Array((t?.header_params ?? 0) + (t?.body_params ?? 0)).fill(""));
  };
  const setValue = (index: number, value: string) => setValues(values.map((v, i) => (i === index ? value : v)));

  const send = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!template) return;
    setBusy(true);
    setNotice(null);
    try {
      const { result } = await whatsapp.sendTemplate(id, {
        to,
        template: template.name,
        language: template.language,
        header_params: values.slice(0, headerCount),
        body_params: values.slice(headerCount),
      });
      setNotice(
        result.ok
          ? { ok: true, text: `Accepted by Meta for ${result.to}. Delivery status updates below.` }
          : { ok: false, text: notSentText(result.error, result.hint) },
      );
    } catch (err) {
      setNotice({ ok: false, text: errorText(err, "That did not work. Please try again.") });
    } finally {
      setBusy(false);
      void loadOutbound();
    }
  };

  const saveWaba = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await whatsapp.update(id, { waba_id: waba });
      setNotice({ ok: true, text: "Saved the WhatsApp Business Account ID." });
      onChanged?.();
      await loadTemplates();
    } catch (err) {
      setNotice({ ok: false, text: errorText(err, "Could not save the ID.") });
    }
  };

  return (
    <div className="space-y-3 border-t border-line pt-4" aria-label="Send a template">
      <h3 className="text-sm font-bold">Send a template</h3>
      <p className="text-xs text-muted">
        Templates reach people who have not written to this number in the last 24 hours. When they reply, the agent carries on the chat.
      </p>

      <form onSubmit={saveWaba} className="flex flex-wrap items-end gap-3">
        <div className="min-w-56 flex-1">
          <label className={label} htmlFor={`waba-${id}`}>WhatsApp Business Account ID</label>
          <input id={`waba-${id}`} className={`${input} font-mono`} inputMode="numeric" value={waba} onChange={(e) => setWaba(e.target.value)} />
        </div>
        <button type="submit" className={btnSecondary} disabled={!waba.trim() || waba.trim() === (connection.waba_id ?? "")}>
          Save ID
        </button>
        {!connection.waba_id && <p className="basis-full text-xs text-muted">Not found automatically. In WhatsApp Manager it is under Account tools, or on the API Setup page.</p>}
      </form>

      {loadError && (
        <p role="alert" className={alertError}>
          {loadError}
        </p>
      )}

      {templates && templates.length > 0 && (
        <form onSubmit={send} className="space-y-3">
          <div>
            <label className={label} htmlFor={`tpl-${id}`}>Template</label>
            <select id={`tpl-${id}`} className={input} value={chosen} onChange={(e) => choose(e.target.value)} required>
              <option value="">Choose a template</option>
              {templates.map((t) => (
                <option key={keyOf(t)} value={keyOf(t)} disabled={!t.sendable}>
                  {t.name} ({t.language}){t.sendable ? "" : ` - ${t.status === "APPROVED" ? "not supported" : t.status}`}
                </option>
              ))}
            </select>
          </div>
          {template && (
            <>
              <p className="whitespace-pre-line rounded-md border border-line px-3 py-2 text-sm text-muted">
                {[template.header, template.body, template.footer].filter(Boolean).join("\n\n")}
              </p>
              {values.map((value, i) => {
                const inHeader = i < headerCount;
                const n = inHeader ? i + 1 : i - headerCount + 1;
                const name = `${inHeader ? "Header" : "Body"} value {{${n}}}`;
                return (
                  <div key={name}>
                    <label className={label} htmlFor={`param-${id}-${i}`}>{name}</label>
                    <input id={`param-${id}-${i}`} className={input} value={value} onChange={(e) => setValue(i, e.target.value)} required />
                  </div>
                );
              })}
            </>
          )}
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-56 flex-1">
              <label className={label} htmlFor={`tpl-to-${id}`}>Recipient (with country code)</label>
              <input id={`tpl-to-${id}`} className={input} placeholder="919876543210" inputMode="tel" value={to} onChange={(e) => setTo(e.target.value)} required />
            </div>
            <button type="submit" className={btnSecondary} disabled={busy || !template}>
              Send template
            </button>
          </div>
        </form>
      )}
      {templates && templates.length === 0 && !loadError && <p className="text-sm text-muted">This account has no templates yet. Create one in WhatsApp Manager.</p>}

      {notice && (
        <p role={notice.ok ? "status" : "alert"} className={notice.ok ? alertOk : alertError}>
          {notice.text}
        </p>
      )}

      <div>
        <h4 className="text-sm font-semibold">Recent outbound</h4>
        {outbound.length === 0 ? (
          <p className="text-sm text-muted">Nothing sent from this number yet.</p>
        ) : (
          <ul className="mt-1 space-y-1 text-sm">
            {outbound.map((m) => (
              <li key={m.id}>
                <span className="font-mono">+{m.to}</span> · {m.template ?? "Test message"} ·{" "}
                <span className={m.status === "failed" ? "font-semibold text-bad" : ""}>{STATUS_TEXT[m.status] ?? m.status}</span>
                {m.error && <span className="text-bad"> · {m.error}</span>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}
