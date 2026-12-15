import { FormEvent, useEffect, useState } from "react";
import { ApiError, Customer, Job, JobVehicle } from "./api";
import { needsTowAuthority, TOW_AUTHORITIES } from "./towAuthority";

/** Statuses where nobody has been sent yet: corrections need no reason and the
 * priced fields (service, tow authority, vehicle class) can still change. */
const PRE_DISPATCH = new Set(["new", "quoted"]);
const CLOSED = new Set(["completed", "cancelled", "unable_to_service"]);
const PRICED_SERVICES = ["tow", "jump_start", "lockout", "tire_change"];

export type EditCallApi = {
  vehicle: (jobId: string) => Promise<JobVehicle | null>;
  saveDetails: (job: Job, changes: Record<string, unknown>, reason: string | null, reprice: boolean) => Promise<Job>;
  saveVehicle: (jobId: string, version: number, vehicle: Record<string, unknown>, reason: string | null, reprice: boolean) => Promise<void>;
  reload: (jobId: string) => Promise<Job>;
};

type Draft = {
  customer_id: string; service_type: string; tow_authority: string;
  pickup_address: string; pickup_notes: string; destination_address: string; destination_notes: string;
  model_year: string; make: string; model: string; color: string; plate: string; plate_state: string; vin: string;
  vehicle_class: string; weight_lbs: string; low_clearance: string;
};

const VEHICLE_TEXT = ["make", "model", "color", "plate", "plate_state", "vin"] as const;

function stage(job: Job): string {
  return job.status === "on_hold" ? job.held_from_status ?? "on_hold" : job.status;
}

export function isPreDispatch(job: Job): boolean {
  return PRE_DISPATCH.has(stage(job));
}

export function isClosed(job: Job): boolean {
  return CLOSED.has(job.status);
}

function draftFrom(job: Job, vehicle: JobVehicle | null): Draft {
  const yesNo = (value: boolean | null | undefined) => value === true ? "yes" : value === false ? "no" : "";
  return {
    customer_id: job.customer_id ?? "", service_type: job.service_type, tow_authority: job.tow_authority ?? "",
    pickup_address: job.pickup_address, pickup_notes: job.pickup_notes ?? "",
    destination_address: job.destination_address ?? "", destination_notes: job.destination_notes ?? "",
    model_year: vehicle?.model_year?.toString() ?? "", make: vehicle?.make ?? "", model: vehicle?.model ?? "",
    color: vehicle?.color ?? "", plate: vehicle?.plate ?? "", plate_state: vehicle?.plate_state ?? "", vin: vehicle?.vin ?? "",
    vehicle_class: vehicle?.vehicle_class ?? "", weight_lbs: vehicle?.weight_lbs?.toString() ?? "", low_clearance: yesNo(vehicle?.low_clearance)
  };
}

const orNull = (value: string) => value.trim() ? value.trim() : null;

/** The job fields that differ from the original, in the API's shape. */
export function detailChanges(job: Job, before: Draft, after: Draft, priced: boolean): Record<string, unknown> {
  const changes: Record<string, unknown> = {};
  if (after.customer_id !== before.customer_id) changes.customer_id = after.customer_id || null;
  if (after.pickup_address.trim() !== before.pickup_address.trim()) {
    changes.pickup_address = after.pickup_address.trim();
    // The old pin points at the old address; clear it rather than leave it wrong.
    changes.pickup_lat = null; changes.pickup_lng = null;
  }
  if (after.destination_address.trim() !== before.destination_address.trim()) {
    changes.destination_address = orNull(after.destination_address);
    changes.destination_lat = null; changes.destination_lng = null;
  }
  for (const field of ["pickup_notes", "destination_notes"] as const) {
    if (after[field].trim() !== before[field].trim()) changes[field] = orNull(after[field]);
  }
  if (priced) {
    if (after.service_type !== job.service_type) changes.service_type = after.service_type;
    const authority = needsTowAuthority(after.service_type) ? after.tow_authority || null : null;
    if (authority !== (job.tow_authority ?? null)) changes.tow_authority = authority;
  }
  return changes;
}

/** The vehicle fields that differ, or a VIN/number error to show. */
export function vehicleChanges(before: Draft, after: Draft, priced: boolean): { changes: Record<string, unknown>; problem?: string } {
  const changes: Record<string, unknown> = {};
  for (const field of VEHICLE_TEXT) {
    if (after[field].trim() !== before[field].trim()) changes[field] = orNull(after[field]);
  }
  for (const field of ["model_year", "weight_lbs"] as const) {
    if (after[field].trim() === before[field].trim()) continue;
    if (!after[field].trim()) { changes[field] = null; continue; }
    const value = Number(after[field]);
    if (!Number.isInteger(value) || value < 1) return { changes, problem: field === "model_year" ? "Enter the year as four digits." : "Enter the weight as whole pounds." };
    changes[field] = value;
  }
  if (after.low_clearance !== before.low_clearance) changes.low_clearance = after.low_clearance === "" ? null : after.low_clearance === "yes";
  if (priced && after.vehicle_class !== before.vehicle_class) changes.vehicle_class = after.vehicle_class || null;
  return { changes };
}

export function EditCall({ job, customers, api, onSaved, onRequoteNeeded, onClose }: {
  job: Job;
  customers: Customer[];
  api: EditCallApi;
  onSaved: (job: Job, message: string) => void;
  onRequoteNeeded: () => void;
  onClose: () => void;
}) {
  const preDispatch = isPreDispatch(job);
  const reasonNeeded = !preDispatch;
  // After dispatch the priced fields stay locked unless the dispatcher deliberately re-prices
  // the call; the server enforces the same rule (reprice=true).
  const [repricing, setRepricing] = useState(false);
  const priced = preDispatch || repricing;
  const [original, setOriginal] = useState<Draft | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [reason, setReason] = useState("");
  const [vinConfirmed, setVinConfirmed] = useState(false);
  const [vinProblem, setVinProblem] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.vehicle(job.id)
      .then(vehicle => { if (live) { const start = draftFrom(job, vehicle); setOriginal(start); setDraft(start); } })
      .catch(err => { if (live) setError(err instanceof Error ? err.message : "Couldn't load the vehicle."); });
    return () => { live = false; };
    // Load once per opened call; a partial save bumps the version but keeps what was typed.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job.id]);

  if (isClosed(job)) return <div className="workflow-step"><p className="fine-print">This call is closed, so its details can't be changed here.</p><button type="button" className="quiet-button" onClick={onClose}>Close</button></div>;
  if (!draft || !original) return <div className="workflow-step"><p className="muted">{error || "Loading call details…"}</p></div>;

  const set = (patch: Partial<Draft>) => setDraft(current => current ? { ...current, ...patch } : current);
  const pricedChanged = priced && (draft.service_type !== original.service_type || draft.tow_authority !== original.tow_authority || draft.vehicle_class !== original.vehicle_class);
  const authorityMissing = needsTowAuthority(draft.service_type) && !draft.tow_authority;
  const serviceChoices = PRICED_SERVICES.includes(job.service_type) ? PRICED_SERVICES : [job.service_type, ...PRICED_SERVICES];

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft || !original) return;
    setError("");
    const details = detailChanges(job, original, draft, priced);
    const vehicle = vehicleChanges(original, draft, priced);
    if (vehicle.problem) { setError(vehicle.problem); return; }
    if ("vin" in vehicle.changes && vinConfirmed) vehicle.changes.allow_unverified_vin = true;
    const vehicleChanged = Object.keys(vehicle.changes).some(key => key !== "allow_unverified_vin");
    if (!Object.keys(details).length && !vehicleChanged) { setError("Nothing changed."); return; }
    const why = reasonNeeded ? reason.trim() : reason.trim() || null;
    if (reasonNeeded && !why) { setError("Say why you're correcting a call that's already dispatched."); return; }
    setBusy(true);
    let current = job;
    let detailsSaved = false;
    try {
      const reprice = repricing && pricedChanged;
      if (Object.keys(details).length) { current = await api.saveDetails(current, details, why, reprice); detailsSaved = true; }
      if (vehicleChanged) {
        await api.saveVehicle(job.id, current.version, vehicle.changes, why, reprice);
        current = await api.reload(job.id);
      }
      onSaved(current, reprice
        ? "Call updated. The old quote no longer counts, so get the customer's OK on a new estimate. The call can't be invoiced until then."
        : pricedChanged && job.status === "quoted"
          ? "Call updated. The price depends on what changed, so send the customer a new estimate before dispatch."
          : "Call updated. The change is in the job history.");
      if (reprice || (pricedChanged && job.status === "quoted")) onRequoteNeeded();
    } catch (err) {
      const message = err instanceof ApiError || err instanceof Error ? err.message : "Couldn't save the changes.";
      if (/check digit/i.test(message)) setVinProblem(true);
      setError(detailsSaved ? `The address and service changes were saved, but the vehicle wasn't: ${message}` : message);
      if (detailsSaved) onSaved(current, "");
    } finally {
      setBusy(false);
    }
  }

  return <form className="workflow-step edit-call" aria-label={`Edit call ${job.number}`} onSubmit={save}>
    <div className="section-title"><h3>Edit call details</h3><button type="button" className="quiet-button" onClick={onClose}>Cancel</button></div>
    <div className="form-grid">
      <label className="span-two">Customer<select value={draft.customer_id} onChange={event => set({ customer_id: event.target.value })}>
        <option value="">No customer linked</option>
        {customers.map(customer => <option key={customer.id} value={customer.id}>{customer.display_name}</option>)}
      </select></label>
      {priced ? <>
        <label>Service type<select value={draft.service_type} onChange={event => set({ service_type: event.target.value })}>{serviceChoices.map(item => <option key={item} value={item}>{item.replaceAll("_", " ")}</option>)}</select></label>
        {needsTowAuthority(draft.service_type) && <label>Who authorized this tow?<select value={draft.tow_authority} onChange={event => set({ tow_authority: event.target.value })}><option value="">Select one</option>{TOW_AUTHORITIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>}
      </> : <p className="fine-print span-two">Service type, tow authority and vehicle class are what the quote was priced on, so they're locked once the call is dispatched.</p>}
      {!preDispatch && <label className="span-two checkbox"><input type="checkbox" checked={repricing} onChange={event => { setRepricing(event.target.checked); if (!event.target.checked && original) set({ service_type: original.service_type, tow_authority: original.tow_authority, vehicle_class: original.vehicle_class }); }} />Re-price this call (change service, tow authority or vehicle class)</label>}
      <label className="span-two">Pickup address<input value={draft.pickup_address} onChange={event => set({ pickup_address: event.target.value })} required /></label>
      <label className="span-two">Pickup instructions<textarea rows={2} value={draft.pickup_notes} onChange={event => set({ pickup_notes: event.target.value })} /></label>
      <label className="span-two">Destination<input value={draft.destination_address} onChange={event => set({ destination_address: event.target.value })} /></label>
      <label className="span-two">Destination notes<textarea rows={2} value={draft.destination_notes} onChange={event => set({ destination_notes: event.target.value })} /></label>
      <label>Year<input inputMode="numeric" value={draft.model_year} onChange={event => set({ model_year: event.target.value })} /></label>
      <label>Make<input value={draft.make} onChange={event => set({ make: event.target.value })} /></label>
      <label>Model<input value={draft.model} onChange={event => set({ model: event.target.value })} /></label>
      <label>Color<input value={draft.color} onChange={event => set({ color: event.target.value })} /></label>
      <label>Plate<input value={draft.plate} onChange={event => set({ plate: event.target.value })} /></label>
      <label>Plate state<input maxLength={2} value={draft.plate_state} onChange={event => set({ plate_state: event.target.value })} /></label>
      <label className="span-two">VIN<input value={draft.vin} onChange={event => { set({ vin: event.target.value }); setVinConfirmed(false); setVinProblem(false); }} /></label>
      {vinProblem && <label className="span-two checkbox"><input type="checkbox" checked={vinConfirmed} onChange={event => setVinConfirmed(event.target.checked)} />I checked the VIN on the vehicle and it's typed correctly</label>}
      {priced && <label>Vehicle class<select value={draft.vehicle_class} onChange={event => set({ vehicle_class: event.target.value })}><option value="">Unknown</option><option value="light">Light</option><option value="medium">Medium</option><option value="heavy">Heavy</option></select></label>}
      <label>Weight (lbs)<input inputMode="numeric" value={draft.weight_lbs} onChange={event => set({ weight_lbs: event.target.value })} /></label>
      <label>Low clearance?<select value={draft.low_clearance} onChange={event => set({ low_clearance: event.target.value })}><option value="">Unknown</option><option value="yes">Yes</option><option value="no">No</option></select></label>
      <label className="span-two">{reasonNeeded ? "Reason for the correction (required)" : "Reason (optional)"}<input value={reason} onChange={event => setReason(event.target.value)} maxLength={500} /></label>
    </div>
    {pricedChanged && job.status === "quoted" && <p className="notice-box">This changes what the price is based on. After you save, the old quote no longer counts and the customer needs a new estimate before dispatch.</p>}
    {pricedChanged && !preDispatch && <p className="notice-box">This re-prices a call that's already dispatched. After you save, the accepted quote no longer counts: send the customer a new estimate and record their OK. The call can't be invoiced until then.</p>}
    {error && <p className="error" role="alert">{error}</p>}
    <button className="primary" disabled={busy || authorityMissing || !draft.pickup_address.trim()}>{busy ? "Saving…" : "Save changes"}</button>
  </form>;
}
