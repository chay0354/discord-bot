import { crm } from "../api";
import { LoadingBlock, PageHeader, money, useLoad } from "../ui";
import type { Tab } from "../App";

export default function DashboardPage({ go }: { go: (tab: Tab) => void }) {
  const { data, error, loading, reload } = useLoad(crm.dashboard);
  const cards: { label: string; value: string | number; tab?: Tab; tone?: string; hint?: string }[] = data
    ? [
        { label: "Registered accounts", value: data.registered_accounts, tab: "users", hint: `${data.new_accounts_7d} new this week` },
        { label: "Paid members", value: data.paid_members, tab: "subscriptions" },
        { label: "Complimentary access", value: data.complimentary_members, tab: "subscriptions" },
        { label: "Revenue last 7 days", value: money(data.revenue_7d), tab: "payments" },
        { label: "Revenue last 30 days", value: money(data.revenue_30d), tab: "payments" },
        {
          label: "Failed payments (7 days)",
          value: data.failed_payments_7d,
          tab: "payments",
          tone: data.failed_payments_7d ? "danger" : undefined,
        },
        { label: "Ended subscriptions", value: data.ended_subscriptions, tab: "subscriptions" },
        {
          label: "Discord bot",
          value: data.bot_connected ? "Online" : "Offline",
          tab: "game",
          tone: data.bot_connected ? "ok" : "danger",
        },
      ]
    : [];

  return (
    <section className="page">
      <PageHeader
        title="Dashboard"
        actions={
          <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        }
      />
      {error && <div className="alert">{error}</div>}
      {loading && !data ? (
        <LoadingBlock />
      ) : (
        <div className="stat-grid">
          {cards.map((c) => (
            <button
              key={c.label}
              type="button"
              className={`kpi kpi-link ${c.tone ? `kpi-${c.tone}` : ""}`}
              onClick={() => c.tab && go(c.tab)}
            >
              <span>{c.label}</span>
              <strong>{c.value}</strong>
              {c.hint && <small>{c.hint}</small>}
            </button>
          ))}
        </div>
      )}
    </section>
  );
}
