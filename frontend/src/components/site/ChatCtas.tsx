"use client";

import { WHATSAPP_DISPLAY, whatsappUrl } from "@/content/site";
import { widgetWanted } from "./SiteWidget";

/** The event embed.js listens for to open the chat panel. */
export const OPEN_CHAT_EVENT = "open-chat-widget";

/** Opens the on-page chat widget. Where the widget is not loaded (other hosts, previews) it falls back to WhatsApp. */
export function openChat(): void {
  if (widgetWanted(window.location.hostname)) {
    window.dispatchEvent(new CustomEvent(OPEN_CHAT_EVENT));
  } else {
    window.open(whatsappUrl(), "_blank", "noopener");
  }
}

interface ButtonProps {
  className?: string;
}

export function ChatButton({ className = "pub-btn pub-btn--primary" }: ButtonProps) {
  return (
    <button type="button" className={className} onClick={openChat} data-ga-event="chat_cta">
      Chat with us
    </button>
  );
}

export function WhatsAppButton({ className = "pub-btn pub-btn--secondary" }: ButtonProps) {
  return (
    <a
      className={className}
      href={whatsappUrl()}
      target="_blank"
      rel="noreferrer"
      data-ga-event="whatsapp_cta"
      title={`WhatsApp ${WHATSAPP_DISPLAY}`}
    >
      Chat on WhatsApp
    </a>
  );
}

/** The two conversion calls to action every page uses in place of pricing and sign-up. */
export default function ChatCtas({ onInk = false }: { onInk?: boolean }) {
  return (
    <>
      <ChatButton />
      <WhatsAppButton className={`pub-btn ${onInk ? "pub-btn--secondary-on-ink" : "pub-btn--secondary"}`} />
    </>
  );
}
