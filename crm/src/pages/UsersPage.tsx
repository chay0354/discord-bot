import { useMemo, useState } from "react";
import { crm, type Member } from "../api";
import {
  ConfirmDangerDialog,
  EmptyRow,
  KindBadge,
  LoadingBlock,
  Modal,
  PageHeader,
  SearchBox,
  formatDate,
  matches,
  useLoad,
} from "../ui";

const FILTERS = [
  { id: "all", label: "All" },
  { id: "subscribed", label: "Subscribed" },
  { id: "none", label: "No subscription" },
] as const;

export default function UsersPage({ notify }: { notify: (msg: string) => void }) {
  const { data, error, loading, reload } = useLoad(crm.members);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<(typeof FILTERS)[number]["id"]>("all");
  const [deleting, setDeleting] = useState<Member | null>(null);
  const [viewing, setViewing] = useState<Member | null>(null);

  const rows = useMemo(
    () =>
      (data ?? []).filter((m) => {
        const subscribed = m.subscription_kind === "paid" || m.subscription_kind === "complimentary";
        if (filter === "subscribed" && !subscribed) return false;
        if (filter === "none" && subscribed) return false;
        return matches(query, m.username, m.full_name, m.email, m.discord_id);
      }),
    [data, query, filter]
  );

  return (
    <section className="page">
      <PageHeader
        title="Users"
        subtitle="Everyone registered on the site. Deleting a user removes their website account, ends any subscription and keeps them in Discord as NPC."
        actions={
          <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        }
      />
      <div className="toolbar">
        <SearchBox value={query} onChange={setQuery} placeholder="Search by username, name or email…" />
        <div className="segmented">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              type="button"
              className={filter === f.id ? "active" : ""}
              onClick={() => setFilter(f.id)}
            >
              {f.label}
            </button>
          ))}
        </div>
        <span className="muted count-note">
          {rows.length} of {data?.length ?? 0}
        </span>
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
                <th>Full name</th>
                <th>Email</th>
                <th>Registered</th>
                <th>Subscription</th>
                <th className="col-actions">Actions</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <EmptyRow cols={6} text={query ? "No user matches this search." : "No users yet."} />
              ) : (
                rows.map((m) => (
                  <tr key={m.discord_id}>
                    <td data-label="Username">
                      <a className="link-btn" href={`#/users/${m.discord_id}`}>
                        {m.username || <span className="muted">Unknown</span>}
                      </a>
                    </td>
                    <td data-label="Full name">{m.full_name || "—"}</td>
                    <td data-label="Email">{m.email || "—"}</td>
                    <td data-label="Registered">{formatDate(m.created_at)}</td>
                    <td data-label="Subscription">
                      <KindBadge kind={m.subscription_kind} />
                    </td>
                    <td className="col-actions">
                      <a className="btn btn-sm btn-ghost" href={`#/users/${m.discord_id}`}>
                        Manage
                      </a>
                      <button type="button" className="btn btn-sm btn-ghost" onClick={() => setViewing(m)}>
                        Details
                      </button>
                      <button type="button" className="btn btn-sm btn-danger-ghost" onClick={() => setDeleting(m)}>
                        Delete user
                      </button>
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}

      {viewing && (
        <Modal title={viewing.username || "User"} onClose={() => setViewing(null)}>
          <dl className="detail-list">
            <dt>Username</dt>
            <dd>{viewing.username || "—"}</dd>
            <dt>Full name</dt>
            <dd>{viewing.full_name || "—"}</dd>
            <dt>Email</dt>
            <dd>{viewing.email || "—"}</dd>
            <dt>Phone</dt>
            <dd>{viewing.phone || "—"}</dd>
            <dt>Marketing consent</dt>
            <dd>{viewing.marketing_consent == null ? "—" : viewing.marketing_consent ? "Yes" : "No"}</dd>
            <dt>Subscription</dt>
            <dd>
              <KindBadge kind={viewing.subscription_kind} />{" "}
              <span className="muted">{viewing.subscription_status}</span>
            </dd>
            <dt>Registered</dt>
            <dd>{formatDate(viewing.created_at, true)}</dd>
            <dt>Last update</dt>
            <dd>{formatDate(viewing.updated_at, true)}</dd>
            <dt>Discord ID</dt>
            <dd className="mono">{viewing.discord_id}</dd>
          </dl>
        </Modal>
      )}

      {deleting && (
        <ConfirmDangerDialog
          title={`Delete ${deleting.username || "user"}`}
          confirmWord={deleting.username || deleting.discord_id}
          confirmLabel="Delete user"
          description={
            <>
              <p>This will:</p>
              <ul>
                <li>delete their account on the website,</li>
                <li>cancel their Stripe subscription (if any) and remove the PLAYER role,</li>
                <li>remove their profile from the CRM.</li>
              </ul>
              <p>They stay in the Discord server as NPC and can register again. This cannot be undone.</p>
            </>
          }
          onClose={() => setDeleting(null)}
          onConfirm={async (reason) => {
            await crm.deleteUser(deleting.discord_id, reason);
            notify(`${deleting.username || deleting.discord_id} was deleted.`);
            setDeleting(null);
            await reload();
          }}
        />
      )}
    </section>
  );
}
