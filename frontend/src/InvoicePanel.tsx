import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError, isTowingService, type InvoiceRequest, type Job, type PricingDocument } from "./api";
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

function issueMessage(err: unknown): { text: string; stale: boolean } {
  if (err instanceof ApiError) {
    if (err.status === 403) return { text: "Your role can't issue invoices. Ask a manager or billing user.", stale: false };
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
export function InvoicePanel({ job, load, issue, onJobStale }: {
  job: Job;
  load: () => Promise<PricingDocument[]>;
  issue: (body: InvoiceRequest) => Promise<PricingDocument>;
  onJobStale: () => Promise<void> | void;
}) {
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

  const submit = useCallback(async () => {
    if (issuing || (towing && !milesSource)) return;
    const requestId = `${job.id}:${job.version}:${towing ? milesSource : "-"}`;
    const key = keys.current.get(requestId) ?? newKey();
    keys.current.set(requestId, key);
    setIssuing(true); setIssueFailure(""); setStale(false); setNotice("");
    try {
      const created = await issue({
        expected_version: job.version,
        idempotency_key: key,
        ...(towing ? { miles_source: milesSource as MilesSource } : {})
      });
      keys.current.delete(requestId);
      setNotice(`Invoice issued: ${formatMoney(created.total_minor, created.currency)}.`);
      setAttempt(value => value + 1);
    } catch (err) {
      const message = issueMessage(err);
      setIssueFailure(message.text); setStale(message.stale);
    } finally {
      setIssuing(false);
    }
  }, [issue, issuing, job.id, job.version, milesSource, towing]);

  async function reloadJob() {
    setIssueFailure(""); setStale(false);
    await onJobStale();
    setAttempt(value => value + 1);
  }

  return <div className="workflow-step invoice-panel">
    <h3>Pricing & invoice</h3>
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
      <p className="fine-print">The invoice is built from the accepted quote and recorded measurements. Discounts aren't available here yet; they need manager or owner PIN approval.</p>
      <button type="button" className="primary" disabled={issuing || (towing && !milesSource)} onClick={submit}>{issuing ? "Issuing…" : "Issue invoice"}</button>
    </div>}
    {issueFailure && <div><p className="error" role="alert">{issueFailure}</p>{stale && <button type="button" className="secondary" onClick={reloadJob}>Reload job</button>}</div>}
  </div>;
}
