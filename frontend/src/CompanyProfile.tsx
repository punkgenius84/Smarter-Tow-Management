import { FormEvent, useState } from "react";
import { ApiError, type Company } from "./api";
import { brandParts } from "./brand";

/** The company's name, shown in the top left of every screen. Owners can change it. */
export function CompanyProfile({ company, rename }: { company: Company; rename: (name: string) => Promise<string> }) {
  const [name, setName] = useState(company.name);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const preview = brandParts(name);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(""); setNotice("");
    if (!name.trim()) { setError("Enter the company name."); return; }
    setBusy(true);
    try {
      const saved = await rename(name);
      setName(saved);
      setNotice("Company name saved.");
    } catch (err) {
      setError(err instanceof ApiError && err.status === 403 ? "Only the owner can change the company name." : err instanceof Error ? err.message : "The name could not be saved.");
    } finally { setBusy(false); }
  }

  return <section className="panel">
    <div className="section-title"><div><p className="eyebrow">COMPANY</p><h2>Company name</h2>
      <p className="muted">This is the name shown in the top left of every screen for your company.</p></div></div>
    <form className="form-grid" onSubmit={save} aria-label="Company name">
      <label className="span-two">Company name<input value={name} maxLength={160} onChange={event => setName(event.target.value)} /></label>
      <p className="fine-print span-two">Preview: <span className="brand-mark">{preview.mark}</span> <strong>{preview.lead}</strong>{preview.rest ? ` ${preview.rest}` : ""}</p>
      {error && <p className="error span-two" role="alert">{error}</p>}
      {notice && <p className="success-note span-two" role="status">{notice}</p>}
      <button className="primary" disabled={busy || name.trim() === company.name}>{busy ? "Saving…" : "Save name"}</button>
    </form>
  </section>;
}
