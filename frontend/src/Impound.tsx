import { FormEvent, useCallback, useEffect, useState } from "react";
import {
  ApiError, type HoldInput, type ImpoundDetail, type ImpoundRow, type ImpoundStorage, type ImpoundVehicle, type IntakeInput, type Job,
  type JobParty, type PartyInput, type ReleaseInput
} from "./api";
import { formatMoney } from "./money";

export type ImpoundApi = {
  list: (state: "in_custody" | "released" | "all") => Promise<ImpoundRow[]>;
  load: (impoundId: string) => Promise<ImpoundDetail>;
  forJob: (jobId: string) => Promise<{ impound_id: string | null }>;
  intake: (jobId: string, body: IntakeInput) => Promise<ImpoundDetail>;
  move: (impoundId: string, location: string, note: string | null) => Promise<ImpoundDetail>;
  hold: (impoundId: string, body: HoldInput) => Promise<ImpoundDetail>;
  lift: (impoundId: string, holdId: string, reason: string) => Promise<ImpoundDetail>;
  note: (impoundId: string, note: string) => Promise<ImpoundDetail>;
  release: (impoundId: string, body: ReleaseInput) => Promise<ImpoundDetail>;
  addParty: (jobId: string, body: PartyInput) => Promise<JobParty[]>;
  changeParty: (partyId: string, body: PartyInput & { change_reason: string }) => Promise<JobParty[]>;
  withdrawParty: (partyId: string, reason: string) => Promise<JobParty[]>;
};

export const HOLD_LABELS: Record<string, string> = {
  law_enforcement: "Police hold", insurance: "Insurance hold", owner_dispute: "Owner dispute", unpaid: "Unpaid balance", other: "Other hold"
};
const ROLE_LABELS: Record<string, string> = { owner: "Owner", lienholder: "Lienholder", insurer: "Insurer", other: "Other", agent: "Owner's agent" };
const TOWING = new Set(["tow", "transport", "accident_recovery"]);
const INTAKE_STATUSES = new Set(["at_dest", "completed"]);

function problem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't do this. Ask an owner or manager.";
    if ([404, 409, 422, 429].includes(err.status)) return err.message;
  }
  return fallback;
}

const blank = (value: string) => value.trim() || null;

/** "2019 Honda Accord, blue · FL ABC123 · VIN ending 4352" from whatever was recorded. */
export function vehicleLabel(v: ImpoundVehicle): string {
  const name = [v.model_year, v.make, v.model].filter(Boolean).join(" ");
  const parts = [name && v.color ? `${name}, ${v.color.toLowerCase()}` : name || v.color || "Vehicle"];
  if (v.plate) parts.push([v.plate_state, v.plate].filter(Boolean).join(" "));
  if (v.vin) parts.push(`VIN ending ${v.vin.slice(-6)}`);
  return parts.join(" · ");
}

const when = (iso: string) => new Date(iso).toLocaleString();
const daysText = (n: number) => `${n} day${n === 1 ? "" : "s"}`;

/** What was owed when a vehicle left unpaid, as the release recorded it. */
function unpaidAtRelease(value: unknown): string {
  if (!value || typeof value !== "object") return "";
  const bill = value as { status?: string; balance_minor?: number };
  if (bill.status === "not_invoiced") return ", released before it was invoiced";
  return typeof bill.balance_minor === "number" ? `, released with ${formatMoney(bill.balance_minor, "USD")} still owed` : ", released unpaid";
}

/** The storage line: the owner's daily rate × days stored. Shown only; it isn't on the invoice. */
export function storageText(storage: ImpoundStorage): string {
  const days = `${storage.days} day${storage.days === 1 ? "" : "s"}`;
  return `Storage: ${formatMoney(storage.daily_rate_minor, "USD")} a day × ${days} = ${formatMoney(storage.total_minor, "USD")}. It isn't added to the tow invoice.`;
}

/** The release screen's line about the tow bill, and whether releasing needs a confirmation. */
export function billNotice(status: string | undefined, balance: number | null | undefined): { text: string; unpaid: boolean } {
  if (status === "paid") return { text: "The tow bill is paid in full.", unpaid: false };
  if (status === "not_invoiced") return { text: "The tow isn't invoiced yet.", unpaid: true };
  if (status === "unpaid" || status === "partial") {
    return { text: typeof balance === "number" ? `${formatMoney(balance, "USD")} is still owed on the tow bill.` : "The tow bill isn't paid in full.", unpaid: true };
  }
  return { text: "", unpaid: false };
}

function eventText(kind: string, d: Record<string, unknown>): string {
  const s = (key: string) => (typeof d[key] === "string" ? (d[key] as string) : "");
  switch (kind) {
    case "moved": return `Moved from ${s("from")} to ${s("to")}${s("note") ? `: ${s("note")}` : ""}`;
    case "hold_placed": return `${HOLD_LABELS[s("hold_kind")] ?? "Hold"} placed: ${s("reason")}${s("requested_by") ? ` (asked by ${s("requested_by")})` : ""}`;
    case "hold_lifted": return `${HOLD_LABELS[s("hold_kind")] ?? "Hold"} lifted: ${s("reason")}`;
    case "released": return `Released to ${s("released_to_name")} (${ROLE_LABELS[s("released_to_role")] ?? s("released_to_role")}), photo ID checked${unpaidAtRelease(d.bill_at_release)}${s("note") ? `: ${s("note")}` : ""}`;
    default: return s("note");
  }
}

/** Everything about one impounded vehicle: where it is, holds, parties, history and release. */
export function ImpoundRecord({ impoundId, api, onChanged }: { impoundId: string; api: ImpoundApi; onChanged?: () => void }) {
  const [data, setData] = useState<ImpoundDetail | null>(null);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [moveTo, setMoveTo] = useState("");
  const [hold, setHold] = useState({ kind: "law_enforcement", reason: "", requested_by: "", reference: "" });
  const [liftReasons, setLiftReasons] = useState<Record<string, string>>({});
  const [note, setNote] = useState("");
  const [release, setRelease] = useState({ name: "", role: "owner", idChecked: false, note: "", unpaidOk: false });

  const reload = useCallback(() => {
    api.load(impoundId).then(setData).catch(err => setLoadError(problem(err, "This impound record could not be loaded.")));
  }, [api, impoundId]);
  useEffect(() => { setData(null); setLoadError(""); reload(); }, [reload]);

  async function run(action: () => Promise<ImpoundDetail>, done: string, reset: () => void) {
    setBusy(true); setError(""); setNotice("");
    try {
      setData(await action());
      reset();
      setNotice(done);
      onChanged?.();
    } catch (err) {
      setError(problem(err, "That didn't save. Check your connection and try again."));
    } finally {
      setBusy(false);
    }
  }

  if (loadError) return <p className="error" role="alert">{loadError}</p>;
  if (!data) return <p className="muted" role="status">Loading impound record…</p>;
  const active = data.holds.filter(h => h.active);
  const open = !data.released_at;
  const bill = billNotice(data.bill_status, data.bill_balance_minor);

  return <section className="impound-record" aria-label="Impound record">
    <div className="impound-head">
      <h3>{vehicleLabel(data.vehicle)}</h3>
      <p>{data.job_number ? `Job #${data.job_number} · ` : ""}{open ? <>At <strong>{data.location}</strong> · held {daysText(data.days_held)}</> : <>Released {when(data.released_at!)} after {daysText(data.days_held)}</>}</p>
      <p className="fine-print">Taken in by {data.intake_by} on {when(data.intake_at)}{data.keys_present === true ? " · keys with vehicle" : data.keys_present === false ? " · no keys" : ""}. Days are counted as calendar days since intake (the intake day is day 0).</p>
      {data.condition_notes && <p className="muted">Condition at intake: {data.condition_notes}</p>}
      {!open && data.storage && <p className="muted">At release: {storageText(data.storage)}</p>}
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="success-note" role="status">{notice}</p>}

    <div className="workflow-step"><h4>Holds</h4>
      {!data.holds.length ? <p className="muted">No holds.</p> : <ul className="hold-list">{data.holds.map(h => <li key={h.id} className={h.active ? "active-hold" : ""}>
        <strong>{HOLD_LABELS[h.hold_kind ?? ""] ?? "Hold"}</strong> {h.reason}{h.requested_by ? ` · asked by ${h.requested_by}` : ""}{h.reference ? ` · ref ${h.reference}` : ""}
        <span className="muted"> · placed by {h.placed_by} {when(h.placed_at)}</span>
        {!h.active && <span className="muted"> · lifted by {h.lifted_by} {h.lifted_at ? when(h.lifted_at) : ""}: {h.lift_reason}</span>}
        {h.active && open && data.can_release && <form className="inline-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void run(() => api.lift(impoundId, h.id, liftReasons[h.id] ?? ""), "Hold lifted.", () => setLiftReasons(r => ({ ...r, [h.id]: "" }))); }}>
          <label>Why it's lifted<input value={liftReasons[h.id] ?? ""} onChange={event => setLiftReasons(r => ({ ...r, [h.id]: event.target.value }))} maxLength={500} /></label>
          <button className="secondary" disabled={busy || !(liftReasons[h.id] ?? "").trim()}>Lift hold</button>
        </form>}
      </li>)}</ul>}
      {open && data.can_manage && <form className="form-grid" onSubmit={(event: FormEvent) => { event.preventDefault(); void run(() => api.hold(impoundId, { kind: hold.kind, reason: hold.reason, requested_by: blank(hold.requested_by), reference: blank(hold.reference) }), "Hold placed. The vehicle can't be released until it's lifted.", () => setHold({ kind: hold.kind, reason: "", requested_by: "", reference: "" })); }}>
        <label>Hold type<select value={hold.kind} onChange={event => setHold({ ...hold, kind: event.target.value })}>{Object.entries(HOLD_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label>Reason<input value={hold.reason} onChange={event => setHold({ ...hold, reason: event.target.value })} maxLength={500} /></label>
        <label>Asked for by (optional)<input value={hold.requested_by} onChange={event => setHold({ ...hold, requested_by: event.target.value })} maxLength={120} placeholder="Officer, agency or adjuster" /></label>
        <label>Case or claim number (optional)<input value={hold.reference} onChange={event => setHold({ ...hold, reference: event.target.value })} maxLength={60} /></label>
        <button className="secondary" disabled={busy || !hold.reason.trim()}>Place hold</button>
      </form>}
    </div>

    {open && data.can_manage && <div className="workflow-step"><h4>Move in the lot</h4>
      <form className="inline-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void run(() => api.move(impoundId, moveTo, null), "Location updated.", () => setMoveTo("")); }}>
        <label>New spot<input value={moveTo} onChange={event => setMoveTo(event.target.value)} maxLength={80} placeholder="Row, space or lot" /></label>
        <button className="secondary" disabled={busy || !moveTo.trim()}>Move</button>
      </form></div>}

    {open && data.can_release && <div className="workflow-step"><h4>Release</h4>
      {active.length ? <p className="warning" role="note">{active.length === 1 ? "1 hold is" : `${active.length} holds are`} still active. Lift {active.length === 1 ? "it" : "them"} before releasing the vehicle.</p>
        : <form className="form-grid" onSubmit={(event: FormEvent) => { event.preventDefault(); void run(() => api.release(impoundId, { released_to_name: release.name, released_to_role: release.role, id_checked: release.idChecked, note: blank(release.note), unpaid_acknowledged: bill.unpaid ? release.unpaidOk : false }), "Vehicle released.", () => setRelease({ name: "", role: "owner", idChecked: false, note: "", unpaidOk: false })); }}>
          {bill.text && <p className={bill.unpaid ? "warning span-two" : "muted span-two"} role="note">{bill.text}{bill.unpaid ? " Record the payment on the job first, or confirm below." : ""}</p>}
          {data.storage && <p className="storage-line span-two" role="note">{storageText(data.storage)}</p>}
          <label>Released to<input value={release.name} onChange={event => setRelease({ ...release, name: event.target.value })} maxLength={160} placeholder="Name on their ID" /></label>
          <label>They are the<select value={release.role} onChange={event => setRelease({ ...release, role: event.target.value })}>{["owner", "agent", "lienholder", "insurer", "other"].map(r => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</select></label>
          <label>Note (optional)<input value={release.note} onChange={event => setRelease({ ...release, note: event.target.value })} maxLength={500} /></label>
          <label className="check-row span-two"><input type="checkbox" checked={release.idChecked} onChange={event => setRelease({ ...release, idChecked: event.target.checked })} />I checked their photo ID (the ID number isn't stored)</label>
          {bill.unpaid && <label className="check-row span-two"><input type="checkbox" checked={release.unpaidOk} onChange={event => setRelease({ ...release, unpaidOk: event.target.checked })} />Release it anyway, without full payment</label>}
          <button className="primary" disabled={busy || !release.name.trim() || !release.idChecked || (bill.unpaid && !release.unpaidOk)}>Release vehicle</button>
        </form>}
    </div>}

    <PartiesPanel jobId={data.job_id} parties={data.parties} canManage={data.can_manage} api={api} onChanged={reload} />

    <div className="workflow-step"><h4>History</h4>
      <ul className="impound-history">
        <li><span className="muted">{when(data.intake_at)}</span> Taken in at {data.intake_location} by {data.intake_by}</li>
        {data.events.map(e => <li key={e.id}><span className="muted">{when(e.at)}</span> {eventText(e.kind, e.details)} <span className="muted">· {e.by}</span></li>)}
      </ul>
      {data.can_manage && <form className="inline-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void run(() => api.note(impoundId, note), "Note added.", () => setNote("")); }}>
        <label>Lot note<input value={note} onChange={event => setNote(event.target.value)} maxLength={1000} /></label>
        <button className="secondary" disabled={busy || !note.trim()}>Add note</button>
      </form>}
    </div>
  </section>;
}

type PartyForm = { role: string; name: string; source: string; address_line1: string; address_line2: string; city: string; state: string; postal_code: string; phone: string; email: string };
const EMPTY_PARTY: PartyForm = { role: "owner", name: "", source: "", address_line1: "", address_line2: "", city: "", state: "", postal_code: "", phone: "", email: "" };

function partyBody(form: PartyForm): PartyInput {
  return {
    role: form.role, name: form.name, source: form.source, address_line1: blank(form.address_line1), address_line2: blank(form.address_line2),
    city: blank(form.city), state: blank(form.state), postal_code: blank(form.postal_code), phone: blank(form.phone), email: blank(form.email)
  };
}

function fromParty(p: JobParty): PartyForm {
  return {
    role: p.role, name: p.name, source: p.source, address_line1: p.address_line1 ?? "", address_line2: p.address_line2 ?? "", city: p.city ?? "",
    state: p.state ?? "", postal_code: p.postal_code ?? "", phone: p.phone ?? "", email: p.email ?? ""
  };
}

/** Owner, lienholder and insurer on the call, with where each detail came from. */
export function PartiesPanel({ jobId, parties, canManage, api, onChanged }: { jobId: string; parties: JobParty[]; canManage: boolean; api: ImpoundApi; onChanged: () => void }) {
  const [rows, setRows] = useState(parties);
  const [form, setForm] = useState<PartyForm>(EMPTY_PARTY);
  const [editing, setEditing] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const [removing, setRemoving] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  useEffect(() => setRows(parties), [parties]);

  async function save(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      setRows(editing ? await api.changeParty(editing, { ...partyBody(form), change_reason: reason }) : await api.addParty(jobId, partyBody(form)));
      setForm(EMPTY_PARTY); setEditing(null); setReason("");
      onChanged();
    } catch (err) {
      setError(problem(err, "The party didn't save. Try again."));
    } finally {
      setBusy(false);
    }
  }

  async function remove(partyId: string) {
    setBusy(true); setError("");
    try {
      setRows(await api.withdrawParty(partyId, reason));
      setRemoving(null); setReason("");
      onChanged();
    } catch (err) {
      setError(problem(err, "The party wasn't removed. Try again."));
    } finally {
      setBusy(false);
    }
  }

  const set = (key: keyof PartyForm) => (event: { target: { value: string } }) => setForm({ ...form, [key]: event.target.value });
  return <div className="workflow-step"><h4>Owner, lienholder and insurer</h4>
    {error && <p className="error" role="alert">{error}</p>}
    {!rows.length ? <p className="muted">No one recorded yet.</p> : <ul className="party-list">{rows.map(p => <li key={p.id}>
      <strong>{ROLE_LABELS[p.role] ?? p.role}: {p.name}</strong>
      {p.has_mailing_address ? <span> · {[p.address_line1, p.address_line2, p.city].filter(Boolean).join(", ")}, {p.state} {p.postal_code}</span> : <span className="warning-text"> · no mailing address yet</span>}
      {p.phone && <span> · {p.phone}</span>}{p.email && <span> · {p.email}</span>}
      <span className="muted"> · source: {p.source} · {p.changed ? "updated" : "added"} by {p.recorded_by}</span>
      {canManage && <span className="row-actions">
        <button type="button" className="text-button" onClick={() => { setEditing(p.id); setRemoving(null); setForm(fromParty(p)); setReason(""); }}>Correct</button>
        <button type="button" className="text-button" onClick={() => { setRemoving(p.id); setEditing(null); setReason(""); }}>Remove</button>
      </span>}
      {removing === p.id && <form className="inline-form" onSubmit={(event: FormEvent) => { event.preventDefault(); void remove(p.id); }}>
        <label>Why remove {p.name}<input value={reason} onChange={event => setReason(event.target.value)} maxLength={500} /></label>
        <button className="secondary" disabled={busy || !reason.trim()}>Remove party</button>
        <button type="button" className="text-button" onClick={() => setRemoving(null)}>Cancel</button>
      </form>}
    </li>)}</ul>}
    {canManage && <form className="form-grid" onSubmit={save} aria-label={editing ? "Correct party" : "Add party"}>
      <label>Role<select value={form.role} onChange={set("role")}>{["owner", "lienholder", "insurer", "other"].map(r => <option key={r} value={r}>{ROLE_LABELS[r]}</option>)}</select></label>
      <label>Name<input value={form.name} onChange={set("name")} maxLength={160} /></label>
      <label className="span-two">Where this came from<input value={form.source} onChange={set("source")} maxLength={200} placeholder="For example: registration lookup by the officer, title record, owner by phone" /></label>
      <label>Street address<input value={form.address_line1} onChange={set("address_line1")} maxLength={160} /></label>
      <label>Address line 2<input value={form.address_line2} onChange={set("address_line2")} maxLength={160} /></label>
      <label>City<input value={form.city} onChange={set("city")} maxLength={80} /></label>
      <label>State<input value={form.state} onChange={set("state")} maxLength={2} placeholder="FL" /></label>
      <label>ZIP code<input value={form.postal_code} onChange={set("postal_code")} maxLength={10} inputMode="numeric" /></label>
      <label>Phone (optional)<input value={form.phone} onChange={set("phone")} maxLength={30} inputMode="tel" /></label>
      <label>Email (optional)<input value={form.email} onChange={set("email")} maxLength={254} inputMode="email" /></label>
      {editing && <label className="span-two">Reason for the correction<input value={reason} onChange={event => setReason(event.target.value)} maxLength={500} /></label>}
      <div className="span-two">
        <button className="secondary" disabled={busy || !form.name.trim() || !form.source.trim() || (editing !== null && !reason.trim())}>{editing ? "Save correction" : "Add party"}</button>
        {editing && <button type="button" className="text-button" onClick={() => { setEditing(null); setForm(EMPTY_PARTY); setReason(""); }}>Cancel</button>}
      </div>
    </form>}
  </div>;
}

/** The impound lot page: vehicles in custody (or released), and the selected record. */
export function ImpoundLot({ api }: { api: ImpoundApi }) {
  const [state, setState] = useState<"in_custody" | "released" | "all">("in_custody");
  const [rows, setRows] = useState<ImpoundRow[] | null>(null);
  const [failed, setFailed] = useState("");
  const [selected, setSelected] = useState<string | null>(null);

  const reload = useCallback(() => {
    setFailed("");
    api.list(state).then(setRows).catch(err => { setRows(null); setFailed(problem(err, "The impound lot could not be loaded.")); });
  }, [api, state]);
  useEffect(() => { reload(); }, [reload]);

  return <div className="impound-lot">
    <section className="panel">
      <div className="section-title"><div><p className="eyebrow">STORAGE</p><h2>Impound lot</h2></div>
        <label className="inline-select">Show<select value={state} onChange={event => setState(event.target.value as typeof state)}>
          <option value="in_custody">In the lot</option><option value="released">Released</option><option value="all">All</option>
        </select></label></div>
      <p className="fine-print">Vehicles are taken in from a finished tow on the dispatch board. Holds block release until they're lifted.</p>
      {failed ? <p className="error" role="alert">{failed}</p>
        : rows === null ? <p className="muted" role="status">Loading the lot…</p>
        : !rows.length ? <p className="muted">{state === "in_custody" ? "No vehicles in the lot." : "Nothing to show."}</p>
        : <ul className="impound-list">{rows.map(row => <li key={row.id} className={selected === row.id ? "selected" : ""}>
          <button type="button" className="text-button" onClick={() => setSelected(row.id)}>{vehicleLabel(row.vehicle)}</button>
          <span>Job #{row.job_number} · {row.released_at ? `released ${new Date(row.released_at).toLocaleDateString()}` : row.location} · {daysText(row.days_held)}</span>
          {row.active_holds > 0 && <span className="hold-badge">{row.active_holds === 1 ? "1 hold" : `${row.active_holds} holds`}</span>}
        </li>)}</ul>}
    </section>
    {selected && <section className="panel"><ImpoundRecord key={selected} impoundId={selected} api={api} onChanged={reload} /></section>}
  </div>;
}

/** On a job: take its vehicle into impound, or show its impound record. Hidden without access. */
export function JobImpound({ job, api }: { job: Job; api: ImpoundApi }) {
  const [impoundId, setImpoundId] = useState<string | null | undefined>(undefined);
  const [hidden, setHidden] = useState(false);
  const [form, setForm] = useState({ location: "", notes: "", keys: "unknown" });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const towing = TOWING.has(job.service_type);

  useEffect(() => {
    if (!towing) return;
    let live = true;
    api.forJob(job.id).then(result => { if (live) setImpoundId(result.impound_id); })
      .catch(err => { if (live) { if (err instanceof ApiError && err.status === 403) setHidden(true); else setError("Impound status could not be loaded."); } });
    return () => { live = false; };
  }, [api, job.id, towing]);

  if (!towing || hidden) return null;
  async function intake(event: FormEvent) {
    event.preventDefault();
    setBusy(true); setError("");
    try {
      const detail = await api.intake(job.id, { location: form.location, condition_notes: blank(form.notes), keys_present: form.keys === "unknown" ? null : form.keys === "yes" });
      setImpoundId(detail.id);
    } catch (err) {
      setError(problem(err, "The vehicle wasn't taken in. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return <div className="workflow-step"><h3>Impound</h3>
    {error && <p className="error" role="alert">{error}</p>}
    {impoundId === undefined ? (!error && <p className="muted" role="status">Checking impound…</p>)
      : impoundId ? <ImpoundRecord impoundId={impoundId} api={api} />
      : !INTAKE_STATUSES.has(job.status) ? <p className="fine-print">This vehicle can be taken into impound once the job reaches its destination.</p>
      : <form className="form-grid" onSubmit={intake}>
        <label>Lot location<input value={form.location} onChange={event => setForm({ ...form, location: event.target.value })} maxLength={80} placeholder="Row, space or lot" /></label>
        <label>Keys<select value={form.keys} onChange={event => setForm({ ...form, keys: event.target.value })}><option value="unknown">As recorded on the job</option><option value="yes">With the vehicle</option><option value="no">No keys</option></select></label>
        <label className="span-two">Condition at intake (optional)<textarea value={form.notes} onChange={event => setForm({ ...form, notes: event.target.value })} rows={2} maxLength={2000} /></label>
        <button className="primary" disabled={busy || !form.location.trim()}>{busy ? "Saving…" : "Take into impound"}</button>
      </form>}
  </div>;
}
