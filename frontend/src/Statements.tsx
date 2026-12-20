import { useEffect, useState } from "react";
import { ApiError, type Branding, type CustomerStatement } from "./api";
import { formatMoney } from "./money";
import { displayPhone, PrintSheet } from "./PrintDocument";

const usd = (minor: number) => formatMoney(minor, "USD");
const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString();
const BUCKETS: [string, string][] = [["0_30", "Current (0–30 days)"], ["31_60", "31–60 days"], ["61_90", "61–90 days"], ["over_90", "Over 90 days"]];

/**
 * A printable statement of what one account owes: every open invoice billed to it, oldest
 * first, with aging. Printed or saved as a PDF from the browser; nothing is emailed.
 */
export function StatementSheet({ customerId, branding, load, onClose }: {
  customerId: string;
  branding: Branding;
  load: (customerId: string) => Promise<CustomerStatement>;
  onClose: () => void;
}) {
  const [data, setData] = useState<CustomerStatement | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    load(customerId).then(result => { if (live) setData(result); })
      .catch(err => { if (live) setError(err instanceof ApiError && err.status === 403 ? "Statements show money, so they're for the owner and billing roles." : err instanceof ApiError ? err.message : "The statement could not be loaded."); });
    return () => { live = false; };
  }, [customerId, load]);

  if (error) return <div className="print-backdrop" role="dialog" aria-modal="true" aria-label="Statement">
    <div className="print-toolbar"><p className="error" role="alert">{error}</p><button type="button" className="quiet-button" onClick={onClose}>Close</button></div>
  </div>;
  if (!data) return <div className="print-backdrop" role="dialog" aria-modal="true" aria-label="Statement">
    <div className="print-toolbar"><p className="muted" role="status">Loading the statement…</p><button type="button" className="quiet-button" onClick={onClose}>Close</button></div>
  </div>;

  const contacts = data.contacts.map(item => item.kind === "phone" ? displayPhone(item.value) : item.value);
  return <PrintSheet branding={branding} title="Statement" onClose={onClose}>
    <dl className="print-facts">
      <div><dt>Bill to</dt><dd>{data.display_name}{contacts.length > 0 && <><br />{contacts.join(" · ")}</>}</dd></div>
      <div><dt>Statement date</dt><dd>{day(data.as_of)}</dd></div>
      <div><dt>Open invoices</dt><dd>{data.rows.length}</dd></div>
      <div><dt>Total due</dt><dd><strong>{usd(data.total_due_minor)}</strong></dd></div>
    </dl>
    {data.rows.length === 0 ? <p className="print-note">Nothing is owed on this account. Thank you.</p> : <>
      <table className="print-lines statement-lines">
        <thead><tr><th scope="col">Invoice date</th><th scope="col">Call</th><th scope="col">Vehicle</th><th scope="col">Invoice</th><th scope="col">Paid</th><th scope="col">Balance</th></tr></thead>
        <tbody>{data.rows.map(row => <tr key={row.invoice_id}>
          <td>{day(row.issued_on)}</td><td>#{row.job_number}</td><td>{row.vehicle ?? ""}</td>
          <td>{usd(row.total_minor)}</td><td>{usd(row.paid_minor)}</td><td>{usd(row.balance_minor)}</td>
        </tr>)}</tbody>
        <tfoot><tr><th scope="row" colSpan={5}>Total due</th><td><strong>{usd(data.total_due_minor)}</strong></td></tr></tfoot>
      </table>
      <dl className="print-facts statement-aging">
        {BUCKETS.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{usd(data.bucket_totals_minor[key] ?? 0)}</dd></div>)}
      </dl>
      <p className="print-note">Please include the call numbers with your payment.</p>
    </>}
  </PrintSheet>;
}
