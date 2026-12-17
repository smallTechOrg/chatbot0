"use client";
// The open chat: header with mode bar and window timer, the messages, and the composer. Polls every 3 s.
import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { usePoll } from "@/hooks/usePoll";
import { ApiError, inbox, type InboxConversation, type InboxMessage, type InboxTemplateInput, type User } from "@/lib/api";
import { displayName, mergeById, windowState } from "@/lib/inbox";
import { btnSecondary } from "@/components/app/classes";
import ConfirmDialog from "./ConfirmDialog";
import Composer from "./Composer";
import { isImageFile } from "./media";
import EventLine from "./EventLine";
import { dayLabel, sameDayKey } from "./format";
import MessageBubble from "./MessageBubble";
import ModeBar from "./ModeBar";
import WindowTimer from "./WindowTimer";

export const THREAD_POLL_MS = 3000;
export const TICK_MS = 30_000;
export const TAKEOVER_NOTICE = "You took over. The bot is paused until you hand back.";

function errorText(error: unknown, fallback: string): string {
  return error instanceof Error && error.message ? error.message : fallback;
}

export default function Thread({
  conversationId,
  me,
  onBack,
  onConversation,
  onDeleted,
}: {
  conversationId: number;
  me: User;
  onBack: () => void;
  onConversation: (conversation: InboxConversation) => void;
  /** The chat was deleted from here: the page drops it and goes back to the list. */
  onDeleted?: (id: number) => void;
}) {
  const [conversation, setConversation] = useState<InboxConversation | null>(null);
  const [messages, setMessages] = useState<InboxMessage[]>([]);
  const [local, setLocal] = useState<InboxMessage[]>([]);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [reconnecting, setReconnecting] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [handingBack, setHandingBack] = useState(false);
  const [loadingEarlier, setLoadingEarlier] = useState(false);
  const [closedAt, setClosedAt] = useState<{ inbound: string | null } | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [menuOpen, setMenuOpen] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const sinceRef = useRef<string | null>(null);
  const takingOver = useRef(false);
  const localId = useRef(0);
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const prevHeight = useRef<number | null>(null);

  const apply = useCallback(
    (next: InboxConversation) => {
      setConversation(next);
      onConversation(next);
    },
    [onConversation],
  );

  useEffect(() => {
    let alive = true;
    inbox
      .open(conversationId)
      .then((result) => {
        if (!alive) return;
        setConversation(result.conversation);
        setMessages(result.messages);
        setHasMore(result.has_more);
        sinceRef.current = result.since;
        setLoading(false);
      })
      .catch((e: unknown) => {
        if (!alive) return;
        setLoadError(errorText(e, "Couldn't open this chat."));
        setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [conversationId]);

  const poll = useCallback(async () => {
    const since = sinceRef.current;
    if (since === null) return;
    try {
      const result = await inbox.threadChanges(conversationId, since);
      sinceRef.current = result.since;
      setConversation(result.conversation);
      if (result.messages.length > 0) setMessages((current) => mergeById(current, result.messages));
      setReconnecting(false);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        // Deleted (here or by a colleague): the chat is gone for everyone.
        setLoadError("This chat is no longer available.");
        return;
      }
      setReconnecting(true);
      throw e;
    }
  }, [conversationId]);
  usePoll(poll, THREAD_POLL_MS);

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), TICK_MS);
    return () => clearInterval(timer);
  }, []);

  useLayoutEffect(() => {
    const el = scroller.current;
    if (!el) return;
    if (prevHeight.current !== null) {
      el.scrollTop += el.scrollHeight - prevHeight.current;
      prevHeight.current = null;
    } else if (stick.current) {
      el.scrollTop = el.scrollHeight;
    }
  }, [messages, local, loading]);

  const onScroll = () => {
    const el = scroller.current;
    if (el) stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
  };

  const loadEarlier = async () => {
    const oldest = messages[0];
    if (!oldest || loadingEarlier) return;
    setLoadingEarlier(true);
    try {
      const result = await inbox.messages(conversationId, oldest.id);
      prevHeight.current = scroller.current?.scrollHeight ?? null;
      setMessages((current) => mergeById(current, result.messages));
      setHasMore(result.has_more);
    } catch (e) {
      setActionError(errorText(e, "Couldn't load earlier messages."));
    } finally {
      setLoadingEarlier(false);
    }
  };

  const takeover = async (reason: "button" | "typing") => {
    if (takingOver.current) return;
    takingOver.current = true;
    setBusy(true);
    setActionError(null);
    try {
      const result = await inbox.takeover(conversationId, reason);
      apply(result.conversation);
      if (reason === "typing") setNotice(TAKEOVER_NOTICE);
    } catch (e) {
      setActionError(errorText(e, "Couldn't take over this chat."));
    } finally {
      takingOver.current = false;
      setBusy(false);
    }
  };

  const handback = async () => {
    setBusy(true);
    setHandingBack(true);
    setActionError(null);
    try {
      const result = await inbox.handback(conversationId);
      apply(result.conversation);
      setNotice(null);
    } catch (e) {
      setActionError(errorText(e, "Couldn't hand the chat back."));
    } finally {
      setHandingBack(false);
      setBusy(false);
    }
  };

  const organise = async (action: "archive" | "unarchive" | "delete") => {
    setMenuOpen(false);
    setBusy(true);
    setActionError(null);
    try {
      if (action === "delete") {
        await inbox.remove(conversationId);
        setConfirmDelete(false);
        onDeleted?.(conversationId);
      } else {
        const result = await (action === "archive" ? inbox.archive(conversationId) : inbox.unarchive(conversationId));
        apply(result.conversation);
      }
    } catch (e) {
      setActionError(errorText(e, "Couldn't change this chat."));
    } finally {
      setBusy(false);
    }
  };

  const send = async (text: string): Promise<boolean> => {
    setActionError(null);
    const stamp = new Date().toISOString();
    const temp: InboxMessage = {
      id: -(++localId.current),
      conversation_id: conversationId,
      direction: "out",
      sender: "human",
      sender_user_id: me.id,
      sender_name: me.display_name,
      kind: "text",
      body: text,
      event: null,
      template_name: null,
      status: "pending",
      error: null,
      error_code: null,
      hint: null,
      media: null,
      created_at: stamp,
      updated_at: stamp,
    };
    setLocal((current) => [...current, temp]);
    stick.current = true;
    try {
      const result = await inbox.send(conversationId, text);
      setMessages((current) => mergeById(current, [result.message]));
      apply(result.conversation);
      return true;
    } catch (e) {
      setActionError(errorText(e, "Couldn't send the message."));
      if (e instanceof ApiError && e.code === "window_closed") {
        setClosedAt({ inbound: conversation?.last_inbound_at ?? null });
        return true;
      }
      return false;
    } finally {
      setLocal((current) => current.filter((m) => m.id !== temp.id));
    }
  };

  const sendMedia = async (file: File, caption: string): Promise<boolean> => {
    setActionError(null);
    const stamp = new Date().toISOString();
    const temp: InboxMessage = {
      id: -(++localId.current),
      conversation_id: conversationId,
      direction: "out",
      sender: "human",
      sender_user_id: me.id,
      sender_name: me.display_name,
      kind: isImageFile(file.name) ? "image" : "document",
      body: caption || null,
      event: null,
      template_name: null,
      status: "pending",
      error: null,
      error_code: null,
      hint: null,
      media: { url: "", mime: file.type, filename: file.name, size: file.size, status: "pending" },
      created_at: stamp,
      updated_at: stamp,
    };
    setLocal((current) => [...current, temp]);
    stick.current = true;
    try {
      const result = await inbox.sendMedia(conversationId, file, caption);
      setMessages((current) => mergeById(current, [result.message]));
      apply(result.conversation);
      return true;
    } catch (e) {
      setActionError(errorText(e, "Couldn't send the file."));
      if (e instanceof ApiError && e.code === "window_closed") {
        setClosedAt({ inbound: conversation?.last_inbound_at ?? null });
        return true;
      }
      return false;
    } finally {
      setLocal((current) => current.filter((m) => m.id !== temp.id));
    }
  };

  const sendTemplate = async (input: InboxTemplateInput) => {
    const result = await inbox.sendTemplate(conversationId, input);
    stick.current = true;
    setMessages((current) => mergeById(current, [result.message]));
    apply(result.conversation);
    return result;
  };

  if (loading) {
    return (
      <p className="m-auto text-sm text-muted" aria-busy="true">
        Loading chat…
      </p>
    );
  }
  if (loadError || !conversation) {
    return (
      <div className="m-auto space-y-3 p-4 text-center">
        <p role="alert" className="text-sm font-medium text-bad">
          {loadError ?? "Couldn't open this chat."}
        </p>
        <button type="button" className={`${btnSecondary} md:hidden`} onClick={onBack}>
          Chats
        </button>
      </div>
    );
  }

  const web = conversation.channel === "web";
  const win = windowState(conversation.last_inbound_at, now);
  const forcedClosed = closedAt !== null && closedAt.inbound === conversation.last_inbound_at;
  const all = [...messages, ...local];
  let lastDay: number | null = null;

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-readme">
      {confirmDelete && (
        <ConfirmDialog
          title="Delete this chat?"
          message="This hides the chat for everyone on your team. It cannot be brought back from the Inbox."
          confirmLabel="Delete"
          busy={busy}
          error={actionError}
          onConfirm={() => void organise("delete")}
          onCancel={() => setConfirmDelete(false)}
        />
      )}
      <header className="border-b border-line">
        <div className="flex items-center gap-3 px-4 py-3">
          <button type="button" onClick={onBack} aria-label="Chats" className="text-sm font-semibold md:hidden">
            <span aria-hidden="true">←</span> Chats
          </button>
          <div className="min-w-0 flex-1">
            <h2 className="truncate text-base font-bold">{displayName(conversation)}</h2>
            <p className="truncate text-xs text-muted">
              {web
                ? `Website chat · ${conversation.domain_key}`
                : `+${conversation.wa_id} · ${conversation.domain_key} · ${conversation.business_number}`}
            </p>
          </div>
          {!web && (
            <div className="shrink-0 text-right">
              <WindowTimer lastInboundAt={conversation.last_inbound_at} now={now} />
            </div>
          )}
          <div className="relative shrink-0">
            <button
              type="button"
              className={btnSecondary}
              aria-haspopup="menu"
              aria-expanded={menuOpen}
              disabled={busy}
              onClick={() => setMenuOpen(!menuOpen)}
            >
              Actions
            </button>
            {menuOpen && (
              <div role="menu" aria-label="Chat actions" className="absolute right-0 z-20 mt-1 w-40 rounded-md border border-line bg-readme py-1 shadow-lg">
                <button
                  type="button"
                  role="menuitem"
                  className="block w-full px-3 py-2 text-left text-sm hover:bg-surface"
                  onClick={() => void organise(conversation.archived_at ? "unarchive" : "archive")}
                >
                  {conversation.archived_at ? "Restore" : "Archive"}
                </button>
                <button
                  type="button"
                  role="menuitem"
                  className="block w-full px-3 py-2 text-left text-sm text-bad hover:bg-surface"
                  onClick={() => {
                    setMenuOpen(false);
                    setConfirmDelete(true);
                  }}
                >
                  Delete
                </button>
              </div>
            )}
          </div>
        </div>
        {conversation.archived_at && (
          <p className="bg-surface px-4 py-1.5 text-sm text-muted">
            This chat is archived. A new message from the customer brings it back to the list.
          </p>
        )}
        {web && actionError && (
          <p role="alert" className="px-4 py-1.5 text-sm font-medium text-bad">
            {actionError}
          </p>
        )}
        {!web && (
          <ModeBar conversation={conversation} busy={busy} handingBack={handingBack} onTakeover={() => void takeover("button")} onHandback={() => void handback()} />
        )}
      </header>
      {reconnecting && (
        <div role="status" className="bg-gold/20 px-3 py-1 text-center text-xs font-semibold">
          Reconnecting...
        </div>
      )}
      <div ref={scroller} onScroll={onScroll} className="min-h-24 flex-1 overflow-y-auto bg-surface px-4 py-3">
        {hasMore && (
          <div className="mb-2 text-center">
            <button type="button" className={btnSecondary} onClick={() => void loadEarlier()} disabled={loadingEarlier}>
              {loadingEarlier ? "Loading…" : "Load earlier messages"}
            </button>
          </div>
        )}
        {all.length === 0 && <p className="py-6 text-center text-sm text-muted">No messages yet.</p>}
        {all.map((message) => {
          const day = sameDayKey(message.created_at);
          const separator = day !== lastDay;
          lastDay = day;
          return (
            <Fragment key={message.id}>
              {separator && (
                <p className="my-3 text-center text-xs font-semibold text-muted">{dayLabel(message.created_at, now)}</p>
              )}
              {message.direction === "event" ? (
                <EventLine message={message} />
              ) : (
                <MessageBubble message={message} currentUserId={me.id} now={now} />
              )}
            </Fragment>
          );
        })}
      </div>
      {web ? (
        <p className="border-t border-line px-4 py-3 text-sm text-muted">Replying to website chats is coming soon.</p>
      ) : (
        <Composer
          mode={conversation.mode}
          windowOpen={win.canSend && !forcedClosed}
          connectionId={conversation.connection_id ?? ""}
          error={actionError}
          notice={conversation.mode === "human" ? notice : null}
          onTyping={() => void takeover("typing")}
          onSend={send}
          onSendTemplate={sendTemplate}
          onSendMedia={sendMedia}
        />
      )}
    </div>
  );
}
