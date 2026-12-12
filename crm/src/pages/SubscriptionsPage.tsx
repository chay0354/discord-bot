import { useMemo, useState } from "react";
import { crm, type Subscription } from "../api";
import {
  ConfirmDangerDialog,
  EmptyRow,
  KindBadge,
  LoadingBlock,
  Modal,
  PageHeader,
  SearchBox,
  StatusBadge,
  errorText,
  formatDate,
  matches,
  useLoad,
} from "../ui";

const FILTERS = [
  { id: "active", label: "Active" },
  { id: "paid", label: "Paid" },
  { id: "complimentary", label: "Complimentary" },
  { id: "ended", label: "Ended" },
  { id: "all", label: "All" },
] as const;
type Filter = (typeof FILTERS)[number]["id"];

export default function SubscriptionsPage({ notify }: { notify: (msg: string) => void }) {
  const { data, error, loading, reload } = useLoad(crm.subscriptions);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("active");
  const [canceling, setCanceling] = useState<Subscription | null>(null);
  const [adding, setAdding] = useState(false);

  const counts = useMemo(() => {
    const all = data ?? [];
    return {
      active: all.filter((s) => s.is_active).length,
      paid: all.filter((s) => s.kind === "paid").length,
      complimentary: all.filter((s) => s.kind === "complimentary").length,
      ended: all.filter((s) => s.kind === "ended").length,
      all: all.length,
    } as Record<Filter, number>;
  }, [data]);

  const rows = useMemo(
    () =>
      (data ?? []).filter((s) => {
        if (filter === "active" && !s.is_active) return false;
        if ((filter === "paid" || filter === "complimentary" || filter === "ended") && s.kind !== filter)
          return false;
        return matches(query, s.username, s.full_name, s.email, s.discord_id);
      }),
    [data, query, filter]
  );

  return (
    <section className="page">
      <PageHeader
        title="Subscriptions"
        subtitle="Paid members come from Stripe. Complimentary members were added here and are not charged."
        actions={
          <>
            <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
              {loading ? "Loading…" : "Refresh"}
            </button>
            <button type="button" className="btn btn-accent" onClick={() => setAdding(true)}>
              + Add subscription
            </button>
          </>
        }
      />
      <div className="toolbar">
        <SearchBox value={query} onChange={setQuery} />
        <div className="segmented">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              className={filter === f.id ? "active" : ""}
              onClick={() => setFilter(f.id)}
            >
              {f.label} <span className="seg-count">{counts[f.id]}</span>
            </button>
          ))}
        </div>
      </div>
      {error && <div className="alert">{error}</div>}
      {loading && !data ? (
        <LoadingBlock />
      ) : (
        <div className="table-card">
          <table className="data-table">
            <thead>
              <tr>
                <th>Username</th>
                <th>Email</th>
                <th>Type</th>
                <th>Status</th>
                <th>Started</th>
                <th>Renews / ends</th>
                <th className="col-actions">Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <EmptyRow cols={7} text={query ? "No subscription matches this search." : "Nothing here."} />
              ) : (
                rows.map((s) => (
                  <tr key={s.discord_id}>
                    <td data-label="Username">
                      <a className="link-btn" href={`#/users/${s.discord_id}`}>
                        <strong>{s.username || <span className="muted">Unknown member</span>}</strong>
                      </a>
                      {s.full_name && <div className="cell-sub">{s.full_name}</div>}
                    </td>
                    <td data-label="Email">{s.email || "—"}</td>
                    <td data-label="Type">
                      <KindBadge kind={s.kind} />
                    </td>
                    <td data-label="Status">
                      <StatusBadge status={s.status} />
                    </td>
                    <td data-label="Started">{formatDate(s.created_at)}</td>
                    <td data-label="Renews / ends">
                      {s.is_active
                        ? s.current_period_end
                          ? formatDate(s.current_period_end)
                          : s.kind === "complimentary"
                            ? "No end date"
                            : "—"
                        : s.canceled_at
                          ? `Ended ${formatDate(s.canceled_at)}`
                          : "—"}
                    </td>
                    <td className="col-actions">
                      {s.is_active ? (
                        <button
                          type="button"
                          className="btn btn-sm btn-danger-ghost"
                          onClick={() => setCanceling(s)}
                        >
                          Cancel subscription
                        </button>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {adding && (
        <AddSubscriptionDialog
          onClose={() => setAdding(false)}
          onDone={async (name) => {
            setAdding(false);
            notify(`Subscription added for ${name}.`);
            await reload();
          }}
        />
      )}

      {canceling && (
        <ConfirmDangerDialog
          title={`Cancel subscription — ${canceling.username || canceling.discord_id}`}
          confirmWord={canceling.username || canceling.discord_id}
          confirmLabel="Cancel subscription"
          description={
            <>
              <p>
                {canceling.kind === "paid"
                  ? "The Stripe subscription is canceled now, with no further charges."
                  : "The complimentary access ends now."}{" "}
                The member loses the PLAYER role and goes back to NPC.
              </p>
              <p>Their website account is kept. To remove it too, use Users → Delete user.</p>
            </>
          }
          onClose={() => setCanceling(null)}
          onConfirm={async (reason) => {
            await crm.cancelSubscription(canceling.discord_id, reason);
            notify(`Subscription of ${canceling.username || canceling.discord_id} was canceled.`);
            setCanceling(null);
            await reload();
          }}
        />
      )}
    </section>
  );
}

function AddSubscriptionDialog({
  onClose,
  onDone,
}: {
  onClose: () => void;
  onDone: (name: string) => Promise<void>;
}) {
  const [member, setMember] = useState("");
  const [until, setUntil] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const today = new Date().toISOString().slice(0, 10);

  return (
    <Modal title="Add subscription" onClose={busy ? () => {} : onClose}>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            const res = await crm.grantSubscription(member.trim(), reason.trim(), until || undefined);
            await onDone(res.username || member.trim());
          } catch (err) {
            setError(errorText(err));
            setBusy(false);
          }
        }}
      >
        <div className="modal-body">
          <p className="muted">
            Gives the member PLAYER access without a Stripe charge. They must already be in the Discord server.
          </p>
          <label className="field">
            <span>Discord username or Discord ID</span>
            <input
              required
              value={member}
              onChange={(e) => setMember(e.target.value)}
              placeholder="e.g. chay0354"
              autoComplete="off"
            />
          </label>
          <label className="field">
            <span>Ends on (optional — leave empty for no end date)</span>
            <input type="date" min={today} value={until} onChange={(e) => setUntil(e.target.value)} />
          </label>
          <label className="field">
            <span>Reason (saved in the audit log)</span>
            <input
              required
              minLength={3}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              placeholder="e.g. Partner, prize, testing"
            />
          </label>
          {error && <div className="alert">{error}</div>}
        </div>
        <div className="modal-foot">
          <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="btn btn-accent" disabled={busy}>
            {busy ? "Adding…" : "Add subscription"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
