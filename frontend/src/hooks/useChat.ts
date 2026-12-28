"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { fetchHistory, fetchUpdates, sendChat, type TeamUpdate } from "@/lib/api";
import { notifyParentFirstInteraction, track } from "@/lib/analytics";
import { loadSession } from "@/lib/session";
import { usePoll } from "./usePoll";

export type Sender = "You" | "Bot" | "Team" | "Error";

export interface Message {
  sender: Sender;
  text: string;
  /** The first name of the team member, for a "Team" message. */
  name?: string;
  /** The server's message id (a team or bot message that came by polling or in the reply), to show each once. */
  id?: number;
}

/** Who has the chat, as the widget shows it. */
export interface Handler {
  human: boolean;
  /** First name of the team member, when known. */
  agent: string | null;
}

export const REQUEST_TIMEOUT_MS = 20 * 1000;
/** How often an open widget asks for a team member's replies. One short read; paused when hidden or closed. */
export const UPDATES_INTERVAL_MS = 3000;
const MAX_ROUNDS = 5; // a long backlog arrives in pages; never loop for ever

function fromUpdate(update: TeamUpdate): Message {
  return update.sender === "team"
    ? { sender: "Team", text: update.content, name: update.name ?? undefined, id: update.id }
    : { sender: "Bot", text: update.content, id: update.id };
}

/**
 * The chat state of the widget. `hostWebsite` is the origin of the page the widget sits on; it goes to
 * /chat and /history as `?origin=` so the backend picks that site's prompts ("" outside the widget).
 */
export function useChat(hostWebsite: string = "", open: boolean = true) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [isClient, setIsClient] = useState(false);
  const [isBotProcessing, setBotProcessing] = useState(true); // true until the history has loaded
  const chatBoxText = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const sessionId = useRef("");
  const messageCount = useRef(0);
  const cursor = useRef(0); // the newest server message id this widget has seen
  const seen = useRef(new Set<number>());
  const [handler, setHandler] = useState<Handler>({ human: false, agent: null });
  const [watching, setWatching] = useState(true); // false: this session has no conversation yet, nothing to poll
  const page = hostWebsite ? ("embed" as const) : ("chat" as const);

  useEffect(() => {
    setIsClient(true);
    const init = async () => {
      try {
        sessionId.current = loadSession();
        const result = await fetchHistory(sessionId.current, hostWebsite);
        if (result.ok) {
          const loaded = result.history.map(
            (h): Message =>
              h.sender === "team"
                ? { sender: "Team", text: h.content, name: h.name }
                : { sender: h.type === "human" ? "You" : "Bot", text: h.content },
          );
          cursor.current = result.lastId;
          setMessages(loaded);
          messageCount.current = loaded.length;
          track("chat_history_loaded", { message_count: loaded.length, session_id: sessionId.current, page });
        } else {
          console.error("Unexpected status from /history", result.status);
        }
      } catch (err) {
        console.error("Failed to initialize chat history", err);
      } finally {
        setBotProcessing(false);
      }
    };
    void init();
  }, [hostWebsite, page]);

  /** Add messages the server sent, each once (a poll and a reply can carry the same one). */
  const addServerMessages = useCallback((updates: TeamUpdate[]) => {
    const fresh = updates.filter((u) => !seen.current.has(u.id));
    for (const u of updates) {
      seen.current.add(u.id);
      cursor.current = Math.max(cursor.current, u.id);
    }
    if (fresh.length) setMessages((prev) => [...prev, ...fresh.map(fromUpdate)]);
  }, []);

  // A team member's replies (and the bot's, after a hand back): while the widget is open and the tab visible,
  // and not while a message is in flight (its reply carries what is new). Stops for a session with no conversation
  // and on a client error; backs off on a failure (usePoll).
  const pollUpdates = useCallback(async () => {
    for (let round = 0; round < MAX_ROUNDS; round++) {
      const result = await fetchUpdates(sessionId.current, hostWebsite, cursor.current);
      if (!result.ok) {
        if (result.status >= 400 && result.status < 500) setWatching(false);
        else throw new Error(`updates ${result.status}`);
        return;
      }
      if (!result.active) {
        setWatching(false);
        return;
      }
      addServerMessages(result.messages);
      cursor.current = Math.max(cursor.current, result.lastId);
      setHandler((prev) => (prev.human === (result.mode === "human") && prev.agent === result.agent ? prev : { human: result.mode === "human", agent: result.agent }));
      if (!result.more) return;
    }
  }, [addServerMessages, hostWebsite]);
  usePoll(pollUpdates, UPDATES_INTERVAL_MS, open && watching && !isBotProcessing);

  // Keep the newest message in view, and the cursor in the input once the bot has answered.
  useEffect(() => {
    if (chatBoxText.current) chatBoxText.current.scrollTop = chatBoxText.current.scrollHeight;
    if (!isBotProcessing) inputRef.current?.focus();
  }, [messages, isBotProcessing]);

  /** One visitor message, from the form or from the host page (embed.js). */
  const sendText = useCallback(
    async (text: string) => {
      const userMsg = text.trim();
      if (!userMsg || isBotProcessing) return;

      track("chat_message_sent", {
        message_length: userMsg.length,
        session_id: sessionId.current,
        is_first_message: messageCount.current === 0,
        page,
      });
      messageCount.current++;
      notifyParentFirstInteraction(sessionId.current);
      setMessages((prev) => [...prev, { sender: "You", text: userMsg }]);
      setInput("");
      setBotProcessing(true);
      const started = performance.now();
      const controller = new AbortController();
      const timeout = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      try {
        const reply = await sendChat(userMsg, sessionId.current, hostWebsite, controller.signal);
        track("chat_message_received", {
          response_length: (reply.success ? reply.response : reply.error)?.length ?? 0,
          session_id: sessionId.current,
          success: !!reply.success,
          page,
        });
        track("api_latency", {
          endpoint: "/chat",
          duration_ms: Math.round(performance.now() - started),
          status: reply.status,
          method: "POST",
        });
        setWatching(true); // the visitor's message started a conversation: now there is something to poll for
        if (reply.success && reply.human) {
          // A person has the chat: no bot reply. The team's answer arrives by polling.
          setHandler((prev) => ({ human: true, agent: prev.agent }));
        } else if (reply.success && typeof reply.message_id === "number" && seen.current.has(reply.message_id)) {
          // a poll already delivered this reply
        } else {
          if (reply.success && typeof reply.message_id === "number") {
            seen.current.add(reply.message_id);
            cursor.current = Math.max(cursor.current, reply.message_id);
          }
          setMessages((prev) => [
            ...prev,
            reply.success
              ? { sender: "Bot", text: reply.response ?? "", id: reply.message_id }
              : { sender: "Error", text: reply.error || "Something went wrong." },
          ]);
          if (reply.success) setHandler((prev) => (prev.human ? { human: false, agent: null } : prev));
        }
      } catch (err) {
        const timedOut = (err as Error).name === "AbortError";
        track("chat_error", { error_type: timedOut ? "timeout" : "network", session_id: sessionId.current, page });
        setMessages((prev) => [
          ...prev,
          { sender: "Error", text: timedOut ? "Request timed out. Please try again." : "Network or server issue." },
        ]);
      } finally {
        clearTimeout(timeout);
        setBotProcessing(false);
      }
    },
    [hostWebsite, isBotProcessing, page],
  );

  const sendMessage = useCallback(
    (e: React.FormEvent) => {
      e.preventDefault();
      return sendText(input);
    },
    [input, sendText],
  );

  return {
    chatBoxText,
    inputRef,
    messages,
    input,
    isClient,
    isBotProcessing,
    handler,
    sendMessage,
    sendMessageDirect: sendText,
    setInput,
  };
}
