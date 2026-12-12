import { useState } from "react";
import { downloadReport, type ReportKind } from "../api";
import { PageHeader, errorText } from "../ui";

export type Range = { start: string; end: string };

const iso = (d: Date) => d.toISOString().slice(0, 10);

export const PRESETS: { id: string; label: string; range: () => Range }[] = [
  {
    id: "7d",
    label: "Last 7 days",
    range: () => ({ start: iso(new Date(Date.now() - 6 * 864e5)), end: iso(new Date()) }),
  },
  {
    id: "30d",
    label: "Last 30 days",
    range: () => ({ start: iso(new Date(Date.now() - 29 * 864e5)), end: iso(new Date()) }),
  },
  {
    id: "month",
    label: "This month",
    range: () => {
      const n = new Date();
      return { start: iso(new Date(Date.UTC(n.getFullYear(), n.getMonth(), 1))), end: iso(n) };
    },
  },
  {
    id: "last-month",
    label: "Last month",
    range: () => {
      const n = new Date();
      return {
        start: iso(new Date(Date.UTC(n.getFullYear(), n.getMonth() - 1, 1))),
        end: iso(new Date(Date.UTC(n.getFullYear(), n.getMonth(), 0))),
      };
    },
  },
  {
    id: "year",
    label: "This year",
    range: () => {
      const n = new Date();
      return { start: iso(new Date(Date.UTC(n.getFullYear(), 0, 1))), end: iso(n) };
    },
  },
  { id: "all", label: "All time", range: () => ({ start: "", end: "" }) },
];

export function RangePicker({ value, onChange }: { value: Range; onChange: (r: Range) => void }) {
  const [preset, setPreset] = useState("30d");
  return (
    <div className="range-picker">
      <div className="segmented segmented-wrap">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            className={preset === p.id ? "active" : ""}
            onClick={() => {
              setPreset(p.id);
              onChange(p.range());
            }}
          >
            {p.label}
          </button>
        ))}
      </div>
      <div className="date-inputs">
        <label>
          From
          <input
            type="date"
            value={value.start}
            max={value.end || undefined}
            onChange={(e) => {
              setPreset("custom");
              onChange({ ...value, start: e.target.value });
            }}
          />
        </label>
        <label>
          To
          <input
            type="date"
            value={value.end}
            min={value.start || undefined}
            onChange={(e) => {
              setPreset("custom");
              onChange({ ...value, end: e.target.value });
            }}
          />
        </label>
      </div>
    </div>
  );
}

export function DownloadButtons({ kind, range }: { kind: ReportKind; range: Range }) {
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState("");
  const run = async (format: "xlsx" | "docx") => {
    setBusy(format);
    setError("");
    try {
      await downloadReport(kind, format, range.start || undefined, range.end || undefined);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(null);
    }
  };
  return (
    <div className="download-buttons">
      <button type="button" className="btn btn-excel" disabled={busy !== null} onClick={() => void run("xlsx")}>
        {busy === "xlsx" ? "Preparing…" : "⬇ Excel"}
      </button>
      <button type="button" className="btn btn-word" disabled={busy !== null} onClick={() => void run("docx")}>
        {busy === "docx" ? "Preparing…" : "⬇ Word"}
      </button>
      {error && <span className="inline-error">{error}</span>}
    </div>
  );
}

const REPORTS: { kind: ReportKind; title: string; text: string }[] = [
  {
    kind: "payments",
    title: "Payments",
    text: "Every Stripe charge in the period: successful and failed, amount, member, with total revenue.",
  },
  {
    kind: "subscriptions",
    title: "Subscriptions",
    text: "Subscriptions started in the period: paid, complimentary and ended, with renewal dates.",
  },
  {
    kind: "users",
    title: "Registered users",
    text: "Accounts registered in the period, with contact details, marketing consent and subscription.",
  },
];

export default function ReportsPage() {
  const [range, setRange] = useState<Range>(PRESETS[1].range());
  return (
    <section className="page">
      <PageHeader
        title="Reports"
        subtitle="Choose a period, then download any report as an Excel or Word file."
      />
      <div className="card">
        <h4 className="card-title">Period</h4>
        <RangePicker value={range} onChange={setRange} />
      </div>
      <div className="report-grid">
        {REPORTS.map((r) => (
          <div key={r.kind} className="card report-card">
            <h4 className="card-title">{r.title}</h4>
            <p className="muted">{r.text}</p>
            <DownloadButtons kind={r.kind} range={range} />
          </div>
        ))}
      </div>
    </section>
  );
}
