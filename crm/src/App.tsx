import { useCallback, useEffect, useState } from "react";
import { api, setAdminKey, storedAdminKey } from "./api";
import GamePage from "./GamePage";
import AuditPage from "./pages/AuditPage";
import DashboardPage from "./pages/DashboardPage";
import MemberPage from "./pages/MemberPage";
import PaymentsPage from "./pages/PaymentsPage";
import ReportsPage from "./pages/ReportsPage";
import SubscriptionsPage from "./pages/SubscriptionsPage";
import UsersPage from "./pages/UsersPage";
import { errorText } from "./ui";

export const TABS = [
  { id: "dashboard", label: "Dashboard" },
  { id: "users", label: "Users" },
  { id: "subscriptions", label: "Subscriptions" },
  { id: "payments", label: "Payments" },
  { id: "reports", label: "Reports" },
  { id: "game", label: "Game" },
  { id: "audit", label: "Audit Logs" },
] as const;
export type Tab = (typeof TABS)[number]["id"];

function tabFromHash(): Tab {
  const id = window.location.hash.replace(/^#\/?/, "").split("/")[0];
  return (TABS.find((t) => t.id === id)?.id ?? "dashboard") as Tab;
}

/** "#/users/<discord id>" opens one member's page. */
function memberFromHash(): string | null {
  const m = window.location.hash.match(/^#\/users\/(\d{5,25})/);
  return m ? m[1] : null;
}

export default function App() {
  const [key, setKey] = useState("");
  const [authenticated, setAuthenticated] = useState(false);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [restoring, setRestoring] = useState(true);

  useEffect(() => {
    const saved = storedAdminKey();
    if (!saved) {
      setRestoring(false);
      return;
    }
    setAdminKey(saved);
    api
      .status()
      .then(() => setAuthenticated(true))
      .catch(() => setAdminKey(""))
      .finally(() => setRestoring(false));
  }, []);

  if (restoring) {
    return (
      <div className="login-wrap">
        <div className="spinner" />
      </div>
    );
  }
  if (authenticated) {
    return (
      <Shell
        onSignOut={() => {
          setAdminKey("");
          setAuthenticated(false);
        }}
      />
    );
  }
  return (
    <div className="login-wrap">
      <form
        className="login-card"
        onSubmit={async (event) => {
          event.preventDefault();
          setLoading(true);
          setError("");
          setAdminKey(key);
          try {
            await api.status();
            setAuthenticated(true);
            setKey("");
          } catch (err) {
            setAdminKey("");
            setError(errorText(err));
          } finally {
            setLoading(false);
          }
        }}
      >
        <div className="brand-icon">MS</div>
        <h1>Meme Stock Admin</h1>
        <p className="muted">Enter your admin access key to open the CRM.</p>
        <label className="field">
          <span>Admin access key</span>
          <input
            id="admin-key"
            type="password"
            autoComplete="current-password"
            required
            value={key}
            onChange={(event) => setKey(event.target.value)}
          />
        </label>
        <button type="submit" className="btn btn-accent btn-block" disabled={loading}>
          {loading ? "Connecting…" : "Sign in"}
        </button>
        {error && (
          <div className="alert" role="alert">
            {error}
          </div>
        )}
      </form>
    </div>
  );
}

function Shell({ onSignOut }: { onSignOut: () => void }) {
  const [tab, setTab] = useState<Tab>(tabFromHash);
  const [memberId, setMemberId] = useState<string | null>(memberFromHash);
  const [toast, setToast] = useState("");

  useEffect(() => {
    const onHash = () => {
      setTab(tabFromHash());
      setMemberId(memberFromHash());
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const go = useCallback((next: Tab) => {
    window.location.hash = `/${next}`;
    setTab(next);
  }, []);

  const notify = useCallback((msg: string) => {
    setToast(msg);
    window.setTimeout(() => setToast(""), 4500);
  }, []);

  return (
    <div className={`shell ${tab === "game" ? "shell-game" : ""}`}>
      <header className="topbar">
        <div className="topbar-title">
          <span className="brand-icon brand-icon-sm">MS</span>
          <span>MEME STOCK • CRM</span>
        </div>
        <nav className="tabs" aria-label="Sections">
          {TABS.map((t) => (
            <a
              key={t.id}
              href={`#/${t.id}`}
              className={`tab ${tab === t.id ? "tab-active" : ""}`}
              aria-current={tab === t.id ? "page" : undefined}
            >
              {t.label}
            </a>
          ))}
          <button type="button" className="tab tab-logout" onClick={onSignOut}>
            Logout
          </button>
        </nav>
      </header>
      <main className="content">
        {tab === "dashboard" && <DashboardPage go={go} />}
        {tab === "users" && memberId && <MemberPage key={memberId} discordId={memberId} notify={notify} />}
        {tab === "users" && !memberId && <UsersPage notify={notify} />}
        {tab === "subscriptions" && <SubscriptionsPage notify={notify} />}
        {tab === "payments" && <PaymentsPage />}
        {tab === "reports" && <ReportsPage />}
        {tab === "game" && <GamePage />}
        {tab === "audit" && <AuditPage />}
      </main>
      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </div>
  );
}
