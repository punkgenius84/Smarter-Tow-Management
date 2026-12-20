import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type Branding, type CustomerStatement, type Job, type JobPayments, type MoneyInput, type PaymentEntry, type Receivables } from "./api";
import { StatementSheet } from "./Statements";
import { formatMoney } from "./money";

export type PaymentsApi = {
  load: (jobId: string) => Promise<JobPayments>;
  pay: (jobId: string, body: MoneyInput) => Promise<JobPayments>;
  refund: (jobId: string, body: MoneyInput) => Promise<JobPayments>;
  voidEntry: (entryId: string, reason: string, idempotencyKey: string) => Promise<JobPayments>;
  receivables: () => Promise<Receivables>;
};

export const METHOD_LABELS: Record<string, string> = {
  cash: "Cash", check: "Check", card_terminal: "Card (outside terminal)", ach: "Bank transfer",
  motor_club: "Motor club", account: "Account billing", other: "Other"
};
const STATUS_LABELS: Record<string, string> = { unpaid: "Unpaid", partial: "Partly paid", paid: "Paid in full", not_invoiced: "Not invoiced" };
const BUCKET_LABELS: Record<string, string> = { "0_30": "0–30 days", "31_60": "31–60 days", "61_90": "61–90 days", over_90: "Over 90 days" };
const usd = (minor: number) => formatMoney(minor, "USD");
const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString();
// 13–19 digits, maybe split by spaces or dashes: looks like a card number.
const CARD_NUMBER = /(?:\d[ -]?){12,18}\d/;

/** Letters only: the server refuses keys with card-number-like runs of digits. */
export function newKey(kind: string): string {
  const bytes = new Uint8Array(24);
  if (typeof crypto !== "undefined" && "getRandomValues" in crypto) crypto.getRandomValues(bytes);
  else for (let i = 0; i < bytes.length; i++) bytes[i] = Math.floor(Math.random() * 256);
  return `${kind}-${Array.from(bytes, b => String.fromCharCode(97 + (b % 26))).join("")}`;
}

function problem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't do this. Ask an owner or billing.";
    if ([404, 409, 422, 429].includes(err.status)) return err.message;
  }
  return fallback;
}

/** "125.50" style dollars, at most 2 decimal places. */
export function validAmount(value: string): boolean {
  return /^\d{1,8}(\.\d{1,2})?$/.test(value.trim()) && Number(value) > 0;
}

function entryText(e: PaymentEntry): string {
  if (e.kind === "void") return `Void: ${e.note ?? ""}`;
  const what = e.kind === "refund" ? "Refund" : "Payment";
  const bits = [`${what} · ${METHOD_LABELS[e.method ?? ""] ?? e.method}`];
  if (e.reference) bits.push(e.reference);
  if (e.payer_name) bits.push(`from ${e.payer_name}`);
  if (e.kind === "refund" && e.note) bits.push(e.note);
  return bits.join(" · ");
}

const EMPTY = { amount: "", method: "cash", reference: "", payer: "", received_on: "", note: "" };

/** Balance and payment history for one job's invoice, with forms by permission. */
export function JobPaymentsPanel({ job, api }: { job: Job; api: PaymentsApi }) {
  const [data, setData] = useState<JobPayments | null>(null);
  const [hidden, setHidden] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [mode, setMode] = useState<"payment" | "refund">("payment");
  const [form, setForm] = useState(EMPTY);
  const [voidReasons, setVoidReasons] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  // One key per distinct request, kept until it succeeds, so a retry after a dropped
  // connection never records the same money twice.
  const keys = useRef(new Map<string, string>());

  const reload = useCallback(() => {
    setLoadError("");
    api.load(job.id).then(setData).catch(err => {
      if (err instanceof ApiError && err.status === 403) setHidden(true);
      else setLoadError("Payments could not be loaded.");
    });
  }, [api, job.id]);
  useEffect(() => { reload(); }, [reload]);

  if (hidden) return null;
  if (!data) return <div className="workflow-step"><h3>Payments</h3>{loadError ? <p className="error" role="alert">{loadError}</p> : <p className="muted" role="status">Loading payments…</p>}</div>;
  if (data.status === "not_invoiced") {
    return <div className="workflow-step"><h3>Payments</h3>
      <p className="fine-print">Payments can be recorded once this job's invoice is issued.</p>
      <button className="secondary" onClick={reload}>Check again</button>
    </div>;
  }

  const cardProblem = [form.reference, form.payer, form.note].some(v => CARD_NUMBER.test(v))
    ? "Don't type card numbers. Use the terminal's receipt or approval number." : "";
  const needsNote = mode === "refund" && !form.note.trim();
  const limit = mode === "payment" ? data.balance_minor : data.paid_minor - data.refunded_minor;
  const canSubmit = !busy && validAmount(form.amount) && !cardProblem && !needsNote && limit > 0;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!canSubmit) return;
    const body = {
      amount: form.amount.trim(), method: form.method, reference: form.reference.trim() || null,
      payer_name: form.payer.trim() || null, received_on: form.received_on || null, note: form.note.trim() || null
    };
    const requestId = JSON.stringify([mode, job.id, body]);
    const key = keys.current.get(requestId) ?? newKey(mode);
    keys.current.set(requestId, key);
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await (mode === "payment" ? api.pay : api.refund)(job.id, { ...body, idempotency_key: key });
      keys.current.delete(requestId);
      setData(next); setForm(EMPTY);
      setNotice(`${mode === "payment" ? "Payment" : "Refund"} of ${usd(Math.round(Number(body.amount) * 100))} recorded. Balance: ${usd(next.balance_minor)}.`);
    } catch (err) {
      setError(problem(err, "That wasn't saved. Check your connection and try again; it won't be recorded twice."));
    } finally {
      setBusy(false);
    }
  }

  async function voidOne(entry: PaymentEntry) {
    const reason = (voidReasons[entry.id] ?? "").trim();
    if (!reason) return;
    const requestId = JSON.stringify(["void", entry.id, reason]);
    const key = keys.current.get(requestId) ?? newKey("void");
    keys.current.set(requestId, key);
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await api.voidEntry(entry.id, reason, key);
      keys.current.delete(requestId);
      setData(next); setVoidReasons(r => ({ ...r, [entry.id]: "" }));
      setNotice(`Entry voided. Balance: ${usd(next.balance_minor)}.`);
    } catch (err) {
      setError(problem(err, "The void wasn't saved. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return <div className="workflow-step payments"><h3>Payments</h3>
    <div className="payment-summary">
      <span>Invoice <strong>{usd(data.total_minor)}</strong></span>
      <span>Paid <strong>{usd(data.paid_minor - data.refunded_minor)}</strong></span>
      <span>Balance <strong>{usd(data.balance_minor)}</strong></span>
      <span className={`pill payment-${data.status}`}>{STATUS_LABELS[data.status] ?? data.status}</span>
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="notice" role="status">{notice}</p>}
    {data.entries.length > 0 && <ul className="payment-entries">
      {data.entries.map(e => <li key={e.id} className={e.voided ? "voided" : undefined}>
        <span>{day(e.received_on)} · {entryText(e)}</span>
        <strong>{e.kind === "refund" ? "−" : ""}{usd(e.amount_minor)}</strong>
        <span className="fine-print">by {e.recorded_by}{e.voided ? ` · voided: ${e.voided_reason}` : ""}</span>
        {data.can_adjust && e.kind !== "void" && !e.voided && <span className="void-row">
          <input aria-label={`Reason to void ${usd(e.amount_minor)}`} placeholder="Reason to void" value={voidReasons[e.id] ?? ""} maxLength={1000}
            onChange={event => setVoidReasons(r => ({ ...r, [e.id]: event.target.value }))} />
          <button className="secondary" disabled={busy || !(voidReasons[e.id] ?? "").trim()} onClick={() => voidOne(e)}>Void</button>
        </span>}
      </li>)}
    </ul>}
    {(data.can_record || data.can_adjust) && <form className="form-grid" onSubmit={submit}>
      {data.can_adjust && <label>Record<select value={mode} onChange={event => setMode(event.target.value as "payment" | "refund")}>
        {data.can_record && <option value="payment">Payment received</option>}<option value="refund">Refund paid out</option></select></label>}
      <label>Amount ($)<input inputMode="decimal" value={form.amount} onChange={event => setForm({ ...form, amount: event.target.value })} placeholder={(limit / 100).toFixed(2)} /></label>
      <label>Method<select value={form.method} onChange={event => setForm({ ...form, method: event.target.value })}>
        {Object.entries(METHOD_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <label>Reference (optional)<input value={form.reference} onChange={event => setForm({ ...form, reference: event.target.value })} maxLength={80} placeholder="Check no. or terminal approval no." /></label>
      <label>{mode === "refund" ? "Paid to (optional)" : "Paid by (optional)"}<input value={form.payer} onChange={event => setForm({ ...form, payer: event.target.value })} maxLength={120} /></label>
      <label>Date received<input type="date" value={form.received_on} onChange={event => setForm({ ...form, received_on: event.target.value })} /></label>
      <label className="span-two">{mode === "refund" ? "Why it was refunded" : "Note (optional)"}<input value={form.note} onChange={event => setForm({ ...form, note: event.target.value })} maxLength={1000} /></label>
      {cardProblem && <p className="error span-two" role="alert">{cardProblem}</p>}
      {limit <= 0 && <p className="fine-print span-two">{mode === "payment" ? "Nothing is owed on this invoice." : "Nothing has been paid that could be refunded."}</p>}
      <button className="primary" disabled={!canSubmit}>{busy ? "Saving…" : mode === "payment" ? "Record payment" : "Record refund"}</button>
    </form>}
    <p className="fine-print">This records money already received or paid back. It doesn't charge cards or move money.</p>
  </div>;
}

/** Invoices with money still owed, grouped by how long since they were issued. */
export function ReceivablesPage({ api, statements, openJob }: {
  api: PaymentsApi;
  /** Printable account statements; left out when the company's letterhead isn't loaded. */
  statements?: { branding: Branding; load: (customerId: string) => Promise<CustomerStatement> };
  /** Open the job (to record a payment there); left out when not offered. */
  openJob?: (jobId: string) => void;
}) {
  const [data, setData] = useState<Receivables | null>(null);
  const [statementFor, setStatementFor] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api.receivables().then(result => { if (live) setData(result); })
      .catch(err => { if (live) setError(problem(err, "Receivables could not be loaded.")); });
    return () => { live = false; };
  }, [api]);

  if (error) return <section className="panel"><p className="error" role="alert">{error}</p></section>;
  if (!data) return <section className="panel"><p className="muted" role="status">Loading receivables…</p></section>;
  return <section className="panel receivables">
    <div className="aging-totals">
      <div><span>Total owed</span><strong>{usd(data.total_outstanding_minor)}</strong></div>
      {Object.entries(BUCKET_LABELS).map(([bucket, label]) => <div key={bucket}><span>{label}</span><strong>{usd(data.bucket_totals_minor[bucket] ?? 0)}</strong></div>)}
    </div>
    {data.rows.length === 0 ? <p className="muted">Nothing is owed right now.</p> : <table>
      <thead><tr><th>Job</th><th>Customer</th><th>Issued</th><th>Days</th><th>Invoice</th><th>Paid</th><th>Balance</th></tr></thead>
      <tbody>{data.rows.map(row => <tr key={row.invoice_id}>
        <td>{openJob ? <button type="button" className="link-button" onClick={() => openJob(row.job_id)}>#{row.job_number}</button> : `#${row.job_number}`}</td>
        <td>{row.customer ?? "No customer recorded"}{statements && row.customer_id && <> <button type="button" className="link-button" onClick={() => setStatementFor(row.customer_id ?? "")}>Statement</button></>}</td>
        <td>{day(row.issued_on)}</td>
        <td>{row.days_outstanding}</td>
        <td>{usd(row.total_minor)}</td>
        <td>{usd(row.paid_minor)}</td>
        <td><strong>{usd(row.balance_minor)}</strong></td>
      </tr>)}</tbody>
    </table>}
    <p className="fine-print">Days count calendar days since the invoice was issued, as of {day(data.as_of)}. No late fees or interest are added.</p>
    {statements && statementFor && <StatementSheet customerId={statementFor} branding={statements.branding} load={statements.load} onClose={() => setStatementFor("")} />}
  </section>;
}
