import { useMemo, useState } from "react";
import { crm } from "../api";
import { EmptyRow, LoadingBlock, PageHeader, SearchBox, formatDate, useLoad } from "../ui";

function details(value: unknown): Record<string, unknown> {
  if (value && typeof value === "object") return value as Record<string, unknown>;
  if (typeof value === "string") {
    try {
      return JSON.parse(value) as Record<string, unknown>;
    } catch {
      return { note: value };
    }
  }
  return {};
}

export default function AuditPage() {
  const { data, error, loading, reload } = useLoad(() => crm.auditLog(200));
  const [query, setQuery] = useState("");
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data ?? []).filter((r) => !q || JSON.stringify(r).toLowerCase().includes(q));
  }, [data, query]);

  return (
    <section className="page">
      <PageHeader
        title="Audit log"
        subtitle="The latest 200 events: game actions, role changes, CRM deletions and subscription changes."
        actions={
          <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        }
      />
      <div className="toolbar">
        <SearchBox value={query} onChange={setQuery} placeholder="Search events…" />
      </div>
      {error && <div className="alert">{error}</div>}
      {loading && !data ? (
        <LoadingBlock />
      ) : (
        <div className="table-card">
          <table className="data-table">
            <thead>
              <tr>
                <th>When</th>
                <th>Event</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <EmptyRow cols={3} text="No events." />
              ) : (
                rows.map((r, i) => {
                  const d = details(r.details);
                  return (
                    <tr key={String(r.id ?? i)}>
                      <td data-label="When">{formatDate(String(r.created_at || ""), true)}</td>
                      <td data-label="Event">
                        <span className="badge badge-neutral">{String(r.event_type || "").replace(/_/g, " ")}</span>
                      </td>
                      <td data-label="Details" className="audit-details">
                        {Object.entries(d)
                          .filter(([, v]) => v !== null && v !== "" && typeof v !== "object")
                          .slice(0, 6)
                          .map(([k, v]) => (
                            <span key={k}>
                              <span className="muted">{k.replace(/_/g, " ")}:</span> {String(v)}
                            </span>
                          ))}
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
