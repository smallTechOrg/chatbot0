// Filtering, counting and paging of the lead list, kept apart from the components so they can be tested.

import type { Lead, LeadStatus } from "@/lib/api";
import { inRange, type DateRange } from "@/lib/inbox";

export type StatusFilter = "ALL" | LeadStatus;

export interface LeadFilter {
  query: string;
  status: StatusFilter;
  /** "" means every website. */
  domain: string;
  /** Only chats on this channel; "" or missing means both. */
  channel?: "" | "web" | "whatsapp";
  /** Only leads whose latest message falls in this range. */
  range?: DateRange;
  /** Archived chats are hidden unless this is true. */
  showArchived?: boolean;
}

export const PAGE_SIZE = 10;

function matches(lead: Lead, query: string): boolean {
  if (!query) return true;
  const haystack = [lead.name, lead.email, lead.mobile_number, lead.country, lead.domain, lead.summary, lead.summary_update, lead.remarks]
    .join(" ")
    .toLowerCase();
  return haystack.includes(query.trim().toLowerCase());
}

export function filterLeads(leads: readonly Lead[], filter: LeadFilter): Lead[] {
  return leads.filter(
    (l) =>
      (filter.status === "ALL" || l.status === filter.status) &&
      (!filter.domain || l.domain === filter.domain) &&
      (!filter.channel || l.channel === filter.channel) &&
      (filter.showArchived || !l.archived) &&
      inRange(l.last_message_at, filter.range ?? {}) &&
      matches(l, filter.query),
  );
}

export interface Attention {
  label: string;
  tone: "bad" | "gold" | "line";
}

/** The badges of a lead's chat, most urgent first: asked for a person, possible bot, needs attention, a person has it. */
export function attentionOf(lead: Pick<Lead, "needs_reply" | "handoff_requested_at" | "suspected_bot_at" | "mode" | "archived">): Attention[] {
  const out: Attention[] = [];
  if (lead.handoff_requested_at) out.push({ label: "Asked for a person", tone: "bad" });
  if (lead.suspected_bot_at) out.push({ label: "Possible bot", tone: "bad" });
  if (lead.needs_reply) out.push({ label: "Needs attention", tone: "gold" });
  if (lead.mode === "human") out.push({ label: "A person has it", tone: "line" });
  if (lead.archived) out.push({ label: "Archived", tone: "line" });
  return out;
}

export function statusCounts(leads: readonly Lead[]): Record<StatusFilter, number> {
  const counts: Record<StatusFilter, number> = { ALL: leads.length, OPEN: 0, QUALIFYING: 0, CLOSED: 0 };
  for (const l of leads) counts[l.status] += 1;
  return counts;
}

export function domainsOf(leads: readonly Lead[]): string[] {
  return [...new Set(leads.map((l) => l.domain))].sort();
}

export interface Page<T> {
  rows: T[];
  page: number;
  pages: number;
}

/** One page of rows; `page` is 1-based and clamped into range. */
export function paginate<T>(rows: readonly T[], page: number, size: number = PAGE_SIZE): Page<T> {
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const current = Math.min(Math.max(1, page), pages);
  return { rows: rows.slice((current - 1) * size, current * size), page: current, pages };
}

/** "12 of 20 trial conversations used" for a tenant that is not enabled yet; null once it is. */
export function trialMessage(tenant: { enabled: boolean; trial_conversation_limit: number; trial_conversations_used: number }): string | null {
  if (tenant.enabled) return null;
  return `${tenant.trial_conversations_used} of ${tenant.trial_conversation_limit} trial conversations used. We'll enable your account shortly.`;
}

export interface PlanUsage {
  enabled: boolean;
  plan_name: string;
  monthly_limit: number | null;
  monthly_conversations_used: number;
}

/** "Free plan: 42 of 200 conversations used this month" (or "Pro plan: 42 conversations this month, no limit"); null while on trial. */
export function planUsageMessage(tenant: PlanUsage): string | null {
  if (!tenant.enabled) return null;
  const used = tenant.monthly_conversations_used;
  if (tenant.monthly_limit === null) return `${tenant.plan_name} plan: ${used} conversations this month, no limit.`;
  const text = `${tenant.plan_name} plan: ${used} of ${tenant.monthly_limit} conversations used this month.`;
  return used >= tenant.monthly_limit ? `${text} Visitors with new chats see a "limit reached" message until next month.` : text;
}

/** How full the monthly allowance is, 0 to 100, or null when there is no limit. */
export function planUsagePercent(tenant: Pick<PlanUsage, "monthly_limit" | "monthly_conversations_used">): number | null {
  if (tenant.monthly_limit === null || tenant.monthly_limit <= 0) return null;
  return Math.min(100, Math.round((tenant.monthly_conversations_used * 100) / tenant.monthly_limit));
}
