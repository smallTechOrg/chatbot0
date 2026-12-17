"use client";
// One enquiry as a card: the action first (what to do), then who, what it was about, and the controls.
import Link from "next/link";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { btnPrimary } from "@/components/app/classes";
import { enquiries as api, type ActionKind, type Enquiry, type EnquiryEvent, type EnquiryState } from "@/lib/api";
import { actionAge, actionText, BADGE_LABEL, cardName, hasSummary, relativeTime, STATE_LABEL, stamp, stateLabel } from "@/lib/enquiries";
import {
  ArchiveIcon,
  ArrowIcon,
  BanIcon,
  BotIcon,
  CheckCircleIcon,
  ChatIcon,
  ChevronDownIcon,
  ClockIcon,
  CopyIcon,
  GlobeIcon,
  HandIcon,
  HistoryIcon,
  LockIcon,
  MailIcon,
  NoteIcon,
  PhoneIcon,
  WhatsAppIcon,
} from "./icons";
import Menu, { type MenuItem } from "./Menu";

export type StateTarget = EnquiryState | "not" | "enquiry";

const KIND_STYLE: Record<ActionKind, { strip: string; icon: typeof BotIcon }> = {
  possible_bot: { strip: "bg-bad/12 text-bad", icon: BotIcon },
  person_requested: { strip: "bg-gold/12 text-gold-text", icon: HandIcon },
  reply_waiting: { strip: "bg-gold/12 text-gold-text", icon: ClockIcon },
  ai: { strip: "bg-ink/6 text-ink", icon: ArrowIcon },
  none: { strip: "text-muted", icon: CheckCircleIcon },
};

const pill = "inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold";
const ghost =
  "inline-flex min-h-10 items-center gap-1.5 rounded-md px-2.5 text-sm font-semibold text-muted hover:bg-raised hover:text-ink " +
  "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold aria-expanded:bg-raised aria-expanded:text-ink";

/** A contact detail as a chip: tap to copy it. */
function CopyChip({ kind, value }: { kind: "phone" | "email"; value: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1500);
    return () => clearTimeout(timer);
  }, [copied]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
    } catch {
      // No clipboard permission: the value stays readable on the chip.
    }
  };
  const Icon = copied ? CopyIcon : kind === "phone" ? PhoneIcon : MailIcon;
  return (
    <button
      type="button"
      onClick={copy}
      title={`Copy ${kind === "phone" ? "phone number" : "email"}`}
      aria-label={`Copy ${kind === "phone" ? "phone number" : "email"} ${value}`}
      className="inline-flex max-w-full min-h-7 items-center gap-1.5 rounded-full border border-line px-2.5 py-0.5 text-xs font-medium text-muted hover:border-line-strong hover:text-ink focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold"
    >
      <Icon className="h-3.5 w-3.5" />
      <span className="truncate">{copied ? "Copied" : value}</span>
    </button>
  );
}

/** The summary: up to four lines, then "Show more" (only when it is longer than that). */
function Summary({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  const [overflows, setOverflows] = useState(text.length > 280);
  const ref = useRef<HTMLParagraphElement>(null);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el || open) return;
    const measure = () => setOverflows(el.scrollHeight > el.clientHeight + 1 || (el.clientHeight === 0 && text.length > 280));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(el);
    return () => observer.disconnect();
  }, [text, open]);
  return (
    <div>
      <p ref={ref} className={`whitespace-pre-line text-[15px] leading-relaxed text-ink sm:text-base sm:leading-relaxed ${open ? "" : "line-clamp-4"}`}>
        {text}
      </p>
      {(overflows || open) && (
        <button
          type="button"
          onClick={() => setOpen((v) => !v)}
          aria-expanded={open}
          className="mt-1 text-sm font-semibold text-gold-text underline decoration-gold/60 underline-offset-2 hover:decoration-gold focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold"
        >
          {open ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

function Notes({ enquiry, onSave }: { enquiry: Enquiry; onSave: (notes: string) => Promise<void> }) {
  const [value, setValue] = useState(enquiry.notes);
  const [status, setStatus] = useState<"idle" | "saving" | "saved" | "error">("idle");
  const saved = useRef(enquiry.notes);
  const save = async () => {
    if (value === saved.current) return;
    setStatus("saving");
    try {
      await onSave(value);
      saved.current = value;
      setStatus("saved");
    } catch {
      setStatus("error");
    }
  };
  const id = `notes-${enquiry.session_id}`;
  return (
    <div className="border-t border-line px-4 py-3 sm:px-5">
      <div className="mb-1.5 flex items-center justify-between">
        <label htmlFor={id} className="text-sm font-semibold">
          Notes
        </label>
        <span role="status" className={`text-xs font-medium ${status === "error" ? "text-bad" : "text-muted"}`}>
          {status === "saving" ? "Saving…" : status === "saved" ? "Saved" : status === "error" ? "Could not save. Try again." : ""}
        </span>
      </div>
      <textarea
        id={id}
        rows={3}
        maxLength={5000}
        value={value}
        placeholder="Add a note: what was said on a call, what to do next."
        onChange={(e) => {
          setValue(e.target.value);
          setStatus("idle");
        }}
        onBlur={save}
        className="w-full resize-y rounded-md border border-line-strong bg-readme px-3 py-2 text-sm text-ink placeholder:text-faint focus-visible:outline-2 focus-visible:outline-offset-1 focus-visible:outline-gold"
      />
    </div>
  );
}

function History({ sessionId }: { sessionId: string }) {
  const [events, setEvents] = useState<EnquiryEvent[] | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    let live = true;
    api
      .events(sessionId)
      .then((list) => live && setEvents(list))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, [sessionId]);
  return (
    <div className="border-t border-line px-4 py-3 sm:px-5">
      <h4 className="mb-2 text-sm font-semibold">History</h4>
      {failed ? (
        <p role="alert" className="text-sm text-bad">
          Could not load the history.
        </p>
      ) : events === null ? (
        <p className="text-sm text-muted">Loading history…</p>
      ) : events.length === 0 ? (
        <p className="text-sm text-muted">No changes yet.</p>
      ) : (
        <ol className="space-y-1.5 border-l border-line pl-4">
          {events.map((event) => (
            <li key={event.id} className="relative text-sm">
              <span aria-hidden="true" className="absolute top-[7px] -left-[19px] h-1.5 w-1.5 rounded-full bg-line-strong" />
              <span className="font-medium">{event.label}</span>
              <span className="text-muted"> · {stamp(event.at)}</span>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

export default function EnquiryCard({
  enquiry,
  now,
  selected,
  selecting,
  leaving,
  showTenant,
  onToggleSelect,
  onChange,
  onDelete,
  onSaveNotes,
}: {
  enquiry: Enquiry;
  now: number;
  selected: boolean;
  /** Some card is selected: every checkbox shows. */
  selecting: boolean;
  leaving: boolean;
  showTenant: boolean;
  onToggleSelect: (id: string) => void;
  onChange: (enquiry: Enquiry, target: StateTarget) => void;
  onDelete: (enquiry: Enquiry) => void;
  onSaveNotes: (sessionId: string, notes: string) => Promise<void>;
}) {
  const [notesOpen, setNotesOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const name = cardName(enquiry);
  const notEnquiry = enquiry.is_enquiry === false;
  const open = enquiry.state === "open" && !notEnquiry;
  const kind = open ? enquiry.action.kind : "none";
  const style = KIND_STYLE[kind];
  const Icon = style.icon;
  const age = open ? actionAge(enquiry.action, now) : "";
  const noChat = enquiry.conversation_id === null;
  const chatHref = `/dashboard/inbox/?c=${enquiry.conversation_id}`;
  const Channel = enquiry.channel === "whatsapp" ? WhatsAppIcon : GlobeIcon;
  const channelName = enquiry.channel === "whatsapp" ? "WhatsApp" : "Web";
  const badges: { key: string; label: string; className: string }[] = [];
  if (enquiry.badges.includes("contact_left")) badges.push({ key: "contact", label: BADGE_LABEL.contact_left, className: "bg-ok/15 text-ok" });
  if (enquiry.mode === "human" || enquiry.badges.includes("with_team")) badges.push({ key: "team", label: BADGE_LABEL.with_team, className: "bg-raised text-ink ring-1 ring-line" });
  if (enquiry.badges.includes("unclassified")) badges.push({ key: "unclassified", label: BADGE_LABEL.unclassified, className: "border border-dashed border-line-strong text-muted" });
  if (open && enquiry.action.kind === "possible_bot") badges.push({ key: "bot", label: "Possible bot", className: "bg-bad/15 text-bad" });

  const stateItems: MenuItem[] = notEnquiry
    ? [
        { key: "enquiry", label: "Mark as enquiry", onSelect: () => onChange(enquiry, "enquiry"), icon: <CheckCircleIcon /> },
        { key: "delete", label: "Delete…", onSelect: () => onDelete(enquiry), danger: true, divider: true },
      ]
    : [
        { key: "open", label: "Open", current: enquiry.state === "open", onSelect: () => onChange(enquiry, "open"), icon: <ArrowIcon /> },
        { key: "closed", label: "Closed", current: enquiry.state === "closed", onSelect: () => onChange(enquiry, "closed"), icon: <LockIcon /> },
        { key: "archived", label: "Archived", current: enquiry.state === "archived", onSelect: () => onChange(enquiry, "archived"), icon: <ArchiveIcon /> },
        { key: "not", label: "Not an enquiry", onSelect: () => onChange(enquiry, "not"), icon: <BanIcon />, divider: true },
        { key: "delete", label: "Delete…", onSelect: () => onDelete(enquiry), danger: true },
      ];

  return (
    <li className={`grid transition-[grid-template-rows,opacity] duration-200 ease-out motion-reduce:transition-none ${leaving ? "grid-rows-[0fr] opacity-0" : "grid-rows-[1fr] opacity-100"}`}>
      <div className={`min-h-0 ${leaving ? "overflow-hidden" : ""}`}>
        <div className="pb-3">
          <article
            data-card
            data-id={enquiry.session_id}
            tabIndex={0}
            aria-label={`${name}. ${open ? actionText(enquiry.action, now) : stateLabel(enquiry)}`}
            className={`group relative rounded-xl border bg-surface transition-colors focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold ${
              selected ? "border-gold" : "border-line hover:border-line-strong"
            }`}
          >
            {/* the action: what the business has to do, first */}
            <div className={`flex items-center gap-2.5 rounded-t-[11px] px-4 py-2.5 sm:px-5 ${style.strip} ${open ? "" : "border-b border-line/60"}`}>
              <input
                type="checkbox"
                checked={selected}
                onChange={() => onToggleSelect(enquiry.session_id)}
                aria-label={`Select ${name}`}
                className={`h-[18px] w-[18px] shrink-0 cursor-pointer accent-gold transition-opacity ${
                  selected || selecting ? "opacity-100" : "opacity-100 md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100 md:group-focus-within:opacity-100"
                }`}
              />
              {open ? (
                <>
                  <Icon className="h-[18px] w-[18px]" />
                  <p className="min-w-0 flex-1 text-sm leading-snug font-semibold sm:text-[15px]">{actionText(enquiry.action, now)}</p>
                  {age && <span className="shrink-0 text-xs font-medium opacity-80">{age}</span>}
                </>
              ) : (
                <>
                  {notEnquiry ? <BanIcon className="h-4 w-4" /> : enquiry.state === "archived" ? <ArchiveIcon className="h-4 w-4" /> : <LockIcon className="h-4 w-4" />}
                  <p className="min-w-0 flex-1 text-sm font-semibold">{stateLabel(enquiry)}</p>
                </>
              )}
            </div>

            <div className="space-y-3 px-4 pt-4 pb-3 sm:px-5">
              <div>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                  <h3 className="min-w-0 text-base font-bold break-words">{name}</h3>
                  {enquiry.contact.phone && <CopyChip kind="phone" value={enquiry.contact.phone} />}
                  {enquiry.contact.email && <CopyChip kind="email" value={enquiry.contact.email} />}
                </div>
                <p className="mt-1 flex flex-wrap items-center gap-x-1.5 text-[13px] text-muted">
                  <Channel className="h-3.5 w-3.5" />
                  <span className="sr-only">{channelName}: </span>
                  <span>{enquiry.site || channelName}</span>
                  {showTenant && enquiry.tenant && <span>· {enquiry.tenant}</span>}
                  <span aria-hidden="true">·</span>
                  <time dateTime={enquiry.last_message_at} title={new Date(enquiry.last_message_at).toLocaleString()}>
                    {relativeTime(enquiry.last_message_at, now)}
                  </time>
                </p>
              </div>

              {hasSummary(enquiry) ? <Summary text={enquiry.summary} /> : <p className="text-[15px] text-faint italic">Summary coming soon</p>}

              {enquiry.update && (
                <div className="border-l-2 border-gold/70 pl-3">
                  <p className="text-xs font-semibold text-muted">Update{enquiry.update.at ? ` · ${relativeTime(enquiry.update.at, now)}` : ""}</p>
                  <p className="mt-0.5 text-sm leading-relaxed text-ink">{enquiry.update.text}</p>
                </div>
              )}

              {badges.length > 0 && (
                <ul className="flex flex-wrap gap-1.5" aria-label="Badges">
                  {badges.map((b) => (
                    <li key={b.key} className={`${pill} ${b.className}`}>
                      {b.label}
                    </li>
                  ))}
                </ul>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2 px-4 pb-4 sm:px-5">
              {noChat ? (
                <span title="This enquiry has no chat in the Inbox yet" className="inline-flex">
                  <button type="button" disabled className={btnPrimary}>
                    <ChatIcon className="mr-1.5 h-4 w-4" />
                    Open chat
                  </button>
                </span>
              ) : (
                <Link href={chatHref} className={btnPrimary}>
                  <ChatIcon className="mr-1.5 h-4 w-4" />
                  Open chat
                </Link>
              )}
              <Menu
                label={`Change state of ${name}, now ${stateLabel(enquiry)}`}
                placement="up"
                items={stateItems}
                triggerClassName="inline-flex min-h-10 items-center gap-1.5 rounded-md border border-outline px-3 text-sm font-semibold hover:bg-raised focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-gold"
                trigger={
                  <>
                    {notEnquiry ? "Not an enquiry" : STATE_LABEL[enquiry.state]}
                    <ChevronDownIcon className="h-4 w-4 text-muted" />
                  </>
                }
              />
              <span className="ml-auto flex items-center gap-1">
                <button type="button" className={ghost} aria-expanded={notesOpen} onClick={() => setNotesOpen((v) => !v)}>
                  <NoteIcon className="h-4 w-4" />
                  Notes
                  {enquiry.notes.trim() && <span aria-label="has a note" className="h-1.5 w-1.5 rounded-full bg-gold" />}
                </button>
                <button type="button" className={ghost} aria-expanded={historyOpen} onClick={() => setHistoryOpen((v) => !v)}>
                  <HistoryIcon className="h-4 w-4" />
                  History
                </button>
              </span>
            </div>

            {notesOpen && <Notes enquiry={enquiry} onSave={(notes) => onSaveNotes(enquiry.session_id, notes)} />}
            {historyOpen && <History sessionId={enquiry.session_id} />}
          </article>
        </div>
      </div>
    </li>
  );
}
