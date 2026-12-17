// Builders shared by the inbox component tests.
import type { InboxConversation, InboxMessage, User } from "@/lib/api";

export const user: User = { id: 7, email: "me@example.com", display_name: "Mina", is_admin: false, tenant_id: 1 };

export const conv = (over: Partial<InboxConversation> = {}): InboxConversation => ({
  id: 1,
  channel: "whatsapp",
  session_id: "s1",
  connection_id: "c1",
  business_number: "15550001111",
  domain_key: "shop.example",
  tenant_id: 1,
  tenant_name: "Shop Co",
  wa_id: "919876543210",
  contact_name: "Ravi Kumar",
  display_name: "Ravi Kumar",
  mode: "bot",
  mode_changed_at: null,
  mode_changed_by_name: null,
  handoff_requested_at: null,
  suspected_bot_at: null,
  needs_reply: false,
  last_inbound_at: new Date().toISOString(),
  window_closes_at: null,
  last_message_at: new Date().toISOString(),
  last_message_preview: "Hello there",
  last_message_sender: "customer",
  last_message_sender_name: null,
  last_outbound_failed: false,
  updated_at: new Date().toISOString(),
  ...over,
});

export const msg = (over: Partial<InboxMessage> = {}): InboxMessage => ({
  id: 1,
  conversation_id: 1,
  direction: "in",
  sender: "customer",
  sender_user_id: null,
  sender_name: null,
  kind: "text",
  body: "Hi",
  event: null,
  template_name: null,
  status: "received",
  error: null,
  error_code: null,
  hint: null,
  media: null,
  created_at: new Date().toISOString(),
  updated_at: new Date().toISOString(),
  ...over,
});
