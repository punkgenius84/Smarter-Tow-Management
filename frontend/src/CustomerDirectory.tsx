import { FormEvent, useEffect, useState } from "react";
import { ApiError, type Contact, type Customer } from "./api";

const label = (value: string) => value.replaceAll("_", " ");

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
export function CustomerDirectory({ search, contacts }: {
  search: (query: string) => Promise<Customer[]>;
  contacts: (customerId: string) => Promise<Contact[]>;
}) {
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
    </div>}
  </section>;
}
