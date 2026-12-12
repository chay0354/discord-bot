import { useMemo, useState } from "react";
import { crm } from "../api";
import {
  EmptyRow,
  LoadingBlock,
  PageHeader,
  SearchBox,
  StatusBadge,
  formatDate,
  matches,
  money,
  useLoad,
} from "../ui";
import { DownloadButtons, PRESETS, RangePicker, type Range } from "./ReportsPage";

export default function PaymentsPage() {
  const [range, setRange] = useState<Range>(PRESETS[1].range());
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"all" | "succeeded" | "failed">("all");
  const { data, error, loading, reload } = useLoad(
    () => crm.payments(range.start || undefined, range.end || undefined),
    [range.start, range.end]
  );

  const rows = useMemo(
    () =>
      (data ?? []).filter(
        (p) => (status === "all" || p.status === status) && matches(query, p.username, p.email, p.discord_id)
      ),
    [data, query, status]
  );
  const ok = rows.filter((p) => p.status === "succeeded");
  const revenue = ok.reduce((sum, p) => sum + p.amount, 0);

  return (
    <section className="page">
      <PageHeader
        title="Payments"
        subtitle="Stripe charges received by the bot."
        actions={
          <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        }
      />
      <div className="card">
        <RangePicker value={range} onChange={setRange} />
      </div>
      <div className="stat-grid stat-grid-3">
        <div className="kpi">
          <span>Revenue</span>
          <strong>{money(revenue)}</strong>
        </div>
        <div className="kpi">
          <span>Successful payments</span>
          <strong>{ok.length}</strong>
        </div>
        <div className="kpi">
          <span>Failed payments</span>
          <strong className={rows.length - ok.length ? "text-danger" : ""}>{rows.length - ok.length}</strong>
        </div>
      </div>
      <div className="toolbar">
        <SearchBox value={query} onChange={setQuery} />
        <div className="segmented">
          {(["all", "succeeded", "failed"] as const).map((s) => (
            <button key={s} type="button" className={status === s ? "active" : ""} onClick={() => setStatus(s)}>
              {s === "all" ? "All" : s === "succeeded" ? "Successful" : "Failed"}
            </button>
          ))}
        </div>
        <DownloadButtons kind="payments" range={range} />
      </div>
      {error && <div className="alert">{error}</div>}
      {loading && !data ? (
        <LoadingBlock />
      ) : (
        <div className="table-card">
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Username</th>
                <th>Email</th>
                <th>Status</th>
                <th className="col-num">Amount</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <EmptyRow cols={5} text="No payments in this period." />
              ) : (
                rows.map((p) => (
                  <tr key={`${p.invoice_id}-${p.status}`}>
                    <td data-label="Date">{formatDate(p.date, true)}</td>
                    <td data-label="Username">{p.username || <span className="muted">Unknown</span>}</td>
                    <td data-label="Email">{p.email || "—"}</td>
                    <td data-label="Status">
                      <StatusBadge status={p.status} />
                    </td>
                    <td data-label="Amount" className="col-num">
                      {money(p.amount, p.currency)}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
