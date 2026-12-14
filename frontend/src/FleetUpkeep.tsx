import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, type FleetReminder, type MaintenanceInput, type TruckDocumentInput, type TruckUpkeep } from "./api";
import { formatMoney } from "./money";
import { parseOdometer } from "./TruckInspection";

export type UpkeepApi = {
  reminders: (withinDays: number) => Promise<FleetReminder[]>;
  load: (truckId: string) => Promise<TruckUpkeep>;
  resolveDefect: (defectId: string, note: string) => Promise<unknown>;
  recordMaintenance: (truckId: string, body: MaintenanceInput) => Promise<unknown>;
  recordDocument: (truckId: string, body: TruckDocumentInput) => Promise<unknown>;
};

const REMINDER_LABELS: Record<string, string> = {
  insurance: "Insurance", registration: "Registration", document: "Document", maintenance: "Service",
  driver_license: "Driver license", defect: "Unsafe truck"
};
const DOC_LABELS: Record<string, string> = { insurance: "Insurance", registration: "Registration", other: "Other" };

function writeMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't make this change. Ask an owner or fleet manager.";
    if (err.status === 422 || err.status === 404 || err.status === 429) return err.message;
  }
  return fallback;
}

/** Dollars and cents typed by a person, as whole cents. Blank means not recorded. */
export function parseCost(value: string): { value: number | null; error: string } {
  const text = value.trim().replace(/^\$/, "").replaceAll(",", "");
  if (!text) return { value: null, error: "" };
  if (!/^\d{1,7}(\.\d{1,2})?$/.test(text)) return { value: null, error: "Enter the cost in dollars, like 89.99." };
  const [whole, cents = ""] = text.split(".");
  return { value: Number(whole) * 100 + Number(cents.padEnd(2, "0")), error: "" };
}

const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString();

/** What's expired or coming due: insurance, registration, service, licenses, unsafe trucks. */
export function FleetReminders({ load }: { load: (withinDays: number) => Promise<FleetReminder[]> }) {
  const [rows, setRows] = useState<FleetReminder[] | null>(null);
  const [failed, setFailed] = useState("");
  const [days, setDays] = useState(30);

  useEffect(() => {
    let live = true;
    setFailed("");
    load(days)
      .then(data => { if (live) setRows(data); })
      .catch(err => { if (live) { setRows(null); setFailed(err instanceof ApiError && err.status === 403 ? "hidden" : "Reminders could not be loaded."); } });
    return () => { live = false; };
  }, [load, days]);

  if (failed === "hidden") return null;
  return <section className="panel fleet-reminders">
    <div className="section-title"><div><p className="eyebrow">FLEET</p><h2>Coming due</h2></div>
      <label className="inline-select">Look ahead<select value={days} onChange={event => setDays(Number(event.target.value))}>
        <option value={14}>2 weeks</option><option value={30}>30 days</option><option value={60}>60 days</option><option value={90}>90 days</option>
      </select></label></div>
    {failed ? <p className="error" role="alert">{failed}</p>
      : rows === null ? <p className="muted" role="status">Loading reminders…</p>
      : !rows.length ? <p className="muted">Nothing expired or due in this window.</p>
      : <ul className="reminder-list">{rows.map((row, index) => <li key={`${row.kind}-${row.truck_id ?? row.driver_id}-${index}`} className={row.overdue ? "overdue" : ""}>
        <strong>{REMINDER_LABELS[row.kind] ?? row.kind}</strong>
        <span>{row.truck_id ? `Unit ${row.subject}` : row.subject}: {row.detail}</span>
        <span className="reminder-when">{row.due_on ? `${row.overdue ? "Overdue since" : "Due"} ${day(row.due_on)}` : "Out of service"}</span>
      </li>)}</ul>}
  </section>;
}

/** One truck's defects, maintenance, insurance and registration, with manager entry forms. */
export function TruckUpkeepPanel({ truckId, api, onChanged }: { truckId: string; api: UpkeepApi; onChanged: () => void }) {
  const [data, setData] = useState<TruckUpkeep | null>(null);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [fixNotes, setFixNotes] = useState<Record<string, string>>({});
  const [service, setService] = useState({ performed_on: "", work: "", odometer: "", vendor: "", cost: "", next_due_on: "", next_due_odometer: "" });
  const [doc, setDoc] = useState<{ kind: TruckDocumentInput["kind"]; reference: string; expires_on: string; label: string }>({ kind: "insurance", reference: "", expires_on: "", label: "" });

  const load = useCallback(async () => {
    setLoadError("");
    try { setData(await api.load(truckId)); }
    catch (err) { setLoadError(err instanceof ApiError && err.status === 403 ? "Your role can't view truck upkeep." : "Truck records could not be loaded."); }
  }, [api, truckId]);

  useEffect(() => { void load(); }, [load]);

  async function run(work: () => Promise<string>, fallback: string) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { setNotice(await work()); await load(); onChanged(); }
    catch (err) { setError(writeMessage(err, fallback)); }
    finally { setBusy(false); }
  }

  function resolve(defectId: string) {
    const note = (fixNotes[defectId] ?? "").trim();
    if (!note) { setError("Say what was done to fix it."); return; }
    void run(async () => {
      await api.resolveDefect(defectId, note);
      setFixNotes(current => ({ ...current, [defectId]: "" }));
      return "Marked fixed. If the truck is out of service, return it to service when it's ready.";
    }, "The fix could not be saved.");
  }

  function addService(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!service.performed_on || !service.work.trim()) { setError("Enter the service date and what was done."); return; }
    const odo = parseOdometer(service.odometer);
    const nextOdo = parseOdometer(service.next_due_odometer);
    const cost = parseCost(service.cost);
    const problem = odo.error || nextOdo.error || cost.error;
    if (problem) { setError(problem); return; }
    void run(async () => {
      await api.recordMaintenance(truckId, {
        performed_on: service.performed_on, work: service.work.trim(), odometer: odo.value, vendor: service.vendor.trim() || null,
        cost_minor: cost.value, next_due_on: service.next_due_on || null, next_due_odometer: nextOdo.value
      });
      setService({ performed_on: "", work: "", odometer: "", vendor: "", cost: "", next_due_on: "", next_due_odometer: "" });
      return "Service recorded.";
    }, "The service could not be saved.");
  }

  function addDocument(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!doc.reference.trim() || !doc.expires_on) { setError("Enter the policy or registration number and its expiry date."); return; }
    if (doc.kind === "other" && !doc.label.trim()) { setError("Name the document."); return; }
    void run(async () => {
      await api.recordDocument(truckId, { kind: doc.kind, reference: doc.reference.trim(), expires_on: doc.expires_on, label: doc.label.trim() || null });
      setDoc({ kind: "insurance", reference: "", expires_on: "", label: "" });
      return "Saved. It replaces any earlier one of the same kind as the current record.";
    }, "The document could not be saved.");
  }

  if (loadError) return <div className="truck-upkeep"><p className="error" role="alert">{loadError}</p></div>;
  if (!data) return <div className="truck-upkeep"><p className="muted" role="status">Loading truck records…</p></div>;
  const open = data.defects.filter(item => !item.resolved_at);
  const fixed = data.defects.filter(item => item.resolved_at);

  return <div className="truck-upkeep">
    <h3>Unit {data.truck.unit_number}</h3>
    {notice && <p className="success-note" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}

    <h4>Open problems</h4>
    {!open.length ? <p className="muted">None reported.</p> : <ul className="defect-list">{open.map(item => <li key={item.id} className={item.severity === "out_of_service" ? "unsafe" : ""}>
      <div><strong>{item.severity === "out_of_service" ? "Unsafe to drive" : "Minor"}</strong>: {item.description}</div>
      <small>{item.reported_by} · {new Date(item.created_at).toLocaleString()}</small>
      <div className="inline-action"><input aria-label={`What was done: ${item.description}`} placeholder="What was done" value={fixNotes[item.id] ?? ""} onChange={event => setFixNotes(current => ({ ...current, [item.id]: event.target.value }))} />
        <button type="button" className="quiet-button" disabled={busy} onClick={() => resolve(item.id)}>Mark fixed</button></div>
    </li>)}</ul>}
    {fixed.length > 0 && <details><summary>Fixed problems ({fixed.length})</summary><ul className="defect-list">{fixed.map(item => <li key={item.id}>
      <div>{item.description}</div><small>Fixed by {item.resolved_by}: {item.resolution_note}</small></li>)}</ul></details>}

    <h4>Inspections</h4>
    {!data.inspections.length ? <p className="muted">No inspections yet.</p> : <ul className="inspection-list">{data.inspections.slice(0, 5).map(item => {
      const problems = item.items.filter(answer => !answer.ok).length;
      return <li key={item.id}>{new Date(item.created_at).toLocaleString()} · {item.kind === "pre_trip" ? "Before shift" : "After shift"} · {item.inspected_by} · {problems ? `${problems} problem${problems === 1 ? "" : "s"}` : "passed"}{item.odometer !== null ? ` · ${item.odometer.toLocaleString()} mi` : ""}</li>;
    })}</ul>}

    <h4>Insurance and registration</h4>
    {!data.documents.length ? <p className="muted">Nothing recorded.</p> : <ul className="document-list">{data.documents.filter(item => item.current).map(item => <li key={item.id}>
      <strong>{item.kind === "other" ? item.label : DOC_LABELS[item.kind]}</strong> {item.reference}, expires {day(item.expires_on)}</li>)}</ul>}
    <form className="form-grid compact" onSubmit={addDocument} aria-label="Add insurance or registration">
      <label>Kind<select value={doc.kind} onChange={event => setDoc({ ...doc, kind: event.target.value as TruckDocumentInput["kind"] })}>
        <option value="insurance">Insurance</option><option value="registration">Registration</option><option value="other">Other</option></select></label>
      {doc.kind === "other" && <label>Document name<input value={doc.label} maxLength={160} onChange={event => setDoc({ ...doc, label: event.target.value })} /></label>}
      <label>Policy or registration number<input value={doc.reference} maxLength={160} onChange={event => setDoc({ ...doc, reference: event.target.value })} /></label>
      <label>Expires<input type="date" value={doc.expires_on} onChange={event => setDoc({ ...doc, expires_on: event.target.value })} /></label>
      <button className="secondary" disabled={busy}>Save document</button>
    </form>

    <h4>Service history</h4>
    {!data.maintenance.length ? <p className="muted">No service recorded.</p> : <ul className="maintenance-list">{data.maintenance.map(item => <li key={item.id}>
      {day(item.performed_on)} · {item.work}{item.vendor ? ` · ${item.vendor}` : ""}{item.cost_minor !== null ? ` · ${formatMoney(item.cost_minor, "USD")}` : ""}
      {(item.next_due_on || item.next_due_odometer !== null) && <small> Next due {[item.next_due_on && day(item.next_due_on), item.next_due_odometer !== null && `${item.next_due_odometer.toLocaleString()} mi`].filter(Boolean).join(" or ")}</small>}
    </li>)}</ul>}
    <form className="form-grid compact" onSubmit={addService} aria-label="Record service">
      <label>Service date<input type="date" value={service.performed_on} onChange={event => setService({ ...service, performed_on: event.target.value })} /></label>
      <label>What was done<input value={service.work} maxLength={500} onChange={event => setService({ ...service, work: event.target.value })} /></label>
      <label>Odometer (optional)<input inputMode="numeric" value={service.odometer} onChange={event => setService({ ...service, odometer: event.target.value })} /></label>
      <label>Shop (optional)<input value={service.vendor} maxLength={160} onChange={event => setService({ ...service, vendor: event.target.value })} /></label>
      <label>Cost (optional)<input inputMode="decimal" value={service.cost} onChange={event => setService({ ...service, cost: event.target.value })} /></label>
      <label>Next due date (optional)<input type="date" value={service.next_due_on} onChange={event => setService({ ...service, next_due_on: event.target.value })} /></label>
      <label>Next due odometer (optional)<input inputMode="numeric" value={service.next_due_odometer} onChange={event => setService({ ...service, next_due_odometer: event.target.value })} /></label>
      <button className="secondary" disabled={busy}>Record service</button>
    </form>
  </div>;
}
