// The only place the frontend talks to the Flask API. Every path is root-absolute and
// same-origin: Flask serves this app, and `next dev` forwards the same paths (see
// next.config.ts). Components and hooks call these functions, never fetch().

export interface HistoryItem {
  type: "human" | "ai";
  content: string;
  /** "team": a person from the business wrote it (not the bot). `name` is their first name, when known. */
  sender?: "team";
  name?: string;
}

export interface HistoryResult {
  ok: boolean;
  status: number;
  history: HistoryItem[];
  /** Where the updates poll starts (the newest bot or team message id the history can hold). */
  lastId: number;
}

export interface ChatReply {
  success: boolean;
  /** The bot's reply; null when a person has the chat (`human`): the team answers, the widget polls for it. */
  response?: string | null;
  /** A person has the chat: no bot reply. */
  human?: boolean;
  /** The recorded bot message, so a poll that already delivered it is not shown twice. */
  message_id?: number;
  error?: string;
  /** HTTP status of the answer. */
  status: number;
}

export interface TeamUpdate {
  id: number;
  /** "team": a person from the business; "bot": the assistant (a reply after a hand back). */
  sender: "team" | "bot";
  /** First name only. */
  name: string | null;
  content: string;
  created_at: string;
}

export interface UpdatesResult {
  ok: boolean;
  status: number;
  /** False: this session has no conversation yet, so there is nothing to poll for. */
  active: boolean;
  mode: "bot" | "human";
  /** First name of the person who has the chat, when known. */
  agent: string | null;
  messages: TeamUpdate[];
  /** More messages are waiting: ask again at once. */
  more: boolean;
  lastId: number;
}

function withOrigin(path: string, origin: string, extra: Record<string, string> = {}): string {
  const params = new URLSearchParams(extra);
  if (origin) params.set("origin", origin);
  const query = params.toString();
  return query ? `${path}?${query}` : path;
}

/** The conversation so far for a session. `origin` is the host website the widget sits on ("" outside the widget). */
export async function fetchHistory(sessionId: string, origin: string): Promise<HistoryResult> {
  const res = await fetch(withOrigin("/history", origin, { session_id: sessionId }), { method: "GET" });
  const data = (await res.json()) as { history?: HistoryItem[]; last_id?: number };
  return {
    ok: res.status === 200 || res.status === 201,
    status: res.status,
    history: data.history ?? [],
    lastId: data.last_id ?? 0,
  };
}

/** What a person (or the bot, after a hand back) wrote after message `after`, and who has the chat. */
export async function fetchUpdates(
  sessionId: string,
  origin: string,
  after: number,
  signal?: AbortSignal,
): Promise<UpdatesResult> {
  const res = await fetch(withOrigin("/chat/updates", origin, { session_id: sessionId, after: String(after) }), {
    method: "GET",
    signal,
  });
  const empty = { ok: false, status: res.status, active: false, mode: "bot" as const, agent: null, messages: [], more: false, lastId: after };
  if (!res.ok) return empty;
  const data = (await res.json()) as {
    active?: boolean;
    mode?: "bot" | "human";
    agent?: string | null;
    messages?: TeamUpdate[];
    more?: boolean;
    last_id?: number;
  };
  return {
    ok: true,
    status: res.status,
    active: data.active ?? false,
    mode: data.mode ?? "bot",
    agent: data.agent ?? null,
    messages: data.messages ?? [],
    more: data.more ?? false,
    lastId: data.last_id ?? after,
  };
}

/** One visitor message. Throws on a network failure or when `signal` aborts. */
export async function sendChat(
  input: string,
  sessionId: string,
  origin: string,
  signal?: AbortSignal,
): Promise<ChatReply> {
  const res = await fetch(withOrigin("/chat", origin), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ input, session_id: sessionId, request_type: "sales" }),
    signal,
  });
  const data = (await res.json()) as Omit<ChatReply, "status">;
  return { ...data, status: res.status };
}

// ---------------------------------------------------------------------------------------------------------------
// Accounts, leads, websites, WhatsApp and admin: JSON APIs under session auth (see api/*.py).
// Every state-changing call carries the X-CSRF-Token header; a 401 sends the browser to /login/.
// ---------------------------------------------------------------------------------------------------------------

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    /** The API's machine-readable error code when it sent one (e.g. "window_closed"). */
    public readonly code?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let csrfToken = "";

/** Remember the CSRF token the server issued (/api/auth/me returns it). */
export function setCsrfToken(token: string): void {
  csrfToken = token;
}

interface RequestOptions {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  /** Public calls (sign-in, probes) must not bounce a 401 to the login page. */
  public?: boolean;
}

async function request<T>(path: string, { method = "GET", body, public: isPublic = false }: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = { accept: "application/json" };
  // A file upload is multipart: the browser sets Content-Type (with the boundary) itself.
  const isForm = typeof FormData !== "undefined" && body instanceof FormData;
  if (body !== undefined && !isForm) headers["Content-Type"] = "application/json";
  if (method !== "GET") headers["X-CSRF-Token"] = csrfToken;
  const res = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined : isForm ? (body as FormData) : JSON.stringify(body),
  });
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    /* no JSON body */
  }
  if (res.status === 401 && !isPublic && typeof window !== "undefined") {
    window.location.assign("/login/");
  }
  if (!res.ok) {
    const body = data as { error?: string; code?: string } | null;
    const message = body?.error ?? "Something went wrong. Please try again.";
    throw new ApiError(res.status, message, body?.code);
  }
  return data as T;
}

export interface User {
  id: number;
  email: string;
  /** The name shown on messages this person sends from the inbox; null until set. */
  display_name: string | null;
  is_admin: boolean;
  tenant_id: number;
}

export interface Tenant {
  id: number;
  name: string;
  enabled: boolean;
  trial_conversation_limit: number;
  trial_conversations_used: number;
  /** Plan key: "free", "basic" or "pro". */
  plan: string;
  plan_name: string;
  /** Conversations per month the plan allows; null when unlimited. */
  monthly_limit: number | null;
  /** Distinct chat sessions started this calendar month (Asia/Kolkata). */
  monthly_conversations_used: number;
}

export interface Site {
  id: number;
  key: string;
  address: string;
  /** The website this one inherits prompts from (null: none). Only on the /api/domains list. */
  parent_key?: string | null;
}

export interface Me {
  user: User;
  tenant: Tenant;
  domains: Site[];
  csrf: string;
}

export const auth = {
  /** zer0_login: sign in through Zer0 at zer0_login_url (a full-page navigation, not fetch), the only sign-in. */
  status: () => request<{ zer0_login: boolean; zer0_login_url: string | null }>("/api/auth/status", { public: true }),
  /** The signed-in user, or null when there is no session. */
  async me(): Promise<Me | null> {
    try {
      const me = await request<Me>("/api/auth/me", { public: true });
      setCsrfToken(me.csrf);
      return me;
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return null;
      throw err;
    }
  },
  logout: (everywhere = false) => request<unknown>("/api/auth/logout", { method: "POST", body: { everywhere } }),
};

export type EnquiryState = "open" | "closed" | "archived";
/** The Overview tabs: the three states, plus the chats marked "not an enquiry". */
export type EnquiryTab = EnquiryState | "not";
export type ActionKind = "possible_bot" | "person_requested" | "reply_waiting" | "ai" | "none";
export type EnquiryBadge = "contact_left" | "with_team" | "unclassified";

export interface EnquiryAction {
  kind: ActionKind;
  text: string;
  /** When the action began (the customer's last message for a waiting reply); null when there is no time. */
  since: string | null;
}

/** One card of the Overview page (GET /api/overview/enquiries). */
export interface Enquiry {
  session_id: string;
  /** The Inbox chat; null when there is none yet. */
  conversation_id: number | null;
  name: string;
  contact: { email: string; phone: string; country: string };
  channel: "web" | "whatsapp";
  site: string;
  last_message_at: string;
  created_at: string;
  summary: string;
  update: { text: string; at: string | null } | null;
  action: EnquiryAction;
  badges: EnquiryBadge[];
  state: EnquiryState;
  state_source: string;
  /** null: not decided yet. */
  is_enquiry: boolean | null;
  enquiry_source: string | null;
  classified: boolean;
  notes: string;
  mode: "bot" | "human";
  needs_reply: boolean;
  /** Only for admins. */
  tenant?: string | null;
}

export interface EnquiryQuery {
  state?: EnquiryTab;
  channel?: "" | "whatsapp" | "web";
  site?: string;
  from?: string;
  to?: string;
  attention?: boolean;
  q?: string;
  limit?: number;
  cursor?: string | null;
}

export interface OverviewStats {
  open: number;
  needing_action: number;
  new_today: number;
  counts: Record<EnquiryTab, number>;
}

export interface EnquiryEvent {
  id: number;
  kind: string;
  label: string;
  user: { id: number; name: string } | null;
  at: string;
}

export type BulkAction = "open" | "close" | "archive" | "delete" | "not_enquiry";
export type BulkResult = "changed" | "unchanged" | "not_found";

function enquiryQuery(q: EnquiryQuery): string {
  const params = new URLSearchParams();
  if (q.state) params.set("state", q.state);
  if (q.channel) params.set("channel", q.channel);
  if (q.site) params.set("site", q.site);
  if (q.from) params.set("from", q.from);
  if (q.to) params.set("to", q.to);
  if (q.attention) params.set("attention", "1");
  if (q.q) params.set("q", q.q);
  if (q.limit) params.set("limit", String(q.limit));
  if (q.cursor) params.set("cursor", q.cursor);
  const text = params.toString();
  return text ? `?${text}` : "";
}

const enquiryPath = (sessionId: string) => `/api/enquiries/${encodeURIComponent(sessionId)}`;

export const enquiries = {
  list: (query: EnquiryQuery = {}) =>
    request<{ enquiries: Enquiry[]; next_cursor: string | null }>(`/api/overview/enquiries${enquiryQuery(query)}`),
  stats: () => request<OverviewStats>("/api/overview/stats"),
  /** A manual change (wins over the AI): the state, the notes, or whether this is an enquiry at all. */
  update: async (sessionId: string, changes: { state?: EnquiryState; notes?: string; is_enquiry?: boolean }) =>
    (await request<{ enquiry: Enquiry }>(enquiryPath(sessionId), { method: "PATCH", body: changes })).enquiry,
  bulk: async (ids: string[], action: BulkAction) =>
    (await request<{ results: Record<string, BulkResult> }>("/api/enquiries/bulk", { method: "POST", body: { ids, action } })).results,
  events: async (sessionId: string) => (await request<{ events: EnquiryEvent[] }>(`${enquiryPath(sessionId)}/events`)).events,
};

export type PromptKind = "company" | "base-prompt" | "intro-message";
export type Prompts = Record<PromptKind, { text: string; own: boolean }>;

export const sites = {
  list: async () => (await request<{ domains: Site[] }>("/api/domains")).domains,
  add: (website: string) =>
    request<{ domain: { key: string; address: string } }>("/api/domains", { method: "POST", body: { website } }),
  prompts: async (key: string) => (await request<{ prompts: Prompts }>(`/api/domains/${encodeURIComponent(key)}/prompts`)).prompts,
  promptChain: (key: string) => request<PromptChain>(`/api/domains/${encodeURIComponent(key)}/prompt-chain`),
  /** Set the parent: another of the account's websites, or COMMON. Returns the new chain. */
  setParent: async (key: string, parentKey: string) =>
    (await request<{ chain: PromptChain }>(`/api/domains/${encodeURIComponent(key)}/parent`, { method: "PUT", body: { parent_key: parentKey } })).chain,
  savePrompts: (key: string, prompts: Partial<Record<PromptKind, string>>) =>
    request<unknown>(`/api/domains/${encodeURIComponent(key)}/prompts`, { method: "PUT", body: prompts }),
};

export interface PromptSource {
  agent_type: "sales" | "generic";
  type: string;
  /** The domain key the text in effect comes from; null when no domain in the chain has it. */
  source: string | null;
  origin: "own" | "inherited" | "default" | "missing";
  /** "own", "inherited from X", "default (COMMON)" or "not set anywhere in the chain". */
  label: string;
  preview: string;
}

export interface PromptChain {
  key: string;
  /** The website, then its parent, and so on, nearest first. */
  chain: string[];
  ends_at_default: boolean;
  prompts: PromptSource[];
}

export interface WhatsAppConnection {
  id: string;
  phone_number_id: string;
  domain_key: string;
  display_number: string | null;
  verified_name: string | null;
  verify_token: string;
  status: string;
  /** The WhatsApp Business Account that owns the number (message templates live under it); null until found or entered. */
  waba_id: string | null;
  /** Meta's display-name review of the number, as of the last token check. */
  name_status: string | null;
  number_status: string | null;
  last_message_at: string | null;
  last_error: string | null;
  webhook_url: string;
}

export interface GraphCheck {
  ok: boolean;
  waba_id?: string | null;
  error?: string;
  display_number?: string;
  verified_name?: string;
  name_status?: string | null;
  number_status?: string | null;
}

export interface MessageTemplate {
  name: string;
  language: string;
  /** Meta's review status: APPROVED, PENDING, REJECTED, PAUSED... Only APPROVED can be sent. */
  status: string;
  category: string;
  header: string;
  body: string;
  footer: string;
  header_params: number;
  body_params: number;
  /** Placeholder names in order, one per value: "1", "2" for numbered templates, the real names for named ones. */
  header_names?: string[];
  body_names?: string[];
  /** Meta's named parameter format ({{name}}); the values are still sent in the order of the names. */
  named?: boolean;
  sendable: boolean;
  /** Why an approved template still cannot be sent from here (null when it can). */
  problem: string | null;
}

export interface OutboundMessage {
  id: string;
  to: string;
  kind: string;
  /** The template name; null for a free-text test message. */
  template: string | null;
  /** accepted (by Meta), sent, delivered, read or failed. */
  status: string;
  error: string | null;
  error_code: number | null;
  created_at: string;
}

export interface SendTemplateInput {
  to: string;
  template: string;
  language: string;
  body_params: string[];
  header_params?: string[];
}

export interface NewConnection {
  phone_number_id: string;
  domain_key: string;
  access_token: string;
  app_secret: string;
}

export const whatsapp = {
  list: () => request<{ connections: WhatsAppConnection[]; domain_keys: string[] }>("/api/whatsapp/connections"),
  get: (id: string) => request<{ connection: WhatsAppConnection; domain_keys: string[] }>(`/api/whatsapp/connections/${id}`),
  create: (input: NewConnection) =>
    request<{ connection: WhatsAppConnection; check: GraphCheck }>("/api/whatsapp/connections", { method: "POST", body: input }),
  update: (id: string, changes: Partial<Omit<NewConnection, "phone_number_id">> & { waba_id?: string }) =>
    request<{ check: GraphCheck | null }>(`/api/whatsapp/connections/${id}`, { method: "PATCH", body: changes }),
  check: (id: string) => request<{ check: GraphCheck }>(`/api/whatsapp/connections/${id}/check`, { method: "POST", body: {} }),
  test: (id: string, to: string, body: string) =>
    request<{ result: { ok: boolean; to?: string; error?: string; hint?: string } }>(
      `/api/whatsapp/connections/${id}/test`,
      { method: "POST", body: { to, body } },
    ),
  templates: (id: string) => request<{ templates: MessageTemplate[] }>(`/api/whatsapp/connections/${id}/templates`),
  sendTemplate: (id: string, input: SendTemplateInput) =>
    request<{ result: { ok: boolean; to?: string; error?: string; hint?: string } }>(
      `/api/whatsapp/connections/${id}/send-template`,
      { method: "POST", body: input },
    ),
  outbound: (id: string) => request<{ outbound: OutboundMessage[] }>(`/api/whatsapp/connections/${id}/outbound`),
  /** Remove a number: its token is deleted, its own messages are ignored, its chats stay (read-only). */
  remove: (id: string) => request<{ success: boolean }>(`/api/whatsapp/connections/${id}`, { method: "DELETE" }),
};

export interface SlackStatus {
  /** Whether the account is enabled (only enabled accounts can change Slack settings). */
  enabled: boolean;
  /** A webhook is stored. The URL itself is never returned. */
  configured: boolean;
  notifications_on: boolean;
  /** The link the Slack summary header points at (the default when the account has not set its own). */
  dashboard_url: string;
  dashboard_url_is_default: boolean;
  default_dashboard_url: string;
}

export interface SlackChanges {
  webhook_url?: string;
  notifications_on?: boolean;
  /** "" goes back to the default link. */
  dashboard_url?: string;
}

/** The account's own Slack settings. */
export const slack = {
  status: () => request<SlackStatus>("/api/slack"),
  save: (changes: SlackChanges) => request<SlackStatus>("/api/slack", { method: "PUT", body: changes }),
  clear: () => request<unknown>("/api/slack", { method: "DELETE" }),
  test: () => request<unknown>("/api/slack/test", { method: "POST", body: {} }),
};

export interface AdminUser {
  id: number;
  email: string;
  is_admin: boolean;
  /** Linked to a Zer0 account (has signed in with Zer0). */
  zer0_linked: boolean;
  last_login_at: string | null;
}

export interface AdminDomain {
  id: number;
  key: string;
  address: string;
  parent_id: number | null;
  parent_key: string | null;
  parent_address: string | null;
  /** A "www." row that shares its main website's key. */
  is_www_alias: boolean;
}

export interface AdminTenant {
  id: number;
  name: string;
  enabled: boolean;
  trial_conversation_limit: number;
  plan: string;
  monthly_limit: number | null;
  month_conversations: number;
  conversations: number;
  users: AdminUser[];
  domain_keys: string[];
  domains: AdminDomain[];
  /** All domain rows, www aliases included. */
  domain_count: number;
  /** Websites, without the www aliases. */
  site_count: number;
}

export const admin = {
  tenants: async () => (await request<{ tenants: AdminTenant[] }>("/api/admin/tenants")).tenants,
  updateTenant: (id: number, changes: { enabled?: boolean; trial_conversation_limit?: number; name?: string; plan?: string }) =>
    request<unknown>(`/api/admin/tenants/${id}`, { method: "PATCH", body: changes }),
  /** Any website under any website. Returns the new chain. */
  setParent: async (key: string, parentKey: string) =>
    (await request<{ chain: PromptChain }>(`/api/admin/domains/${encodeURIComponent(key)}/parent`, { method: "PUT", body: { parent_key: parentKey } })).chain,
  moveDomain: (key: string, tenantId: number) =>
    request<unknown>(`/api/admin/domains/${encodeURIComponent(key)}`, { method: "PATCH", body: { tenant_id: tenantId } }),
};

// ---------------------------------------------------------------------------------------------------------------
// Inbox (spec/api.md): WhatsApp and website conversations, polled with opaque `since` cursors.
// ---------------------------------------------------------------------------------------------------------------

export type InboxView = "all" | "needs_reply" | "mine" | "archived";
export type InboxChannel = "whatsapp" | "web";
export type ConversationMode = "bot" | "human";
export type MessageDirection = "in" | "out" | "event";
export type MessageSender = "customer" | "bot" | "human" | "system";
export type MessageStatus = "received" | "pending" | "accepted" | "sent" | "delivered" | "read" | "failed";

export interface InboxConversation {
  id: number;
  /** Where the chat happens. Web chats have no WhatsApp number fields (null) and are read-only for now. */
  channel: InboxChannel;
  session_id: string;
  connection_id: string | null;
  business_number: string | null;
  domain_key: string;
  tenant_id: number;
  tenant_name: string;
  wa_id: string | null;
  contact_name: string | null;
  /** The contact name, else "+" and the number (WhatsApp) or "Web visitor" and the session tail (web). */
  display_name: string;
  mode: ConversationMode;
  mode_changed_at: string | null;
  mode_changed_by_name: string | null;
  /** When the customer asked for a person; null when they have not. */
  handoff_requested_at: string | null;
  /** When the system stopped the bot because the chat looks automated; null when it did not. */
  suspected_bot_at: string | null;
  needs_reply: boolean;
  /** The WhatsApp number of this chat was removed: the chat stays but nothing can be sent into it. */
  connection_removed: boolean;
  /** When the chat was archived; null when it is in the list. A new customer message clears it. */
  archived_at: string | null;
  last_inbound_at: string | null;
  /** last_inbound_at + 24 h; null when the customer never wrote. */
  window_closes_at: string | null;
  last_message_at: string | null;
  last_message_preview: string | null;
  last_message_sender: MessageSender | null;
  last_message_sender_name: string | null;
  last_outbound_failed: boolean;
  updated_at: string;
}

/** A row from the list `changes` call: `matches` says whether it still fits the view and search. */
export interface InboxConversationChange extends InboxConversation {
  matches: boolean;
}

export interface InboxMedia {
  url: string;
  mime: string;
  filename: string | null;
  size: number | null;
  status: string;
}

export interface InboxMessage {
  id: number;
  conversation_id: number;
  direction: MessageDirection;
  sender: MessageSender;
  sender_user_id: number | null;
  sender_name: string | null;
  kind: string;
  body: string | null;
  /** takeover, handback, person_requested or bot_loop; only on event lines. */
  event: string | null;
  template_name: string | null;
  status: MessageStatus | null;
  error: string | null;
  error_code: number | null;
  hint: string | null;
  media: InboxMedia | null;
  created_at: string;
  updated_at: string;
}

export type InboxBulkAction = "archive" | "unarchive" | "delete";
export type InboxBulkResult = "changed" | "unchanged" | "not_found";

export interface InboxFilters {
  view?: InboxView;
  q?: string;
  channel?: InboxChannel;
  connection_id?: string;
  domain?: string;
  /** Last message at or after this moment (ISO). */
  from?: string;
  /** Last message before this moment (ISO). */
  to?: string;
  /** Admins only. */
  tenant_id?: number;
}

export interface InboxConnectionOption {
  id: string;
  business_number: string;
  verified_name: string | null;
  domain_key: string;
}

export interface InboxTemplateInput {
  template: string;
  language: string;
  body_params: string[];
  header_params: string[];
}

export interface InboxStartChatInput extends InboxTemplateInput {
  connection_id: string;
  /** Digits with country code. */
  to: string;
}

function inboxQuery(params: Record<string, string | number | undefined | null>): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === "") continue;
    query.set(key, String(value));
  }
  const text = query.toString();
  return text ? `?${text}` : "";
}

function filterParams(filters: InboxFilters): Record<string, string | number | undefined> {
  return {
    view: filters.view && filters.view !== "all" ? filters.view : undefined,
    q: filters.q?.trim() || undefined,
    channel: filters.channel,
    connection_id: filters.connection_id,
    domain: filters.domain,
    from: filters.from,
    to: filters.to,
    tenant_id: filters.tenant_id,
  };
}

const conversationPath = (id: number) => `/api/inbox/conversations/${id}`;

export const inbox = {
  /** One page of the chat list; pass the previous `next_cursor` for the next page. */
  conversations: (filters: InboxFilters = {}, opts: { cursor?: string; limit?: number } = {}) =>
    request<{ conversations: InboxConversation[]; next_cursor: string | null; since: string }>(
      `/api/inbox/conversations${inboxQuery({ ...filterParams(filters), cursor: opts.cursor, limit: opts.limit })}`,
    ),
  /** Rows of the list scope changed since `since`. */
  changes: (since: string, filters: InboxFilters = {}) =>
    request<{ conversations: InboxConversationChange[]; since: string }>(
      `/api/inbox/conversations/changes${inboxQuery({ ...filterParams(filters), since })}`,
    ),
  /** A chat with its newest 50 messages, oldest first. */
  open: (id: number) =>
    request<{ conversation: InboxConversation; messages: InboxMessage[]; has_more: boolean; since: string }>(conversationPath(id)),
  /** Messages older than message id `before`, oldest first. */
  messages: (id: number, before: number, limit?: number) =>
    request<{ messages: InboxMessage[]; has_more: boolean }>(
      `${conversationPath(id)}/messages${inboxQuery({ before, limit })}`,
    ),
  /** The chat and its messages changed or new since `since`. */
  threadChanges: (id: number, since: string) =>
    request<{ conversation: InboxConversation; messages: InboxMessage[]; since: string }>(
      `${conversationPath(id)}/changes${inboxQuery({ since })}`,
    ),
  takeover: (id: number, reason: "button" | "typing") =>
    request<{ conversation: InboxConversation; changed: boolean }>(`${conversationPath(id)}/takeover`, {
      method: "POST",
      body: { reason },
    }),
  /** `bot_replied`: the bot answered the customer message that was waiting (the request waits for that reply). */
  handback: (id: number) =>
    request<{ conversation: InboxConversation; changed: boolean; bot_replied: boolean }>(`${conversationPath(id)}/handback`, {
      method: "POST",
      body: {},
    }),
  /** A Meta refusal still resolves: the message comes back with status "failed". */
  send: (id: number, text: string) =>
    request<{ message: InboxMessage; conversation: InboxConversation }>(`${conversationPath(id)}/messages`, {
      method: "POST",
      body: { text },
    }),
  /** Send an image or document (multipart, with the CSRF header). A Meta refusal still resolves with status "failed". */
  sendMedia: (id: number, file: File, caption?: string) => {
    const form = new FormData();
    form.append("file", file, file.name);
    if (caption && caption.trim()) form.append("caption", caption.trim());
    return request<{ message: InboxMessage; conversation: InboxConversation }>(`${conversationPath(id)}/media`, {
      method: "POST",
      body: form,
    });
  },
  /** Send an approved template into a chat, in or out of the window. A Meta refusal still resolves with status "failed". */
  sendTemplate: (id: number, input: InboxTemplateInput) =>
    request<{ message: InboxMessage; conversation: InboxConversation }>(`${conversationPath(id)}/template`, {
      method: "POST",
      body: input,
    }),
  /** Start a chat with a template. 201 for a new chat, 200 when the number already had one (the template is sent there). */
  archive: (id: number) =>
    request<{ conversation: InboxConversation; changed: boolean }>(`${conversationPath(id)}/archive`, { method: "POST" }),
  unarchive: (id: number) =>
    request<{ conversation: InboxConversation; changed: boolean }>(`${conversationPath(id)}/unarchive`, { method: "POST" }),
  /** Hides the chat for everyone (it stays in the database). */
  remove: (id: number) => request<{ changed: boolean }>(`${conversationPath(id)}/delete`, { method: "POST" }),
  /** One call for up to 100 chats; the answer says what happened to each id. */
  bulk: (ids: number[], action: InboxBulkAction) =>
    request<{ results: Record<string, InboxBulkResult> }>("/api/inbox/conversations/bulk", {
      method: "POST",
      body: { ids, action },
    }),
  startChat: (input: InboxStartChatInput) =>
    request<{ conversation: InboxConversation; message: InboxMessage }>("/api/inbox/conversations", {
      method: "POST",
      body: input,
    }),
  /** How many chats wait for a person (the badge on the Inbox menu item). */
  attention: () => request<{ count: number }>("/api/inbox/attention"),
  filters: () =>
    request<{ connections: InboxConnectionOption[]; domain_keys: string[] }>("/api/inbox/filters"),
};
