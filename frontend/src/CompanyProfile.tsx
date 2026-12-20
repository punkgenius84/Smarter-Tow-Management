import { FormEvent, useEffect, useState } from "react";
import { ApiError, logoUrl, type Branding, type Company, type StorageRate } from "./api";
import { brandParts } from "./brand";
import { formatMoney } from "./money";
import { displayPhone, DocumentHeader } from "./PrintDocument";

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

export type BrandingApi = {
  update: (changes: Partial<Record<"phone" | "email" | "address" | "website", string | null>>) => Promise<Branding>;
  setLogo: (contentType: string, dataBase64: string) => Promise<Branding>;
  removeLogo: () => Promise<Branding>;
};

const LOGO_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);
const LOGO_MAX_BYTES = 2 * 1024 * 1024;

function readBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(new Error("The file couldn't be read."));
    reader.readAsDataURL(file);
  });
}

const failure = (err: unknown, what: string) =>
  err instanceof ApiError && err.status === 403 ? `Only the owner can change the ${what}.` : err instanceof Error ? err.message : `The ${what} couldn't be saved.`;

/** What prints at the top of the company's estimates, quotes and invoices (issue #69). */
export function BrandingSettings({ branding, api, onChange }: { branding: Branding; api: BrandingApi; onChange: (next: Branding) => void }) {
  const [draft, setDraft] = useState({ phone: displayPhone(branding.phone), email: branding.email ?? "", address: branding.address ?? "", website: branding.website ?? "" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const original = { phone: displayPhone(branding.phone), email: branding.email ?? "", address: branding.address ?? "", website: branding.website ?? "" };
  const changed = (Object.keys(draft) as (keyof typeof draft)[]).filter(field => draft[field].trim() !== original[field].trim());
  const logo = logoUrl(branding);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!changed.length) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await api.update(Object.fromEntries(changed.map(field => [field, draft[field].trim() || null])));
      onChange(next);
      setDraft({ phone: displayPhone(next.phone), email: next.email ?? "", address: next.address ?? "", website: next.website ?? "" });
      setNotice("Saved. New estimates, quotes and invoices print with these details.");
    } catch (err) { setError(failure(err, "printed details")); }
    finally { setBusy(false); }
  }

  async function upload(file: File | undefined) {
    if (!file) return;
    setError(""); setNotice("");
    if (!LOGO_TYPES.has(file.type)) { setError("Pick a PNG, JPEG or WebP image."); return; }
    if (file.size > LOGO_MAX_BYTES) { setError("The logo must be at most 2 MB."); return; }
    setBusy(true);
    try { onChange(await api.setLogo(file.type, await readBase64(file))); setNotice("Logo saved."); }
    catch (err) { setError(failure(err, "logo")); }
    finally { setBusy(false); }
  }

  async function remove() {
    setBusy(true); setError(""); setNotice("");
    try { onChange(await api.removeLogo()); setNotice("Logo removed. Documents print the company name instead."); }
    catch (err) { setError(failure(err, "logo")); }
    finally { setBusy(false); }
  }

  return <section className="panel branding-settings">
    <div className="section-title"><div><p className="eyebrow">COMPANY</p><h2>Printed documents</h2>
      <p className="muted">These print at the top of your estimates, quotes and invoices. Leave a line empty to leave it off.</p></div></div>
    <div className="logo-row">
      {logo ? <img className="logo-preview" src={logo} alt="Current logo" /> : <p className="muted">No logo yet, so documents show the company name.</p>}
      <label className="secondary file-button">{logo ? "Replace logo" : "Upload logo"}<input type="file" accept="image/png,image/jpeg,image/webp" disabled={busy} onChange={event => { void upload(event.target.files?.[0]); event.target.value = ""; }} /></label>
      {logo && <button type="button" className="quiet-button" disabled={busy} onClick={remove}>Remove logo</button>}
    </div>
    <form className="form-grid" onSubmit={save} aria-label="Printed documents">
      <label>Phone<input value={draft.phone} maxLength={40} onChange={event => setDraft({ ...draft, phone: event.target.value })} placeholder="(352) 555-0142" /></label>
      <label>Email<input type="email" value={draft.email} maxLength={254} onChange={event => setDraft({ ...draft, email: event.target.value })} /></label>
      <label className="span-two">Address<textarea rows={2} value={draft.address} maxLength={300} onChange={event => setDraft({ ...draft, address: event.target.value })} /></label>
      <label className="span-two">Website<input value={draft.website} maxLength={200} onChange={event => setDraft({ ...draft, website: event.target.value })} placeholder="example.com" /></label>
      {error && <p className="error span-two" role="alert">{error}</p>}
      {notice && <p className="success-note span-two" role="status">{notice}</p>}
      <button className="primary" disabled={busy || !changed.length}>{busy ? "Saving…" : "Save printed details"}</button>
    </form>
    <div className="branding-preview"><p className="fine-print">Preview</p><DocumentHeader branding={branding} title="Invoice" /></div>
  </section>;
}

export type StorageRateApi = {
  load: () => Promise<StorageRate>;
  save: (dailyRate: string | null) => Promise<StorageRate>;
};

const rateText = (minor: number | null) => (minor === null ? "" : (minor / 100).toFixed(2));

/** The owner's daily impound storage rate. The release screen shows rate × days stored; it's never added to an invoice. */
export function StorageRateSettings({ api }: { api: StorageRateApi }) {
  const [saved, setSaved] = useState<number | null | undefined>(undefined);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [ownerOnly, setOwnerOnly] = useState(false);

  useEffect(() => {
    let live = true;
    api.load().then(rate => { if (live) { setSaved(rate.daily_rate_minor); setDraft(rateText(rate.daily_rate_minor)); } })
      .catch(err => { if (live) { if (err instanceof ApiError && err.status === 403) setOwnerOnly(true); else setError("The storage rate couldn't be loaded."); } });
    return () => { live = false; };
  }, [api]);

  if (ownerOnly) return null;
  const cleaned = draft.trim().replace(/^\$/, "");
  const changed = saved !== undefined && cleaned !== rateText(saved);

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!changed) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const next = await api.save(cleaned || null);
      setSaved(next.daily_rate_minor);
      setDraft(rateText(next.daily_rate_minor));
      setNotice(next.daily_rate_minor === null ? "Storage rate cleared. The release screen won't show a storage total." : `Saved: ${formatMoney(next.daily_rate_minor, "USD")} a day.`);
    } catch (err) { setError(failure(err, "storage rate")); }
    finally { setBusy(false); }
  }

  return <section className="panel storage-rate-settings">
    <div className="section-title"><div><p className="eyebrow">IMPOUND</p><h2>Daily storage rate</h2>
      <p className="muted">The impound release screen shows this rate times the days stored, so the yard can tell the customer the storage total. It isn't added to the invoice.</p></div></div>
    <form className="form-grid" onSubmit={save} aria-label="Daily storage rate">
      <label>Rate per day ($)<input inputMode="decimal" value={draft} maxLength={12} disabled={saved === undefined} onChange={event => setDraft(event.target.value)} placeholder="35.00" /></label>
      <p className="fine-print span-two">You set this number. The app doesn't check it against county or state limits, so make sure it follows the rules where you operate. Leave it empty to turn the storage total off.</p>
      {error && <p className="error span-two" role="alert">{error}</p>}
      {notice && <p className="success-note span-two" role="status">{notice}</p>}
      <button className="primary" disabled={busy || !changed}>{busy ? "Saving…" : "Save storage rate"}</button>
    </form>
  </section>;
}
