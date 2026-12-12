import { useCallback, useEffect, useState, type ReactNode } from "react";

export function formatDate(iso: string | null | undefined, withTime = false): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    year: "numeric",
    month: "short",
    day: "numeric",
    ...(withTime ? { hour: "2-digit", minute: "2-digit" } : {}),
  });
}

export function money(amount: number, currency = "USD"): string {
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency }).format(amount);
  } catch {
    return `${amount.toFixed(2)} ${currency}`;
  }
}

export function errorText(e: unknown): string {
  const msg = e instanceof Error ? e.message : String(e);
  if (/Failed to fetch|NetworkError|timed out|TimeoutError/i.test(msg)) {
    return "The server did not answer. Check that the bot is running on Railway, then try again.";
  }
  return msg;
}

/** Load data once, with reload and loading/error state. */
export function useLoad<T>(load: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const reload = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setData(await load());
    } catch (e) {
      setError(errorText(e));
    } finally {
      setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => {
    void reload();
  }, [reload]);
  return { data, error, loading, reload };
}

const KIND_LABEL: Record<string, string> = {
  paid: "Paid",
  complimentary: "Complimentary",
  ended: "Ended",
  none: "No subscription",
};

export function KindBadge({ kind }: { kind: string }) {
  return <span className={`badge badge-${kind}`}>{KIND_LABEL[kind] ?? kind}</span>;
}

export function StatusBadge({ status }: { status: string }) {
  const tone =
    status === "succeeded" || status === "active" || status === "trialing"
      ? "ok"
      : status === "failed" || status === "payment_failed" || status === "canceled"
        ? "bad"
        : "neutral";
  return <span className={`badge badge-${tone}`}>{status.replace(/_/g, " ") || "—"}</span>;
}

export function PageHeader({
  title,
  subtitle,
  actions,
}: {
  title: string;
  subtitle?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div>
        <h2>{title}</h2>
        {subtitle && <p className="page-subtitle">{subtitle}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

export function SearchBox({
  value,
  onChange,
  placeholder = "Search by username…",
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
}) {
  return (
    <div className="search-box">
      <span aria-hidden>⌕</span>
      <input
        type="search"
        value={value}
        placeholder={placeholder}
        onChange={(e) => onChange(e.target.value)}
        aria-label={placeholder}
      />
      {value && (
        <button type="button" className="search-clear" onClick={() => onChange("")} aria-label="Clear search">
          ×
        </button>
      )}
    </div>
  );
}

export function matches(query: string, ...fields: (string | null | undefined)[]): boolean {
  const q = query.trim().toLowerCase().replace(/^@/, "");
  if (!q) return true;
  return fields.some((f) => (f || "").toLowerCase().includes(q));
}

export function Modal({
  title,
  children,
  onClose,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="modal-backdrop" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal" role="dialog" aria-modal="true" aria-label={title}>
        <div className="modal-head">
          <h3>{title}</h3>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="Close">
            ×
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}

/**
 * A destructive action: the admin types the username (or Discord ID) and a reason.
 */
export function ConfirmDangerDialog({
  title,
  description,
  confirmWord,
  confirmLabel,
  onConfirm,
  onClose,
}: {
  title: string;
  description: ReactNode;
  confirmWord: string;
  confirmLabel: string;
  onConfirm: (reason: string) => Promise<void>;
  onClose: () => void;
}) {
  const [typed, setTyped] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const ok = typed.trim().toLowerCase() === confirmWord.toLowerCase() && reason.trim().length >= 5;
  return (
    <Modal title={title} onClose={busy ? () => {} : onClose}>
      <div className="modal-body">
        <div className="danger-note">{description}</div>
        <label className="field">
          <span>Reason (saved in the audit log)</span>
          <textarea
            rows={2}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="e.g. Test account, requested by the member"
          />
        </label>
        <label className="field">
          <span>
            Type <strong className="mono">{confirmWord}</strong> to confirm
          </span>
          <input value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        </label>
        {error && <div className="alert">{error}</div>}
      </div>
      <div className="modal-foot">
        <button type="button" className="btn btn-ghost" onClick={onClose} disabled={busy}>
          Cancel
        </button>
        <button
          type="button"
          className="btn btn-danger"
          disabled={!ok || busy}
          onClick={async () => {
            setBusy(true);
            setError("");
            try {
              await onConfirm(reason.trim());
            } catch (e) {
              setError(errorText(e));
              setBusy(false);
            }
          }}
        >
          {busy ? "Working…" : confirmLabel}
        </button>
      </div>
    </Modal>
  );
}

export function EmptyRow({ cols, text }: { cols: number; text: string }) {
  return (
    <tr>
      <td colSpan={cols} className="empty-hint">
        {text}
      </td>
    </tr>
  );
}

export function LoadingBlock() {
  return (
    <div className="loading-block">
      <div className="spinner" />
    </div>
  );
}
