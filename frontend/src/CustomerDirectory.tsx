import { FormEvent, useEffect, useState } from "react";
import { ApiError, type Branding, type Contact, type Customer, type CustomerHistory, type CustomerStatement } from "./api";
import { StatementSheet } from "./Statements";
import { formatMoney } from "./money";
import { TOW_AUTHORITIES } from "./towAuthority";

const label = (value: string) => value.replaceAll("_", " ");
const usd = (minor: number | null) => minor === null ? "" : formatMoney(minor, "USD");
const authorityLabel = (value: string | null) => {
  if (!value) return "";
  if (value === "law_enforcement") return "Law enforcement";
  if (value === "rotation") return "Police rotation";
  if (value === "private_property_nonconsent") return "Private property";
  return TOW_AUTHORITIES.find(([key]) => key === value) ? "Owner asked" : label(value);
};
const paymentLabel: Record<string, string> = { paid: "Paid", partial: "Part paid", unpaid: "Unpaid", not_invoiced: "Not invoiced" };

function loadError(err: unknown, what: string): string {
  if (err instanceof ApiError && err.status === 403) return `Your role can't view ${what} in this company.`;
  if (err instanceof ApiError && err.status === 429) return "Too many requests. Wait a moment and search again.";
  return `${what[0].toUpperCase()}${what.slice(1)} could not be loaded. Try again.`;
}

/**
 * Browse and search the active company's customers. Both loaders must already be bound to
 * the company (the caller passes `companyId` through the company-scoped API), and the caller
 * remounts this component with `key={companyId}` so nothing carries over between companies.
 */
export function CustomerDirectory({ search, contacts, history, openJob, statements }: {
  search: (query: string) => Promise<Customer[]>;
  contacts: (customerId: string) => Promise<Contact[]>;
  /** The customer's calls and invoices, newest first. */
  history?: (customerId: string) => Promise<CustomerHistory>;
  openJob?: (jobId: string) => void;
  /** Printable account statements (owner and billing); left out when not offered. */
  statements?: { branding: Branding; load: (customerId: string) => Promise<CustomerStatement> };
}) {
  const [statementOpen, setStatementOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [submitted, setSubmitted] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [rows, setRows] = useState<Customer[]>([]);
  const [loading, setLoading] = useState(true);
  const [failure, setFailure] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [detail, setDetail] = useState<Contact[]>([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailFailure, setDetailFailure] = useState("");
  const [calls, setCalls] = useState<CustomerHistory | null>(null);
  const [callsFailure, setCallsFailure] = useState("");

  useEffect(() => {
    let live = true;
    setLoading(true); setFailure("");
    search(submitted)
      .then(result => { if (live) setRows(result); })
      .catch(err => { if (live) { setRows([]); setFailure(loadError(err, "customers")); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [search, submitted, attempt]);

  useEffect(() => {
    if (!selectedId) { setDetail([]); setDetailFailure(""); return; }
    let live = true;
    setDetail([]); setDetailLoading(true); setDetailFailure("");
    contacts(selectedId)
      .then(result => { if (live) setDetail(result); })
      .catch(err => { if (live) setDetailFailure(loadError(err, "contacts")); })
      .finally(() => { if (live) setDetailLoading(false); });
    return () => { live = false; };
  }, [contacts, selectedId]);

  useEffect(() => {
    setCalls(null); setCallsFailure("");
    if (!selectedId || !history) return;
    let live = true;
    history(selectedId)
      .then(result => { if (live) setCalls(result); })
      .catch(err => { if (live) setCallsFailure(loadError(err, "past calls")); });
    return () => { live = false; };
  }, [history, selectedId]);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setSelectedId("");
    setSubmitted(query.trim());
    setAttempt(value => value + 1);
  }

  const selected = rows.find(item => item.id === selectedId) ?? null;

  return <section className="panel customer-directory">
    <div className="section-title"><div><p className="eyebrow">CUSTOMERS</p><h2>Customer directory</h2></div>{!loading && !failure && <span className="count-pill">{rows.length} shown</span>}</div>
    <form className="customer-search" onSubmit={submit} role="search">
      <label>Search by name<input value={query} onChange={event => setQuery(event.target.value)} placeholder="Customer name" maxLength={200} /></label>
      <button className="secondary" disabled={loading}>Search</button>
    </form>
    {loading ? <p className="muted" role="status">Loading customers…</p>
      : failure ? <p className="error" role="alert">{failure}</p>
      : !rows.length ? <p className="muted">{submitted ? `No customers match "${submitted}".` : "No customers yet. Customers added on a tow call appear here."}</p>
      : <ul className="customer-list">
        {rows.map(item => <li key={item.id}>
          <button type="button" className={item.id === selectedId ? "customer-row active" : "customer-row"} aria-pressed={item.id === selectedId} onClick={() => setSelectedId(item.id === selectedId ? "" : item.id)}>
            <strong>{item.display_name}</strong><span className="muted">{label(item.customer_type)}</span>
          </button>
        </li>)}
      </ul>}
    {selected && <div className="customer-detail" aria-label={`${selected.display_name} details`}>
      <h3>{selected.display_name}</h3>
      <p className="muted">{label(selected.customer_type)} · added {new Date(selected.created_at).toLocaleDateString()}</p>
      {detailLoading ? <p className="muted" role="status">Loading contacts…</p>
        : detailFailure ? <p className="error" role="alert">{detailFailure}</p>
        : !detail.length ? <p className="muted">No contact details on file.</p>
        : <ul>{detail.map(item => <li key={item.id}>{item.kind === "phone" ? "Phone" : "Email"}: {item.value}{item.label ? ` (${item.label})` : ""}{item.kind === "phone" && item.sms_consent ? " · texts OK" : ""}</li>)}</ul>}
      {history && <div className="customer-history">
        <h4>Calls and invoices</h4>
        {callsFailure ? <p className="error" role="alert">{callsFailure}</p>
          : !calls ? <p className="muted" role="status">Loading past calls…</p>
          : !calls.jobs.length && !calls.imported_calls?.length ? <p className="muted">No calls for this customer yet.</p>
          : <>
            {calls.shows_money && <p className="muted">{calls.owed_minor ? `Owes ${usd(calls.owed_minor)} in total.` : "Nothing owed."}{statements && calls.can_print_statement && <> <button type="button" className="link-button" onClick={() => setStatementOpen(true)}>Print statement</button></>}</p>}
            {calls.jobs.length > 0 && <div className="table-wrap"><table>
              <thead><tr><th>Date</th><th>Call</th><th>Service</th><th>Status</th><th>Authorized by</th>{calls.shows_money && <><th>Invoice</th><th>Paid</th><th>Owed</th></>}</tr></thead>
              <tbody>{calls.jobs.map(row => <tr key={row.job_id}>
                <td>{new Date(row.received_at).toLocaleDateString()}</td>
                <td>{openJob ? <button type="button" className="link-button" onClick={() => openJob(row.job_id)}>#{row.job_number}</button> : `#${row.job_number}`}{row.roles.length === 1 && row.roles[0] === "billing" ? <span className="muted"> (billed)</span> : null}</td>
                <td>{label(row.service_type)}</td>
                <td>{label(row.status)}</td>
                <td>{authorityLabel(row.tow_authority)}</td>
                {calls.shows_money && <>
                  <td>{row.total_minor === null ? paymentLabel[row.payment_status ?? ""] ?? "" : usd(row.total_minor)}</td>
                  <td>{usd(row.paid_minor)}</td>
                  <td>{row.balance_minor ? <strong>{usd(row.balance_minor)}</strong> : row.total_minor === null ? "" : paymentLabel.paid}</td>
                </>}
              </tr>)}</tbody>
            </table></div>}
            {!!calls.imported_calls?.length && <div className="imported-calls">
              <h4>From your old system</h4>
              <p className="muted">Imported history. Amounts are what the old system showed and aren't counted in what's owed here.</p>
              <div className="table-wrap"><table>
                <thead><tr><th>Date</th><th>Call</th><th>Service</th><th>Vehicle</th><th>Pickup</th><th>Truck</th><th>Driver</th><th>Status</th>{calls.shows_money && <><th>Total</th><th>Paid</th></>}</tr></thead>
                <tbody>{calls.imported_calls.map(row => <tr key={row.id}>
                  <td>{new Date(`${row.call_date}T12:00:00`).toLocaleDateString()}</td>
                  <td>{[row.source_system, row.call_ref].filter(Boolean).join(" ")}</td>
                  <td>{row.service ?? ""}</td>
                  <td>{[row.vehicle, row.plate].filter(Boolean).join(" · ")}</td>
                  <td>{row.pickup ?? ""}</td>
                  <td>{row.truck ?? ""}</td>
                  <td>{row.driver ?? ""}</td>
                  <td>{row.status ?? ""}</td>
                  {calls.shows_money && <><td>{usd(row.total_minor)}</td><td>{usd(row.paid_minor)}</td></>}
                </tr>)}</tbody>
              </table></div>
            </div>}
          </>}
      </div>}
    </div>}
    {statements && statementOpen && selected && <StatementSheet customerId={selected.id} branding={statements.branding} load={statements.load} onClose={() => setStatementOpen(false)} />}
  </section>;
}
