"use client";
// Pick an approved template for one WhatsApp number, fill its values, see the text the person will get, and send it.
// Used by the composer (window closed) and by the New chat dialog. A Meta refusal is shown here in plain words.
import { useCallback, useEffect, useId, useState } from "react";
import {
  alertError,
  btnPrimary,
  btnSecondary,
  input,
  label as labelClass,
} from "@/components/app/classes";
import {
  ApiError,
  whatsapp,
  type InboxMessage,
  type InboxTemplateInput,
  type MessageTemplate,
} from "@/lib/api";
import { MARKETING_NOTE, renderTemplate, statusLabel } from "@/lib/inbox";

const keyOf = (t: MessageTemplate) => `${t.name}|${t.language}`;

/** Sendable templates first; otherwise the server's order. */
export function sortTemplates(templates: MessageTemplate[]): MessageTemplate[] {
  return [
    ...templates.filter((t) => t.sendable),
    ...templates.filter((t) => !t.sendable),
  ];
}

export function isMarketing(
  template: Pick<MessageTemplate, "category">,
): boolean {
  return template.category.toUpperCase() === "MARKETING";
}

function unusableReason(t: MessageTemplate): string {
  return (
    t.problem ||
    (t.status === "APPROVED"
      ? "This template cannot be sent from here."
      : `Not approved yet (${t.status}).`)
  );
}

export default function TemplatePicker<R extends { message: InboxMessage }>({
  connectionId,
  submit,
  onSent,
  onFailed,
  onCancel,
  canSubmit = true,
  className = "max-h-[70dvh]",
}: {
  /** The WhatsApp number (connection) whose templates are listed. */
  connectionId: string;
  /** Sends the chosen template; a Meta refusal must resolve (message.status "failed"), other errors reject. */
  submit: (input: InboxTemplateInput) => Promise<R>;
  /** The send was accepted. */
  onSent: (result: R) => void;
  /** Meta refused it: the reason stays visible here. */
  onFailed?: (result: R) => void;
  onCancel?: () => void;
  /** False while the surrounding form is incomplete (for example no valid number yet). */
  canSubmit?: boolean;
  /** Sizing from the surrounding layout. The form is a column: the middle scrolls, the actions stay visible. */
  className?: string;
}) {
  const uid = useId();
  const [templates, setTemplates] = useState<MessageTemplate[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [chosen, setChosen] = useState("");
  const [values, setValues] = useState<string[]>([]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [refusal, setRefusal] = useState<InboxMessage | null>(null);

  const load = useCallback(async () => {
    setTemplates(null);
    setLoadError(null);
    setChosen("");
    setValues([]);
    try {
      setTemplates(
        sortTemplates((await whatsapp.templates(connectionId)).templates),
      );
    } catch (e) {
      setTemplates([]);
      setLoadError(
        e instanceof ApiError ? e.message : "Could not load the templates.",
      );
    }
  }, [connectionId]);

  useEffect(() => {
    void load();
  }, [load]);

  const template = templates?.find((t) => keyOf(t) === chosen) ?? null;
  const headerCount = template?.header_params ?? 0;
  const bodyCount = template?.body_params ?? 0;
  const filled =
    values.length === headerCount + bodyCount &&
    values.every((v) => v.trim() !== "");

  const choose = (t: MessageTemplate) => {
    setChosen(keyOf(t));
    setValues(Array(t.header_params + t.body_params).fill(""));
    setError(null);
    setRefusal(null);
  };
  const setValue = (index: number, value: string) =>
    setValues((current) => current.map((v, i) => (i === index ? value : v)));

  const placeholders = (items: string[], names: string[] | undefined) =>
    items.map((v, i) => (v.trim() === "" ? `{{${names?.[i] ?? i + 1}}}` : v));
  const preview = template
    ? renderTemplate(
        template,
        placeholders(values.slice(0, headerCount), template.header_names),
        placeholders(values.slice(headerCount), template.body_names),
      )
    : "";

  const send = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!template || !filled || !canSubmit || sending) return;
    setSending(true);
    setError(null);
    setRefusal(null);
    try {
      const result = await submit({
        template: template.name,
        language: template.language,
        header_params: values.slice(0, headerCount).map((v) => v.trim()),
        body_params: values.slice(headerCount).map((v) => v.trim()),
      });
      if (result.message.status === "failed") {
        setRefusal(result.message);
        onFailed?.(result);
      } else {
        onSent(result);
      }
    } catch (e) {
      setError(
        e instanceof Error && e.message
          ? e.message
          : "Could not send the template. Please try again.",
      );
    } finally {
      setSending(false);
    }
  };

  const refusalLabel = refusal ? statusLabel(refusal, Date.now()) : null;

  return (
    <form
      onSubmit={send}
      className={`flex min-h-0 min-w-0 flex-col gap-3 ${className}`}
      aria-label="Choose a template"
    >
      <div
        data-testid="template-scroll"
        className="min-h-0 flex-1 space-y-3 overflow-y-auto"
      >
        {templates === null && (
          <p className="text-sm text-muted" aria-busy="true">
            Loading templates…
          </p>
        )}
        {loadError && (
          <div className="space-y-2">
            <p role="alert" className={alertError}>
              {loadError}
            </p>
            <button
              type="button"
              className={btnSecondary}
              onClick={() => void load()}
            >
              Try again
            </button>
          </div>
        )}
        {templates && templates.length === 0 && !loadError && (
          <p className="text-sm text-muted">
            This number has no templates yet. Create one in WhatsApp Manager.
          </p>
        )}
        {templates && templates.length > 0 && (
          <ul
            aria-label="Templates"
            className={`${template ? "max-h-[16dvh]" : "max-h-[30dvh]"} space-y-1 overflow-y-auto`}
          >
            {templates.map((t) => {
              const selected = keyOf(t) === chosen;
              return (
                <li key={keyOf(t)}>
                  <button
                    type="button"
                    disabled={!t.sendable}
                    aria-pressed={selected}
                    onClick={() => choose(t)}
                    className={`block w-full rounded-md border px-3 py-2 text-left text-sm focus-visible:outline-2 focus-visible:outline-ink ${
                      selected ? "border-ink bg-surface" : "border-line"
                    } ${t.sendable ? "hover:bg-surface" : "cursor-not-allowed opacity-60"}`}
                  >
                    <span className="block break-words font-semibold">
                      {t.name}{" "}
                      <span className="font-normal text-muted">
                        ({t.language}, {t.category})
                      </span>
                    </span>
                    <span className="block truncate text-xs text-muted">
                      {t.body || t.header}
                    </span>
                    {!t.sendable && (
                      <span className="mt-1 block text-xs font-medium text-bad">
                        {unusableReason(t)}
                      </span>
                    )}
                  </button>
                </li>
              );
            })}
          </ul>
        )}

        {template && (
          <>
            {isMarketing(template) && (
              <p
                role="note"
                className="rounded-md border border-line bg-surface px-3 py-2 text-xs text-muted"
              >
                {MARKETING_NOTE}
              </p>
            )}
            {values.map((value, i) => {
              const inHeader = i < headerCount;
              const placeholder = (inHeader ? template.header_names : template.body_names)?.[inHeader ? i : i - headerCount];
              const name = template.named && placeholder
                ? inHeader
                  ? `${placeholder} (header)`
                  : placeholder
                : `${inHeader ? "Header" : "Body"} value ${inHeader ? i + 1 : i - headerCount + 1}`;
              return (
                <div key={name}>
                  <label className={labelClass} htmlFor={`${uid}-${i}`}>
                    {name}
                  </label>
                  <input
                    id={`${uid}-${i}`}
                    className={input}
                    value={value}
                    onChange={(e) => setValue(i, e.target.value)}
                  />
                </div>
              );
            })}
            <div>
              <p className={labelClass}>Preview</p>
              <p
                data-testid="template-preview"
                className="whitespace-pre-wrap break-words rounded-md border border-line bg-bubble-out px-3 py-2 text-sm"
              >
                {preview}
              </p>
            </div>
          </>
        )}

        {error && (
          <p role="alert" className={alertError}>
            {error}
          </p>
        )}
        {refusalLabel && (
          <div role="alert" className={alertError}>
            <p>{refusalLabel.text}</p>
            {refusalLabel.hint && (
              <p className="mt-1 font-normal text-muted">{refusalLabel.hint}</p>
            )}
          </div>
        )}
      </div>

      <div className="flex shrink-0 flex-wrap gap-2">
        <button
          type="submit"
          className={btnPrimary}
          disabled={!template || !filled || !canSubmit || sending}
        >
          {sending ? "Sending…" : "Send template"}
        </button>
        {onCancel && (
          <button type="button" className={btnSecondary} onClick={onCancel}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
