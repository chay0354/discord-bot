import { useState } from "react";
import { crm, type MemberDetail } from "../api";
import {
  ConfirmDangerDialog,
  EmptyRow,
  KindBadge,
  LoadingBlock,
  PageHeader,
  StatusBadge,
  errorText,
  formatDate,
  money,
  useLoad,
} from "../ui";

const EVENT_LABEL: Record<string, string> = {
  crm_manual_grant: "Complimentary access granted",
  crm_subscription_canceled: "Subscription canceled from the CRM",
  crm_grant_expired: "Complimentary access expired",
  crm_message_sent: "Private Discord message sent",
  crm_user_deleted: "User deleted",
  player_role_granted: "PLAYER role given",
  player_role_removed: "PLAYER role removed",
  stripe_subscription_missing: "Stripe subscription not found",
  renewal_grace_ended: "Renewal grace period ended",
};

/** One member: profile, subscription, access history, payments and every admin action. */
export default function MemberPage({
  discordId,
  notify,
}: {
  discordId: string;
  notify: (msg: string) => void;
}) {
  const { data, error, loading, reload } = useLoad(() => crm.member(discordId), [discordId]);
  const [dialog, setDialog] = useState<"cancel" | "delete" | null>(null);

  if (loading && !data) return <LoadingBlock />;
  if (!data) {
    return (
      <section className="page">
        <a href="#/users" className="back-link">
          ← Back to users
        </a>
        <div className="alert">{error || "Member not found."}</div>
      </section>
    );
  }

  const name = data.username || data.discord_id;
  const sub = data.subscription;
  const active = !!sub?.is_active;

  return (
    <section className="page member-page">
      <a href="#/users" className="back-link">
        ← Back to users
      </a>
      <PageHeader
        title={name}
        subtitle={data.profile?.full_name || undefined}
        actions={
          <button type="button" className="btn btn-ghost" onClick={() => void reload()} disabled={loading}>
            {loading ? "Loading…" : "Refresh"}
          </button>
        }
      />
      {error && <div className="alert">{error}</div>}

      <div className="member-grid">
        <div className="panel">
          <h3>Profile</h3>
          <dl className="detail-list">
            <dt>Username</dt>
            <dd>{data.username || "—"}</dd>
            <dt>Email</dt>
            <dd>{data.profile?.email || "—"}</dd>
            <dt>Phone</dt>
            <dd>{data.profile?.phone || "—"}</dd>
            <dt>Registered</dt>
            <dd>{data.profile ? formatDate(data.profile.created_at, true) : "Not registered on the site"}</dd>
            <dt>In Discord server</dt>
            <dd>{data.in_discord_server == null ? "Unknown (bot offline)" : data.in_discord_server ? "Yes" : "No"}</dd>
            <dt>Discord ID</dt>
            <dd className="mono">{data.discord_id}</dd>
          </dl>
        </div>

        <div className="panel">
          <h3>Subscription</h3>
          {sub ? (
            <dl className="detail-list">
              <dt>Type</dt>
              <dd>
                <KindBadge kind={sub.kind} />
              </dd>
              <dt>Status</dt>
              <dd>
                <StatusBadge status={sub.status} />
              </dd>
              <dt>Provider</dt>
              <dd>{sub.stripe_subscription_id ? "Stripe" : sub.kind === "complimentary" ? "Manual (CRM)" : "—"}</dd>
              <dt>Access until</dt>
              <dd>{sub.current_period_end ? formatDate(sub.current_period_end, true) : active ? "No end date" : "—"}</dd>
              {!active && (
                <>
                  <dt>Canceled at</dt>
                  <dd>{formatDate(sub.canceled_at, true)}</dd>
                </>
              )}
              {sub.stripe_subscription_id && (
                <>
                  <dt>Stripe ID</dt>
                  <dd className="mono">{sub.stripe_subscription_id}</dd>
                </>
              )}
            </dl>
          ) : (
            <p className="muted">No subscription.</p>
          )}
          {active && (
            <button type="button" className="btn btn-danger-ghost" onClick={() => setDialog("cancel")}>
              Cancel subscription
            </button>
          )}
        </div>
      </div>

      <GrantPanel data={data} notify={notify} onDone={reload} />

      <div className="panel">
        <h3>Access history</h3>
        <div className="table-card flat">
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Event</th>
                <th>Until</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {data.history.length === 0 ? (
                <EmptyRow cols={4} text="No admin actions yet." />
              ) : (
                data.history.map((h) => (
                  <tr key={h.id}>
                    <td data-label="Date">{formatDate(h.created_at, true)}</td>
                    <td data-label="Event">{EVENT_LABEL[h.event_type] ?? h.event_type}</td>
                    <td data-label="Until">{h.until ? formatDate(h.until, true) : "—"}</td>
                    <td data-label="Reason">{h.reason || "—"}</td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <div className="panel">
        <h3>Payments</h3>
        <div className="table-card flat">
          <table className="data-table">
            <thead>
              <tr>
                <th>Date</th>
                <th>Status</th>
                <th>Amount</th>
                <th>Invoice</th>
              </tr>
            </thead>
            <tbody>
              {data.payments.length === 0 ? (
                <EmptyRow cols={4} text="No payments." />
              ) : (
                data.payments.map((p) => (
                  <tr key={`${p.invoice_id}-${p.status}`}>
                    <td data-label="Date">{formatDate(p.date, true)}</td>
                    <td data-label="Status">
                      <StatusBadge status={p.status} />
                    </td>
                    <td data-label="Amount">{money(p.amount, p.currency)}</td>
                    <td data-label="Invoice" className="mono">
                      {p.invoice_id}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <MessagePanel data={data} notify={notify} onDone={reload} />

      <div className="panel panel-danger">
        <h3>Delete user</h3>
        <p className="muted">
          Deletes the website account, cancels any subscription and removes PLAYER. They stay in Discord as NPC.
        </p>
        <button type="button" className="btn btn-danger" onClick={() => setDialog("delete")}>
          Delete user
        </button>
      </div>

      {dialog === "cancel" && sub && (
        <ConfirmDangerDialog
          title={`Cancel subscription of ${name}`}
          confirmWord={name}
          confirmLabel="Cancel subscription"
          description={
            <p>
              {sub.stripe_subscription_id
                ? "The Stripe subscription is canceled now (no further charges) and"
                : "The complimentary access ends now and"}{" "}
              the PLAYER role is removed.
            </p>
          }
          onClose={() => setDialog(null)}
          onConfirm={async (reason) => {
            await crm.cancelSubscription(data.discord_id, reason);
            notify(`The subscription of ${name} was canceled.`);
            setDialog(null);
            await reload();
          }}
        />
      )}
      {dialog === "delete" && (
        <ConfirmDangerDialog
          title={`Delete ${name}`}
          confirmWord={name}
          confirmLabel="Delete user"
          description={<p>This deletes the website account and the CRM profile. It cannot be undone.</p>}
          onClose={() => setDialog(null)}
          onConfirm={async (reason) => {
            await crm.deleteUser(data.discord_id, reason);
            notify(`${name} was deleted.`);
            window.location.hash = "/users";
          }}
        />
      )}
    </section>
  );
}

function GrantPanel({
  data,
  notify,
  onDone,
}: {
  data: MemberDetail;
  notify: (msg: string) => void;
  onDone: () => Promise<void>;
}) {
  const [days, setDays] = useState("30");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const sub = data.subscription;
  const paid = sub?.is_active && sub.kind === "paid";
  const extending = sub?.is_active && sub.kind === "complimentary";
  const n = Number(days);
  const valid = Number.isInteger(n) && n >= 1 && n <= 365 && reason.trim().length >= 3;

  return (
    <div className="panel">
      <h3>Complimentary access</h3>
      {paid ? (
        <p className="muted">This member pays through Stripe. Cancel that subscription before granting free access.</p>
      ) : (
        <form
          className="grant-form"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            setError("");
            try {
              const res = await crm.grantSubscription(data.discord_id, reason.trim(), undefined, n);
              notify(
                `${res.extended ? "Extended" : "Granted"} access for ${data.username || data.discord_id} until ${formatDate(res.until)}.`
              );
              setReason("");
              await onDone();
            } catch (err) {
              setError(errorText(err));
            } finally {
              setBusy(false);
            }
          }}
        >
          <p className="muted">
            {extending
              ? "Adds days to the current complimentary access."
              : "Gives PLAYER access for free, with no Stripe charge. It ends by itself after the chosen days."}
          </p>
          <div className="grant-row">
            <label className="field">
              <span>Days (1-365)</span>
              <input type="number" min={1} max={365} value={days} onChange={(e) => setDays(e.target.value)} />
            </label>
            <label className="field grow">
              <span>Reason</span>
              <input
                value={reason}
                maxLength={500}
                onChange={(e) => setReason(e.target.value)}
                placeholder="e.g. Giveaway winner"
              />
            </label>
            <button type="submit" className="btn btn-accent" disabled={!valid || busy}>
              {busy ? "Working…" : extending ? "Extend access" : "Grant access"}
            </button>
          </div>
          {error && <div className="alert">{error}</div>}
        </form>
      )}
    </div>
  );
}

function MessagePanel({
  data,
  notify,
  onDone,
}: {
  data: MemberDetail;
  notify: (msg: string) => void;
  onDone: () => Promise<void>;
}) {
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  return (
    <div className="panel">
      <h3>Send a private Discord message</h3>
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          setBusy(true);
          setError("");
          try {
            await crm.sendMessage(data.discord_id, message.trim());
            notify(`Message sent to ${data.username || data.discord_id}.`);
            setMessage("");
            await onDone();
          } catch (err) {
            setError(errorText(err));
          } finally {
            setBusy(false);
          }
        }}
      >
        <label className="field">
          <span>Message ({message.length}/1000)</span>
          <textarea rows={3} maxLength={1000} value={message} onChange={(e) => setMessage(e.target.value)} />
        </label>
        <button type="submit" className="btn btn-accent" disabled={!message.trim() || busy}>
          {busy ? "Sending…" : "Send message"}
        </button>
        {error && <div className="alert">{error}</div>}
      </form>
    </div>
  );
}
