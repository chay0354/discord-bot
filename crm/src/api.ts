const apiBaseUrl = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "");
const SESSION_KEY = "ms_crm_session";
// The key is typed by the admin. Keep it for this browser tab so a refresh
// does not ask for it again. Closing the tab clears it.
let adminKey = "";
export function setAdminKey(value: string) {
  adminKey = value.trim();
  try {
    if (adminKey) sessionStorage.setItem(SESSION_KEY, adminKey);
    else sessionStorage.removeItem(SESSION_KEY);
  } catch {
    /* private browsing can block storage */
  }
}
export function storedAdminKey(): string {
  try {
    return (sessionStorage.getItem(SESSION_KEY) || "").trim();
  } catch {
    return "";
  }
}
const REQUEST_TIMEOUT_MS = 25_000;

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...((init?.headers as Record<string, string>) || {}),
  };
  if (adminKey) {
    headers["X-Admin-Key"] = adminKey;
  }
  const res = await fetch(`${apiBaseUrl}${path}`, {
    ...init,
    headers,
    signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    const detail = (body as { detail?: string }).detail || res.statusText;
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export type GameStatus = {
  guild_id: number;
  week_key: string;
  selection_week_key: string;
  cycle: Record<string, unknown>;
  ticker_counts: Record<string, number>;
  ticker_limit: number;
  vote_entry_counts: Record<string, number>;
  category_titles: Record<string, string>;
  latest_winners: { week_key: string; winner_ids: number[] } | null;
  bot_connected: boolean;
  auto_mode: boolean;
};

export type WinningStock = { ticker: string; votes: number; tied: boolean };
export type VoteTotalRow = { ticker: string; votes: number };
export type GameWinner = { user_id: number; username: string };

export type GameHistoryEntry = {
  week_key: string;
  closed_at: string | null;
  winner_ids: number[];
  winners: GameWinner[];
  category_titles: Record<string, string>;
  winning_stocks: Record<string, WinningStock[]>;
  vote_totals: Record<string, VoteTotalRow[]>;
};

export const api = {
  health: () => request<{ status: string }>("/api/health"),
  status: () => request<GameStatus>("/api/game/status"),
  tickers: () =>
    request<{ week_key: string; picks: unknown[]; by_category: Record<string, string[]> }>(
      "/api/game/tickers"
    ),
  votes: () =>
    request<{ week_key: string; counts: Record<string, { ticker: string; votes: number }[]> }>(
      "/api/game/votes"
    ),
  leaderboards: () =>
    request<{
      week_key: string;
      leaderboards: Record<
        string,
        { rank: number; ticker: string; votes: number; name: string; quote: string }[]
      >;
      category_titles: Record<string, string>;
    }>("/api/game/leaderboards"),
  gameHistory: (limit = 20) => request<GameHistoryEntry[]>(`/api/game/history?limit=${limit}`),
  audit: (limit = 50) => request<Record<string, unknown>[]>(`/api/game/audit?limit=${limit}`),
  subscriptions: (limit = 100) =>
    request<Record<string, unknown>[]>(`/api/subscriptions?limit=${limit}`),
  action: (name: string, actorId?: number) =>
    request<{ ok: boolean; message: string }>(`/api/game/actions/${name}`, {
      method: "POST",
      body: JSON.stringify(actorId != null ? { actor_id: actorId } : {}),
    }),
};

export function isApiConfigured(): boolean {
  // An empty base uses the same-origin Railway host / local Vite proxy.
  return true;
}

export type Member = {
  discord_id: string;
  username: string;
  full_name: string | null;
  email: string | null;
  phone: string | null;
  marketing_consent: boolean | null;
  created_at: string | null;
  updated_at: string | null;
  subscription_status: string;
  subscription_kind: "paid" | "complimentary" | "ended" | "none";
};

export type Subscription = {
  discord_id: string;
  username: string;
  full_name: string;
  email: string;
  status: string;
  payment_status: string | null;
  kind: "paid" | "complimentary" | "ended";
  is_active: boolean;
  stripe_customer_id: string | null;
  stripe_subscription_id: string | null;
  current_period_end: string | null;
  canceled_at: string | null;
  created_at: string | null;
  updated_at: string | null;
  last_event_type: string | null;
};

export type Payment = {
  invoice_id: string;
  date: string;
  discord_id: string;
  username: string;
  email: string;
  status: "succeeded" | "failed";
  amount: number;
  currency: string;
  reason: string;
};

export type CrmDashboard = {
  registered_accounts: number;
  paid_members: number;
  complimentary_members: number;
  ended_subscriptions: number;
  new_accounts_7d: number;
  revenue_7d: number;
  revenue_30d: number;
  failed_payments_7d: number;
  bot_connected: boolean;
};

export type MemberHistory = {
  id: number | string;
  event_type: string;
  created_at: string;
  reason: string | null;
  until: string | null;
};

export type MemberDetail = {
  discord_id: string;
  username: string;
  profile: Omit<Member, "subscription_status" | "subscription_kind"> | null;
  subscription: Subscription | null;
  history: MemberHistory[];
  payments: Payment[];
  in_discord_server: boolean | null;
};

export type ReportKind = "subscriptions" | "users" | "payments";

function rangeQuery(start?: string, end?: string): string {
  const params = new URLSearchParams();
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  const q = params.toString();
  return q ? `?${q}` : "";
}

export const crm = {
  dashboard: () => request<CrmDashboard>("/api/crm/dashboard"),
  members: () => request<Member[]>("/api/crm/members"),
  subscriptions: () => request<Subscription[]>("/api/crm/subscriptions"),
  payments: (start?: string, end?: string) =>
    request<Payment[]>(`/api/crm/payments${rangeQuery(start, end)}`),
  auditLog: (limit = 200) => request<Record<string, unknown>[]>(`/api/game/audit?limit=${limit}`),
  member: (discordId: string) => request<MemberDetail>(`/api/crm/members/${discordId}`),
  grantSubscription: (member: string, reason: string, until?: string, days?: number) =>
    request<{ ok: boolean; username: string; discord_id: string; until: string | null; extended: boolean }>(
      "/api/crm/subscriptions/grant",
      {
        method: "POST",
        body: JSON.stringify({ member, reason, until: until || null, days: days ?? null }),
      }
    ),
  sendMessage: (discordId: string, message: string) =>
    request<{ ok: boolean }>(`/api/crm/members/${discordId}/message`, {
      method: "POST",
      body: JSON.stringify({ message }),
    }),
  cancelSubscription: (discordId: string, reason: string) =>
    request<{ ok: boolean; canceled_in_stripe: string | null }>(
      `/api/crm/subscriptions/${discordId}/cancel`,
      { method: "POST", body: JSON.stringify({ reason }) }
    ),
  deleteUser: (discordId: string, reason: string) =>
    request<{ ok: boolean; site_account_deleted: boolean; canceled_subscription: string | null }>(
      `/api/users/${discordId}/delete`,
      { method: "POST", body: JSON.stringify({ reason, confirm_discord_id: discordId }) }
    ),
};

/** Fetch a report with the admin key and save it as a file. */
export async function downloadReport(
  kind: ReportKind,
  format: "xlsx" | "docx",
  start?: string,
  end?: string
): Promise<void> {
  const params = new URLSearchParams({ format });
  if (start) params.set("start", start);
  if (end) params.set("end", end);
  const res = await fetch(`${apiBaseUrl}/api/crm/reports/${kind}?${params}`, {
    headers: adminKey ? { "X-Admin-Key": adminKey } : {},
    signal: AbortSignal.timeout(60_000),
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error((body as { detail?: string }).detail || res.statusText);
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = `${kind}_${start || "all"}_${end || "today"}.${format}`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}
