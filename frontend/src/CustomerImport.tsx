import { useState } from "react";
import { ApiError, type ImportField, type ImportFile, type ImportMapping, type ImportPreview, type ImportRead, type ImportResult } from "./api";

export type ImportApi = {
  read: (file: ImportFile) => Promise<ImportRead>;
  preview: (file: ImportFile, mapping: ImportMapping) => Promise<ImportPreview>;
  run: (file: ImportFile, mapping: ImportMapping, fileSha256: string, planSha256: string) => Promise<ImportResult>;
};

const MAX_BYTES = 3 * 1024 * 1024;
const ACTION_LABEL = { create: "New", exists: "Already here", repeat: "Repeat in file", skip: "Skipped" } as const;
const PAGE_SIZE = 200;
type Show = "all" | keyof typeof ACTION_LABEL;

function readBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(new Error("The file couldn't be read."));
    reader.readAsDataURL(file);
  });
}

function problem(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return "Your role can't import customers in this company.";
  if (err instanceof ApiError && err.status === 429) return "Too many imports this hour. Wait a while and try again.";
  return err instanceof Error ? err.message : "Something went wrong. Try again.";
}

/**
 * Bring customers over from another system's export (TowBook or any CSV or Excel sheet).
 * The person picks which column holds what, sees every row's outcome, and only then imports.
 * The server re-reads the same file on each step and refuses a file that changed after the preview.
 */
export function CustomerImport({ api, onImported }: { api: ImportApi; onImported?: (result: ImportResult) => void }) {
  const [file, setFile] = useState<ImportFile | null>(null);
  const [info, setInfo] = useState<ImportRead | null>(null);
  const [mapping, setMapping] = useState<ImportMapping>({});
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [result, setResult] = useState<ImportResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [show, setShow] = useState<Show>("all");
  const [page, setPage] = useState(0);

  function reset() {
    setFile(null); setInfo(null); setMapping({}); setPreview(null); setResult(null); setError("");
    setShow("all"); setPage(0);
  }

  async function pick(picked: File | undefined) {
    reset();
    if (!picked) return;
    if (picked.size > MAX_BYTES) { setError("That file is over 3 MB. Split it into smaller files."); return; }
    setBusy(true);
    try {
      const next = { filename: picked.name, content_base64: await readBase64(picked) };
      const read = await api.read(next);
      setFile(next); setInfo(read); setMapping(read.suggested);
    } catch (err) { setError(problem(err)); }
    finally { setBusy(false); }
  }

  function choose(field: ImportField, value: string) {
    setPreview(null);
    setMapping(current => ({ ...current, [field]: value === "" ? null : Number(value) }));
  }

  async function check() {
    if (!file) return;
    setBusy(true); setError("");
    try { setPreview(await api.preview(file, mapping)); setShow("all"); setPage(0); }
    catch (err) { setError(problem(err)); }
    finally { setBusy(false); }
  }

  async function importNow() {
    if (!file || !preview) return;
    setBusy(true); setError("");
    try {
      const done = await api.run(file, mapping, preview.file_sha256, preview.plan_sha256);
      setResult(done); setPreview(null); onImported?.(done);
    } catch (err) { setError(problem(err)); }
    finally { setBusy(false); }
  }

  const ready = mapping.name != null || mapping.company != null;
  const listed = preview ? (show === "all" ? preview.rows : preview.rows.filter(row => row.action === show)) : [];
  const pages = Math.max(1, Math.ceil(listed.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const pageRows = listed.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);

  return <section className="panel customer-import">
    <div className="section-title"><div><p className="eyebrow">IMPORT</p><h2>Import customers</h2></div></div>
    <p className="muted">Bring customers over from TowBook or another system. Export a customer list as CSV or Excel (.xlsx), then pick it here. Nothing is saved until you press Import.</p>
    <label>Customer file<input type="file" accept=".csv,.txt,.xlsx" disabled={busy} onChange={event => { void pick(event.target.files?.[0]); event.target.value = ""; }} /></label>
    {busy && <p className="muted" role="status">Working…</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {result && <p className="success-note" role="status">
      Imported {result.created} new {result.created === 1 ? "customer" : "customers"}.
      {result.counts.exists ? ` ${result.counts.exists} were already here.` : ""}
      {result.counts.skip ? ` ${result.counts.skip} rows were skipped.` : ""}
      {" "}<button type="button" className="link-button" onClick={reset}>Import another file</button>
    </p>}
    {info && !result && <>
      <p className="muted">{file?.filename}: {info.row_count} {info.row_count === 1 ? "row" : "rows"}. Match each field to a column in your file. Texting permission is never imported; ask customers again.</p>
      <div className="import-mapping">
        {info.fields.map(({ field, label }) => <label key={field}>{label}
          <select value={mapping[field] ?? ""} onChange={event => choose(field, event.target.value)} disabled={busy}>
            <option value="">Not in this file</option>
            {info.headers.map((header, index) => <option key={index} value={index}>{header || `Column ${index + 1}`}</option>)}
          </select>
        </label>)}
      </div>
      {!ready && <p className="muted">Pick the column for the customer's name or company.</p>}
      <button type="button" className="secondary" disabled={busy || !ready} onClick={() => void check()}>Preview import</button>
    </>}
    {preview && !result && <div className="import-preview">
      <p role="status"><strong>{preview.counts.create} new</strong>, {preview.counts.exists} already here, {preview.counts.repeat} repeated in the file, {preview.counts.skip} skipped.</p>
      <div className="import-paging">
        <label>Show
          <select value={show} onChange={event => { setShow(event.target.value as Show); setPage(0); }} disabled={busy}>
            <option value="all">All rows ({preview.total})</option>
            {(Object.keys(ACTION_LABEL) as (keyof typeof ACTION_LABEL)[]).map(action =>
              <option key={action} value={action}>{ACTION_LABEL[action]} ({preview.counts[action]})</option>)}
          </select>
        </label>
        {listed.length > 0 && <span className="muted" role="status">
          Rows {current * PAGE_SIZE + 1} to {current * PAGE_SIZE + pageRows.length} of {listed.length}
        </span>}
        {pages > 1 && <>
          <button type="button" className="secondary" disabled={current === 0} onClick={() => setPage(current - 1)}>Previous rows</button>
          <button type="button" className="secondary" disabled={current >= pages - 1} onClick={() => setPage(current + 1)}>Next rows</button>
        </>}
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Row</th><th>Customer</th><th>Type</th><th>Phone</th><th>Email</th><th>Result</th></tr></thead>
        <tbody>{pageRows.map(row => <tr key={row.row}>
          <td>{row.row}</td><td>{row.name}</td><td>{row.customer_type?.replaceAll("_", " ") ?? ""}</td>
          <td>{row.phones.join(", ")}</td><td>{row.email ?? ""}</td>
          <td>{ACTION_LABEL[row.action]}{row.problems.length ? `: ${row.problems.join(" ")}` : ""}</td>
        </tr>)}</tbody>
      </table></div>
      <button type="button" disabled={busy || !preview.counts.create} onClick={() => void importNow()}>
        {preview.counts.create ? `Import ${preview.counts.create} new ${preview.counts.create === 1 ? "customer" : "customers"}` : "Nothing new to import"}
      </button>
    </div>}
  </section>;
}
