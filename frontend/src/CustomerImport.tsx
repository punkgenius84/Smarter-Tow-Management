import { useEffect, useMemo, useState, type ReactNode } from "react";
import { ApiError, type CallImportPreview, type CallImportResult, type CallPlanRow, type ImportFile, type ImportMapping, type ImportPlanRow, type ImportPreview, type ImportRead, type ImportResult } from "./api";
import { formatMoney } from "./money";

/** One import kind's three server steps, already bound to the active company. */
export type ImportSteps<P, R> = {
  read: (file: ImportFile) => Promise<ImportRead>;
  preview: (file: ImportFile, mapping: ImportMapping) => Promise<P>;
  run: (file: ImportFile, mapping: ImportMapping, fileSha256: string, planSha256: string) => Promise<R>;
};
export type ImportApi = ImportSteps<ImportPreview, ImportResult>;
/** Past calls also name the system the file came from, so call numbers from two systems never collide. */
export type CallImportApi = {
  read: (file: ImportFile) => Promise<ImportRead>;
  preview: (file: ImportFile, mapping: ImportMapping, source: string) => Promise<CallImportPreview>;
  run: (file: ImportFile, mapping: ImportMapping, fileSha256: string, planSha256: string, source: string) => Promise<CallImportResult>;
};

const MAX_BYTES = 3 * 1024 * 1024;
const ACTION_LABEL = { create: "New", exists: "Already here", repeat: "Repeat in file", skip: "Skipped" } as const;
type Action = keyof typeof ACTION_LABEL;
const ACTIONS = Object.keys(ACTION_LABEL) as Action[];
const PAGE_SIZE = 200;

function readBase64(file: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).replace(/^data:[^,]*,/, ""));
    reader.onerror = () => reject(new Error("The file couldn't be read."));
    reader.readAsDataURL(file);
  });
}

function problem(err: unknown, what: string): string {
  if (err instanceof ApiError && err.status === 403) return `Your role can't import ${what} in this company.`;
  if (err instanceof ApiError && err.status === 429) return "Too many imports this hour. Wait a while and try again.";
  return err instanceof Error ? err.message : "Something went wrong. Try again.";
}

type PreviewBase<Row> = { file_sha256: string; plan_sha256: string; counts: { create: number; exists: number; repeat: number; skip: number }; rows: Row[]; shown: number; total: number };
type ResultBase = { created: number; counts: { exists: number; skip: number } };

type Kind<Row extends { action: Action }, P extends PreviewBase<Row>, R extends ResultBase> = {
  eyebrow: string;
  title: string;
  fileLabel: string;
  intro: ReactNode;
  mappingHint: string;
  /** The field that must have a column before previewing. */
  ready: (mapping: ImportMapping) => boolean;
  notReady: string;
  noun: [string, string];
  headers: string[];
  cells: (row: Row) => ReactNode[];
  rowKey: (row: Row) => number;
  summary?: (preview: P) => string;
  done?: (result: R) => string;
};

function plural(count: number, [one, many]: [string, string]) { return `${count} ${count === 1 ? one : many}`; }

function DataImport<Row extends { action: Action }, P extends PreviewBase<Row>, R extends ResultBase>({ api, kind, onImported, options, optionsKey = "" }: {
  api: ImportSteps<P, R>; kind: Kind<Row, P, R>; onImported?: (result: R) => void;
  /** Extra choices shown with the column mapping. A change to optionsKey drops the preview. */
  options?: ReactNode; optionsKey?: string;
}) {
  const [file, setFile] = useState<ImportFile | null>(null);
  const [info, setInfo] = useState<ImportRead | null>(null);
  const [mapping, setMapping] = useState<ImportMapping>({});
  const [preview, setPreview] = useState<P | null>(null);
  const [result, setResult] = useState<R | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [show, setShow] = useState<"all" | Action>("all");
  const [page, setPage] = useState(0);

  useEffect(() => { setPreview(null); }, [optionsKey]);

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
    } catch (err) { setError(problem(err, kind.noun[1])); }
    finally { setBusy(false); }
  }

  function choose(field: string, value: string) {
    setPreview(null);
    setMapping(current => ({ ...current, [field]: value === "" ? null : Number(value) }));
  }

  async function check() {
    if (!file) return;
    setBusy(true); setError("");
    try { setPreview(await api.preview(file, mapping)); setShow("all"); setPage(0); }
    catch (err) { setError(problem(err, kind.noun[1])); }
    finally { setBusy(false); }
  }

  async function importNow() {
    if (!file || !preview) return;
    setBusy(true); setError("");
    try {
      const done = await api.run(file, mapping, preview.file_sha256, preview.plan_sha256);
      setResult(done); setPreview(null); onImported?.(done);
    } catch (err) { setError(problem(err, kind.noun[1])); }
    finally { setBusy(false); }
  }

  const ready = kind.ready(mapping);
  // The preview holds every row; the screen pages through them so all can be checked.
  const listed = preview ? (show === "all" ? preview.rows : preview.rows.filter(row => row.action === show)) : [];
  const pages = Math.max(1, Math.ceil(listed.length / PAGE_SIZE));
  const current = Math.min(page, pages - 1);
  const pageRows = listed.slice(current * PAGE_SIZE, (current + 1) * PAGE_SIZE);

  return <section className="panel customer-import">
    <div className="section-title"><div><p className="eyebrow">{kind.eyebrow}</p><h2>{kind.title}</h2></div></div>
    <p className="muted">{kind.intro}</p>
    <label>{kind.fileLabel}<input type="file" accept=".csv,.txt,.xlsx" disabled={busy} onChange={event => { void pick(event.target.files?.[0]); event.target.value = ""; }} /></label>
    {busy && <p className="muted" role="status">Working…</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {result && <p className="success-note" role="status">
      Imported {plural(result.created, ["new " + kind.noun[0], "new " + kind.noun[1]])}.
      {kind.done ? kind.done(result) : ""}
      {result.counts.exists ? ` ${result.counts.exists} were already here.` : ""}
      {result.counts.skip ? ` ${result.counts.skip} rows were skipped.` : ""}
      {" "}<button type="button" className="link-button" onClick={reset}>Import another file</button>
    </p>}
    {info && !result && <>
      <p className="muted">{file?.filename}: {plural(info.row_count, ["row", "rows"])}. Match each field to a column in your file. {kind.mappingHint}</p>
      <div className="import-mapping">
        {info.fields.map(({ field, label: fieldLabel }) => <label key={field}>{fieldLabel}
          <select value={mapping[field] ?? ""} onChange={event => choose(field, event.target.value)} disabled={busy}>
            <option value="">Not in this file</option>
            {info.headers.map((header, index) => <option key={index} value={index}>{header || `Column ${index + 1}`}</option>)}
          </select>
        </label>)}
      </div>
      {options}
      {!ready && <p className="muted">{kind.notReady}</p>}
      <button type="button" className="secondary" disabled={busy || !ready} onClick={() => void check()}>Preview import</button>
    </>}
    {preview && !result && <div className="import-preview">
      <p role="status"><strong>{preview.counts.create} new</strong>, {preview.counts.exists} already here, {preview.counts.repeat} repeated in the file, {preview.counts.skip} skipped.{kind.summary ? ` ${kind.summary(preview)}` : ""}</p>
      <div className="import-paging">
        <label>Show
          <select value={show} onChange={event => { setShow(event.target.value as "all" | Action); setPage(0); }} disabled={busy}>
            <option value="all">All rows ({preview.total})</option>
            {ACTIONS.map(action => <option key={action} value={action}>{ACTION_LABEL[action]} ({preview.counts[action]})</option>)}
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
        <thead><tr>{kind.headers.map(h => <th key={h}>{h}</th>)}</tr></thead>
        <tbody>{pageRows.map(row => <tr key={kind.rowKey(row)}>{kind.cells(row).map((cell, i) => <td key={i}>{cell}</td>)}</tr>)}</tbody>
      </table></div>
      <button type="button" disabled={busy || !preview.counts.create} onClick={() => void importNow()}>
        {preview.counts.create ? `Import ${plural(preview.counts.create, ["new " + kind.noun[0], "new " + kind.noun[1]])}` : "Nothing new to import"}
      </button>
    </div>}
  </section>;
}

/**
 * Bring customers over from another system's export (TowBook or any CSV or Excel sheet).
 * The person picks which column holds what, sees every row's outcome, and only then imports.
 * The server re-reads the same file on each step and refuses a file that changed after the preview.
 */
export function CustomerImport({ api, onImported }: { api: ImportApi; onImported?: (result: ImportResult) => void }) {
  return <DataImport<ImportPlanRow, ImportPreview, ImportResult> api={api} onImported={onImported} kind={{
    eyebrow: "IMPORT", title: "Import customers", fileLabel: "Customer file",
    intro: "Bring customers over from TowBook or another system. Export a customer list as CSV or Excel (.xlsx), then pick it here. Nothing is saved until you press Import.",
    mappingHint: "Texting permission is never imported; ask customers again.",
    ready: m => m.name != null || m.company != null,
    notReady: "Pick the column for the customer's name or company.",
    noun: ["customer", "customers"],
    headers: ["Row", "Customer", "Type", "Phone", "Email", "Result"],
    rowKey: row => row.row,
    cells: row => [row.row, row.name, row.customer_type?.replaceAll("_", " ") ?? "", row.phones.join(", "), row.email ?? "",
      `${ACTION_LABEL[row.action]}${row.problems.length ? `: ${row.problems.join(" ")}` : ""}`]
  }} />;
}

const usd = (minor: number | null) => minor === null ? "" : formatMoney(minor, "USD");
const CUSTOMER_LINK = { matched: "on file", new: "new customer", none: "no customer" } as const;

/**
 * Bring past calls over from another system's export, each tied to a customer (one on file,
 * matched by phone or exact name, or a new one from the row). They're kept as history: they
 * show on the customer's page and never on the dispatch board or in this company's invoices.
 */
export function CallImport({ api, onImported }: { api: CallImportApi; onImported?: (result: CallImportResult) => void }) {
  const [source, setSource] = useState("TowBook");
  const system = source.trim();
  const steps = useMemo<ImportSteps<CallImportPreview, CallImportResult>>(() => ({
    read: api.read,
    preview: (file, mapping) => api.preview(file, mapping, system),
    run: (file, mapping, sha, plan) => api.run(file, mapping, sha, plan, system)
  }), [api, system]);
  const options = <label>Which system is this file from?
    <input value={source} maxLength={40} onChange={event => setSource(event.target.value)} />
  </label>;
  return <DataImport<CallPlanRow, CallImportPreview, CallImportResult> api={steps} onImported={onImported} options={options} optionsKey={system} kind={{
    eyebrow: "IMPORT", title: "Import past calls", fileLabel: "Past calls file",
    intro: "Bring past calls over from TowBook or another system. Call numbers are matched within the system you name, so two systems can both have a call 1001. Export your calls or invoices as CSV or Excel (.xlsx), then pick it here. Each call is tied to a customer: one already on file, or a new one from the row. Past calls show on the customer's history and never on the dispatch board, and their amounts stay apart from your invoices here. Nothing is saved until you press Import.",
    mappingHint: "Truck and driver are kept as written in the file.",
    ready: m => m.call_date != null && system !== "",
    notReady: system ? "Pick the column for the call date." : "Name the system this file came from, like TowBook.",
    noun: ["call", "calls"],
    headers: ["Row", "Date", "Call", "Customer", "Service", "Vehicle", "Total", "Result"],
    rowKey: row => row.row,
    summary: preview => preview.counts.new_customers ? `${plural(preview.counts.new_customers, ["new customer", "new customers"])} will be added.` : "",
    done: result => result.customers_created ? ` Added ${plural(result.customers_created, ["new customer", "new customers"])}.` : "",
    cells: row => [row.row, row.call_date ? new Date(`${row.call_date}T12:00:00`).toLocaleDateString() : "", row.call_ref ?? "",
      row.customer ? `${row.customer} (${CUSTOMER_LINK[row.customer_action]})` : CUSTOMER_LINK.none,
      row.service ?? "", row.vehicle ?? "", usd(row.total_minor),
      `${ACTION_LABEL[row.action]}${row.problems.length || row.notes.length ? `: ${[...row.problems, ...row.notes].join(" ")}` : ""}`]
  }} />;
}
