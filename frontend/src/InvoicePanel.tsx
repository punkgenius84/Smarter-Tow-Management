import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isTowingService, type Approver, type Branding, type InvoiceRequest, type Job, type PricingDocument } from "./api";
import { PrintSheet } from "./PrintDocument";
import { formatMoney } from "./money";

const DOCUMENT_LABELS: Record<string, string> = {
  estimate_sent: "Estimate",
  quote_accepted: "Accepted quote",
  invoice_issued: "Invoice"
};
export const documentLabel = (type: string) => DOCUMENT_LABELS[type] ?? type.replaceAll("_", " ");

type MilesSource = NonNullable<InvoiceRequest["miles_source"]>;

function newKey(): string {
  const random = typeof crypto !== "undefined" && "randomUUID" in crypto
    ? crypto.randomUUID()
    : `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  return `invoice-${random}`;
}

function loadMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return "Your role can't view pricing for this job.";
  if (err instanceof ApiError && err.status === 404) return "This job is no longer available.";
  return "Pricing history could not be loaded. Try again.";
}

const PERCENT = /^\d{1,2}(\.\d{1,2})?$/;

/** The same rule the server applies: more than 0, less than 100, at most two decimals. */
export function percentProblem(value: string): string {
  const text = value.trim();
  if (!text) return "Enter the discount percent.";
  if (!PERCENT.test(text)) return "Use a number like 10 or 12.5, with at most two decimals.";
  const number = Number(text);
  if (!(number > 0 && number < 100)) return "The discount must be more than 0 and less than 100 percent.";
  return "";
}

function issueMessage(err: unknown, discounted: boolean): { text: string; stale: boolean } {
  if (err instanceof ApiError) {
    if (err.status === 403 && /price approval failed/i.test(err.message)) {
      return { text: "The approver or PIN wasn't accepted. Check both and try again. Repeated wrong PINs lock the approver out for a while.", stale: false };
    }
    if (err.status === 403) {
      return { text: discounted ? "Your role can't issue this invoice with a discount. Ask a manager or billing user." : "Your role can't issue invoices. Ask a manager or billing user.", stale: false };
    }
    if (err.status === 409) return { text: `${err.message} Reload the job, review it, then issue again.`, stale: true };
    if (err.status === 429) return { text: "Too many requests. Wait a moment and try again.", stale: false };
    if (err.status === 422) return { text: err.message, stale: false };
  }
  return { text: "The invoice request didn't finish. Retrying is safe: it can't create a second invoice.", stale: false };
}

/**
 * Pricing history and invoice issuance for one job. `load` and `issue` must already be bound to
 * the active company and job; the caller remounts this with `key={job.id}`. Rendering the button
 * says nothing about permission: the server decides, and a 403 is shown as such.
 */
/** One estimate, quote or invoice laid out for paper: the company's header, the job, the lines and the total. */
export function PrintedPricingDocument({ doc, job, branding, customerName, onClose }: {
  doc: PricingDocument; job: Job; branding: Branding; customerName?: string | null; onClose: () => void;
}) {
  const title = documentLabel(doc.document_type);
  const adjustments = doc.payload?.totals?.adjustments_minor;
  return <PrintSheet branding={branding} title={title} onClose={onClose}>
    <dl className="print-facts">
      <div><dt>{title} date</dt><dd>{new Date(doc.created_at).toLocaleDateString()}</dd></div>
      <div><dt>Job</dt><dd>#{job.number}</dd></div>
      {customerName && <div><dt>Customer</dt><dd>{customerName}</dd></div>}
      <div><dt>Service</dt><dd>{job.service_type.replaceAll("_", " ")}</dd></div>
      <div><dt>Pickup</dt><dd>{job.pickup_address}</dd></div>
      {job.destination_address && <div><dt>Destination</dt><dd>{job.destination_address}</dd></div>}
    </dl>
    <table className="print-lines">
      <thead><tr><th scope="col">Item</th><th scope="col">Amount</th></tr></thead>
      <tbody>
        {(doc.payload?.lines ?? []).map((line, index) => <tr key={`${line.code}-${index}`}><td>{line.code.replaceAll("_", " ")}</td><td>{formatMoney(line.amount_minor, doc.currency)}</td></tr>)}
        {typeof adjustments === "number" && adjustments !== 0 && <tr><td>Adjustments</td><td>{formatMoney(adjustments, doc.currency)}</td></tr>}
      </tbody>
      <tfoot><tr><th scope="row">Total</th><td><strong>{formatMoney(doc.total_minor, doc.currency)}</strong></td></tr></tfoot>
    </table>
    {doc.document_type === "estimate_sent" && <p className="print-note">This is an estimate. The final bill is based on the work done.</p>}
  </PrintSheet>;
}

export function InvoicePanel({ job, load, issue, onJobStale, loadApprovers, branding = null, customerName = null }: {
  job: Job;
  load: () => Promise<PricingDocument[]>;
  issue: (body: InvoiceRequest) => Promise<PricingDocument>;
  onJobStale: () => Promise<void> | void;
  /** Managers and owners who can approve a discount. Without it, no discount is offered. */
  loadApprovers?: () => Promise<Approver[]>;
  /** The company's document branding; without it, no Print button is offered. */
  branding?: Branding | null;
  customerName?: string | null;
}) {
  const [printing, setPrinting] = useState<PricingDocument | null>(null);
  const [documents, setDocuments] = useState<PricingDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailure, setLoadFailure] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [milesSource, setMilesSource] = useState<MilesSource | "">("");
  const [issuing, setIssuing] = useState(false);
  const [issueFailure, setIssueFailure] = useState("");
  const [stale, setStale] = useState(false);
  const [notice, setNotice] = useState("");
  const [openId, setOpenId] = useState("");
  const [discounting, setDiscounting] = useState(false);
  const [percent, setPercent] = useState("");
  const [reason, setReason] = useState("");
  const [approverId, setApproverId] = useState("");
  const [pin, setPin] = useState("");
  const [approvers, setApprovers] = useState<Approver[] | null>(null);
  const [approverFailure, setApproverFailure] = useState("");
  // One key per distinct request (job version + miles source). A retry of the same request
  // reuses it, so the server returns the original invoice instead of issuing another.
  const keys = useRef(new Map<string, string>());

  useEffect(() => {
    let live = true;
    setLoading(true); setLoadFailure("");
    load()
      .then(rows => { if (live) setDocuments(rows); })
      .catch(err => { if (live) { setDocuments([]); setLoadFailure(loadMessage(err)); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [load, attempt]);

  const invoice = documents.find(item => item.document_type === "invoice_issued") ?? null;
  const towing = isTowingService(job.service_type);
  const canRequest = job.status === "completed" && !invoice && !loading && !loadFailure;

  useEffect(() => {
    if (!discounting || approvers || !loadApprovers) return;
    let live = true;
    setApproverFailure("");
    loadApprovers()
      .then(rows => { if (live) setApprovers(rows); })
      .catch(err => {
        if (!live) return;
        setApproverFailure(err instanceof ApiError && err.status === 403
          ? "Your role can't see who approves discounts."
          : "The list of approvers could not be loaded. Close and reopen the discount to try again.");
      });
    return () => { live = false; };
  }, [discounting, approvers, loadApprovers]);

  const discountProblem = !discounting ? ""
    : percentProblem(percent) || (!reason.trim() ? "Enter a reason for the discount."
      : !approverId ? "Choose who approves the discount."
      : !pin ? "The approver enters their PIN." : "");
  const blocked = issuing || (towing && !milesSource) || Boolean(discountProblem);

  const submit = useCallback(async () => {
    if (blocked) return;
    // The PIN never goes into the request id: it is a secret and isn't part of what's billed.
    const terms = discounting ? `${percent.trim()}:${approverId}:${reason.trim()}` : "-";
    const requestId = `${job.id}:${job.version}:${towing ? milesSource : "-"}:${terms}`;
    const key = keys.current.get(requestId) ?? newKey();
    keys.current.set(requestId, key);
    setIssuing(true); setIssueFailure(""); setStale(false); setNotice("");
    try {
      const created = await issue({
        expected_version: job.version,
        idempotency_key: key,
        ...(towing ? { miles_source: milesSource as MilesSource } : {}),
        ...(discounting ? { discount: { percent: percent.trim(), reason: reason.trim(), approval: { approver_user_id: approverId, pin } } } : {})
      });
      keys.current.delete(requestId);
      setNotice(`Invoice issued: ${formatMoney(created.total_minor, created.currency)}.`);
      setAttempt(value => value + 1);
    } catch (err) {
      const message = issueMessage(err, discounting);
      setIssueFailure(message.text); setStale(message.stale);
    } finally {
      // A PIN approves one request; it is never kept for a retry.
      setPin("");
      setIssuing(false);
    }
  }, [approverId, blocked, discounting, issue, job.id, job.version, milesSource, percent, pin, reason, towing]);

  function toggleDiscount(on: boolean) {
    setDiscounting(on);
    if (!on) { setPercent(""); setReason(""); setApproverId(""); setPin(""); setApprovers(null); }
  }

  async function reloadJob() {
    setIssueFailure(""); setStale(false);
    await onJobStale();
    setAttempt(value => value + 1);
  }

  return <div className="workflow-step invoice-panel">
    <h3>Pricing & invoice</h3>
    {printing && branding && <PrintedPricingDocument doc={printing} job={job} branding={branding} customerName={customerName} onClose={() => setPrinting(null)} />}
    {loading ? <p className="muted" role="status">Loading pricing history…</p>
      : loadFailure ? <div><p className="error" role="alert">{loadFailure}</p><button type="button" className="secondary" onClick={() => setAttempt(value => value + 1)}>Try again</button></div>
      : !documents.length ? <p className="muted">No estimates, quotes or invoices for this job yet.</p>
      : <ol className="pricing-history">
        {documents.map(doc => <li key={doc.id} className={`pricing-doc doc-${doc.document_type}`}>
          <button type="button" className="pricing-doc-row" aria-expanded={openId === doc.id} onClick={() => setOpenId(openId === doc.id ? "" : doc.id)}>
            <span className="doc-type">{documentLabel(doc.document_type)}</span>
            <time dateTime={doc.created_at}>{new Date(doc.created_at).toLocaleString()}</time>
            <strong>{formatMoney(doc.total_minor, doc.currency)}</strong>
          </button>
          {openId === doc.id && <ul className="pricing-lines">
            {(doc.payload?.lines ?? []).map((line, index) => <li key={`${line.code}-${index}`}><span>{line.code.replaceAll("_", " ")}</span><span>{formatMoney(line.amount_minor, doc.currency)}</span></li>)}
            {typeof doc.payload?.totals?.adjustments_minor === "number" && doc.payload.totals.adjustments_minor !== 0 && <li><span>Adjustments</span><span>{formatMoney(doc.payload.totals.adjustments_minor, doc.currency)}</span></li>}
            {!doc.payload?.lines?.length && <li className="muted">No line detail in this record.</li>}
            {branding && <li><button type="button" className="secondary" onClick={() => setPrinting(doc)}>Print {documentLabel(doc.document_type).toLowerCase()}</button></li>}
          </ul>}
        </li>)}
      </ol>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {!loading && !loadFailure && (invoice
      ? <p className="fine-print">This job is invoiced. An issued invoice can't be changed or issued twice.</p>
      : job.status !== "completed"
        ? <p className="fine-print">An invoice can be issued once the job is completed (it is {job.status.replaceAll("_", " ")}).</p>
        : null)}
    {canRequest && <div className="invoice-issue">
      {towing && <label>Bill loaded miles from<select value={milesSource} onChange={event => setMilesSource(event.target.value as MilesSource | "")} required>
        <option value="">Select a source</option>
        <option value="odometer">Driver odometer readings</option>
        <option value="routing_estimate">Routing estimate</option>
      </select></label>}
      <p className="fine-print">The invoice is built from the accepted quote and recorded measurements.</p>
      {loadApprovers && <label className="check-row"><input type="checkbox" checked={discounting} onChange={event => toggleDiscount(event.target.checked)} />Give a discount (needs a manager's or owner's PIN)</label>}
      {discounting && <fieldset className="discount-fields">
        <legend>Discount</legend>
        <label>Discount percent<input inputMode="decimal" value={percent} onChange={event => setPercent(event.target.value)} placeholder="10" /></label>
        <label>Reason for the discount<input value={reason} maxLength={500} onChange={event => setReason(event.target.value)} /></label>
        {approverFailure ? <p className="error" role="alert">{approverFailure}</p>
          : approvers === null ? <p className="muted" role="status">Loading approvers…</p>
          : !approvers.length ? <p className="muted">No one in this company can approve discounts yet. An owner can give someone that permission on the Team page.</p>
          : <label>Approved by<select value={approverId} onChange={event => setApproverId(event.target.value)}>
            <option value="">Choose an approver</option>
            {approvers.map(person => <option key={person.user_id} value={person.user_id} disabled={!person.has_pin}>{person.display_name}{person.has_pin ? "" : " (no PIN set)"}</option>)}
          </select></label>}
        <label>Approver's PIN<input type="password" autoComplete="off" inputMode="numeric" value={pin} onChange={event => setPin(event.target.value)} /></label>
        <p className="fine-print">The approver types their own PIN here. It approves this one invoice and isn't saved.</p>
        {discountProblem && <p className="muted">{discountProblem}</p>}
      </fieldset>}
      <button type="button" className="primary" disabled={blocked} onClick={submit}>{issuing ? "Issuing…" : discounting ? "Issue invoice with discount" : "Issue invoice"}</button>
    </div>}
    {issueFailure && <div><p className="error" role="alert">{issueFailure}</p>{stale && <button type="button" className="secondary" onClick={reloadJob}>Reload job</button>}</div>}
  </div>;
}
