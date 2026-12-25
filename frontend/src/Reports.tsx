import { useEffect, useState } from "react";
import { ApiError, type CompanyReport } from "./api";
import { formatMoney } from "./money";
import { QuickBooksExport, type QuickBooksDownload } from "./QuickBooksExport";

export type ReportsApi = { summary: (start: string, end: string) => Promise<CompanyReport>; quickbooks?: QuickBooksDownload };

const usd = (minor: number) => formatMoney(minor, "USD");
const showDay = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric" });
const iso = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const serviceName = (key: string) => key.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());

export type RangeKey = "today" | "week" | "month" | "last_month" | "custom";
const RANGE_LABELS: Record<Exclude<RangeKey, "custom">, string> = {
  today: "Today", week: "This week", month: "This month", last_month: "Last month"
};

/** The first and last day of a preset range, from the given day (weeks start on Monday). */
export function presetRange(key: Exclude<RangeKey, "custom">, today: Date): { start: string; end: string } {
  const day = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  if (key === "today") return { start: iso(day), end: iso(day) };
  if (key === "week") {
    const monday = new Date(day);
    monday.setDate(day.getDate() - ((day.getDay() + 6) % 7));
    return { start: iso(monday), end: iso(day) };
  }
  if (key === "month") return { start: iso(new Date(day.getFullYear(), day.getMonth(), 1)), end: iso(day) };
  return {
    start: iso(new Date(day.getFullYear(), day.getMonth() - 1, 1)),
    end: iso(new Date(day.getFullYear(), day.getMonth(), 0))
  };
}

/** Print just the report (the rest of the screen is hidden while printing). */
function printReport() {
  document.body.classList.add("printing-report");
  try { window.print(); } finally { document.body.classList.remove("printing-report"); }
}

export function ReportsPage({ api, today = new Date() }: { api: ReportsApi; today?: Date }) {
  const [range, setRange] = useState<RangeKey>("today");
  const [start, setStart] = useState(() => presetRange("today", today).start);
  const [end, setEnd] = useState(() => presetRange("today", today).end);
  const [report, setReport] = useState<CompanyReport | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!start || !end) return;
    let live = true;
    setError("");
    api.summary(start, end)
      .then(result => { if (live) setReport(result); })
      .catch(err => { if (live) { setReport(null); setError(err instanceof ApiError && err.status === 403 ? "Reports show money, so they're for the owner and billing roles." : err instanceof ApiError ? err.message : "The report could not be loaded."); } });
    return () => { live = false; };
  }, [api, start, end]);

  function pick(key: Exclude<RangeKey, "custom">) {
    const next = presetRange(key, today);
    setRange(key); setStart(next.start); setEnd(next.end);
  }

  const activeDays = report?.days.filter(row => row.calls || row.invoiced_minor || row.collected_minor) ?? [];
  return <section className="panel reports">
    <div className="report-controls" aria-label="Report dates">
      {(Object.keys(RANGE_LABELS) as Exclude<RangeKey, "custom">[]).map(key =>
        <button key={key} type="button" className={range === key ? "primary" : "secondary"} aria-pressed={range === key} onClick={() => pick(key)}>{RANGE_LABELS[key]}</button>)}
      <label>From<input type="date" value={start} max={end || undefined} onChange={event => { setRange("custom"); setStart(event.target.value); }} /></label>
      <label>To<input type="date" value={end} min={start || undefined} onChange={event => { setRange("custom"); setEnd(event.target.value); }} /></label>
      <button type="button" className="secondary" onClick={printReport}>Print</button>
    </div>
    {report && api.quickbooks && <QuickBooksExport download={api.quickbooks} start={start} end={end} />}
    {error && <p className="error" role="alert">{error}</p>}
    {!report && !error && <p className="muted" role="status">Loading the report…</p>}
    {report && <>
      <div className="aging-totals report-totals">
        <div><span>Calls received</span><strong>{report.calls.total}</strong></div>
        <div><span>Completed</span><strong>{report.calls.completed}</strong></div>
        <div><span>Invoiced ({report.money.invoice_count})</span><strong>{usd(report.money.invoiced_minor)}</strong></div>
        <div><span>Collected</span><strong>{usd(report.money.collected_minor)}</strong></div>
        <div><span>Still owed today</span><strong>{usd(report.money.outstanding_now_minor)}</strong></div>
      </div>
      <p className="fine-print">
        {report.calls.cancelled} cancelled, {report.calls.unable_to_service} unable to service, {report.calls.open} still open.
        {report.money.refunded_minor > 0 && ` Collected is ${usd(report.money.paid_minor)} in payments less ${usd(report.money.refunded_minor)} in refunds.`}
      </p>

      <h3>Calls by service</h3>
      {Object.keys(report.calls.by_service).length === 0 ? <p className="muted">No calls in these dates.</p> : <table>
        <thead><tr><th>Service</th><th>Calls</th></tr></thead>
        <tbody>{Object.entries(report.calls.by_service).map(([service, count]) => <tr key={service}><td>{serviceName(service)}</td><td>{count}</td></tr>)}</tbody>
      </table>}

      <h3>Drivers</h3>
      {report.drivers.length === 0 ? <p className="muted">No driver completed a call in these dates.</p> : <table>
        <thead><tr><th>Driver</th><th>Calls completed</th><th>Invoiced</th><th>Not invoiced yet</th></tr></thead>
        <tbody>{report.drivers.map(row => <tr key={row.driver_id}>
          <td>{row.name}</td><td>{row.completed_calls}</td><td>{usd(row.invoiced_minor)}</td><td>{row.uninvoiced_calls}</td>
        </tr>)}</tbody>
      </table>}

      <h3>By day</h3>
      {activeDays.length === 0 ? <p className="muted">Nothing happened in these dates.</p> : <table>
        <thead><tr><th>Day</th><th>Calls</th><th>Invoiced</th><th>Collected</th></tr></thead>
        <tbody>{activeDays.map(row => <tr key={row.date}>
          <td>{showDay(row.date)}</td><td>{row.calls}</td><td>{usd(row.invoiced_minor)}</td><td>{usd(row.collected_minor)}</td>
        </tr>)}</tbody>
      </table>}
      <p className="fine-print">Calls count by the day they came in. Invoiced counts invoices issued in these dates, and collected counts payments by the date received, less refunds. Voided entries never count. Still owed is today's total, whatever dates you pick.</p>
    </>}
  </section>;
}
