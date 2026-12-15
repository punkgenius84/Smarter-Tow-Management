import { FormEvent, Fragment, useCallback, useEffect, useState } from "react";
import { ApiError, type Driver, type DriverInput, type DriverUpdate, type Member, type Truck, type TruckInput } from "./api";
import { FleetReminders, TruckUpkeepPanel, type UpkeepApi } from "./FleetUpkeep";

const label = (value: string) => value.replaceAll("_", " ");
const TRUCK_CLASSES = ["light", "medium", "heavy"] as const;
const BODY_TYPES = ["rollback", "wheel_lift", "integrated", "heavy_wrecker", "service_vehicle"] as const;
const LICENSE_CLASSES = ["E", "C", "B", "A"] as const;

export type FleetApi = {
  trucks: () => Promise<Truck[]>;
  drivers: () => Promise<Driver[]>;
  members: () => Promise<Member[]>;
  createTruck: (body: TruckInput) => Promise<Truck>;
  setTruckStatus: (truckId: string, status: string, reason: string) => Promise<Truck>;
  createDriver: (body: DriverInput) => Promise<Driver>;
  setDuty: (driverId: string, status: string) => Promise<Driver>;
  updateDriver: (driverId: string, body: DriverUpdate) => Promise<Driver>;
};

const emptyTruck = {
  unit_number: "", truck_class: "light", body_type: "rollback", has_winch: false, has_dollies: false,
  has_go_jacks: false, low_clearance_capable: false, max_tow_weight_lbs: "", plate: "", vin: "", allow_unverified_vin: false
};

function message(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't make this change.";
    return err.message || fallback;
  }
  return fallback;
}

/** A whole number of pounds, or null when left blank. Returns an error string when invalid. */
export function parseWeight(value: string): { value: number | null; error: string } {
  const text = value.trim();
  if (!text) return { value: null, error: "" };
  if (!/^\d{1,6}$/.test(text) || Number(text) <= 0) return { value: null, error: "Max tow weight must be a whole number of pounds." };
  return { value: Number(text), error: "" };
}

/**
 * Trucks and driver profiles for the active company: list, add, take a truck out of service,
 * and put drivers on or off duty. Loaders are bound to the company by the caller (remounted
 * with `key={companyId}`); the server enforces every permission and tenant boundary.
 */
export function FleetSetup({ fleet, upkeep }: { fleet: FleetApi; upkeep?: UpkeepApi }) {
  const [trucks, setTrucks] = useState<Truck[]>([]);
  const [drivers, setDrivers] = useState<Driver[]>([]);
  const [members, setMembers] = useState<Member[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [truck, setTruck] = useState(emptyTruck);
  const [truckOpen, setTruckOpen] = useState(false);
  const [statusReason, setStatusReason] = useState<Record<string, string>>({});
  const [driverOpen, setDriverOpen] = useState(false);
  const [driverMember, setDriverMember] = useState("");
  const [editing, setEditing] = useState<{ id: string; phone: string; license_class: string; license_expires_on: string; light: boolean; medium: boolean; heavy: boolean; reason: string } | null>(null);
  const [licenseClass, setLicenseClass] = useState("");
  const [licenseExpires, setLicenseExpires] = useState("");
  const [driverPhone, setDriverPhone] = useState("");
  const [classes, setClasses] = useState({ light: true, medium: false, heavy: false });
  const [recordsFor, setRecordsFor] = useState("");
  const [vinCheckFailed, setVinCheckFailed] = useState(false);

  const load = useCallback(async () => {
    setLoading(true); setLoadError("");
    try {
      const [truckRows, driverRows] = await Promise.all([fleet.trucks(), fleet.drivers()]);
      setTrucks(truckRows); setDrivers(driverRows);
    } catch (err) {
      setLoadError(err instanceof ApiError && err.status === 403 ? "Your role can't view the fleet in this company." : "The fleet could not be loaded.");
    } finally { setLoading(false); }
    // The member directory needs a separate permission; without it, adding drivers is hidden.
    try { setMembers(await fleet.members()); } catch { setMembers(null); }
  }, [fleet]);

  useEffect(() => { void load(); }, [load]);

  async function run(work: () => Promise<string>, fallback: string, onError?: (err: unknown) => void) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { setNotice(await work()); }
    catch (err) { setError(message(err, fallback)); onError?.(err); }
    finally { setBusy(false); }
  }

  function addTruck(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!truck.unit_number.trim()) { setError("Enter a unit number."); return; }
    const weight = parseWeight(truck.max_tow_weight_lbs);
    if (weight.error) { setError(weight.error); return; }
    void run(async () => {
      const created = await fleet.createTruck({
        unit_number: truck.unit_number.trim(), truck_class: truck.truck_class, body_type: truck.body_type,
        has_winch: truck.has_winch, has_dollies: truck.has_dollies, has_go_jacks: truck.has_go_jacks,
        low_clearance_capable: truck.low_clearance_capable, max_tow_weight_lbs: weight.value,
        plate: truck.plate.trim() || null, vin: truck.vin.trim() || null,
        ...(truck.allow_unverified_vin ? { allow_unverified_vin: true } : {})
      });
      setTrucks(current => [...current, created].sort((a, b) => a.unit_number.localeCompare(b.unit_number)));
      setTruck(emptyTruck); setTruckOpen(false); setVinCheckFailed(false);
      return `Truck ${created.unit_number} added.`;
    }, "The truck could not be added.", err => {
      if (err instanceof ApiError && err.status === 422 && /check digit/i.test(err.message)) setVinCheckFailed(true);
    });
  }

  function toggleTruck(item: Truck) {
    const next = item.status === "in_service" ? "out_of_service" : "in_service";
    const reason = (statusReason[item.id] ?? "").trim();
    if (!reason) { setError(`Give a reason for marking unit ${item.unit_number} ${label(next)}.`); return; }
    void run(async () => {
      const updated = await fleet.setTruckStatus(item.id, next, reason);
      setTrucks(current => current.map(row => row.id === updated.id ? updated : row));
      setStatusReason(current => ({ ...current, [item.id]: "" }));
      return `Unit ${updated.unit_number} is now ${label(updated.status)}.`;
    }, "The truck status could not be changed.");
  }

  function addDriver(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!driverMember) { setError("Choose the team member who will drive."); return; }
    if (!classes.light && !classes.medium && !classes.heavy) { setError("Choose at least one truck class this driver may operate."); return; }
    void run(async () => {
      const created = await fleet.createDriver({
        membership_id: driverMember, ...(driverPhone.trim() ? { phone: driverPhone.trim() } : {}), license_class: licenseClass || null, license_expires_on: licenseExpires || null,
        can_operate_light: classes.light, can_operate_medium: classes.medium, can_operate_heavy: classes.heavy
      });
      setDrivers(current => [...current, created]);
      setMembers(current => current?.map(row => row.membership_id === created.membership_id ? { ...row, driver_id: created.id } : row) ?? null);
      setDriverMember(""); setDriverPhone(""); setLicenseClass(""); setLicenseExpires(""); setClasses({ light: true, medium: false, heavy: false }); setDriverOpen(false);
      return `${created.display_name} can now be assigned jobs once on duty.`;
    }, "The driver profile could not be added.");
  }

  function toggleDuty(item: Driver) {
    const next = item.duty_status === "on_duty" ? "off_duty" : "on_duty";
    void run(async () => {
      const updated = await fleet.setDuty(item.id, next);
      setDrivers(current => current.map(row => row.id === updated.id ? updated : row));
      return `${updated.display_name} is now ${label(updated.duty_status)}.`;
    }, "The duty status could not be changed.");
  }

  function startEdit(item: Driver) {
    setError("");
    setEditing({ id: item.id, phone: item.phone ?? "", license_class: item.license_class ?? "", license_expires_on: item.license_expires_on ?? "",
      light: item.can_operate_light, medium: item.can_operate_medium, heavy: item.can_operate_heavy, reason: "" });
  }

  function saveEdit(event: FormEvent<HTMLFormElement>, item: Driver) {
    event.preventDefault();
    if (!editing) return;
    const body: DriverUpdate = { reason: editing.reason.trim() };
    if (editing.phone.trim() !== (item.phone ?? "")) body.phone = editing.phone.trim() || null;
    if (editing.license_class !== (item.license_class ?? "")) body.license_class = editing.license_class || null;
    if (editing.license_expires_on !== (item.license_expires_on ?? "")) body.license_expires_on = editing.license_expires_on || null;
    if (editing.light !== item.can_operate_light) body.can_operate_light = editing.light;
    if (editing.medium !== item.can_operate_medium) body.can_operate_medium = editing.medium;
    if (editing.heavy !== item.can_operate_heavy) body.can_operate_heavy = editing.heavy;
    if (Object.keys(body).length === 1) { setEditing(null); return; }
    if (!body.reason) { setError("Give a short reason for the change. It goes in the history."); return; }
    if (!editing.light && !editing.medium && !editing.heavy) { setError("Choose at least one truck class this driver may operate."); return; }
    void run(async () => {
      const updated = await fleet.updateDriver(item.id, body);
      setDrivers(current => current.map(row => row.id === updated.id ? updated : row));
      setEditing(null);
      return `${updated.display_name}'s driver profile was updated.`;
    }, "The driver profile could not be updated.");
  }

  const eligible = (members ?? []).filter(row => row.status === "active" && !row.driver_id);

  if (loading) return <p className="muted" role="status">Loading the fleet…</p>;
  if (loadError) return <div><p className="error" role="alert">{loadError}</p><button type="button" className="secondary" onClick={() => void load()}>Try again</button></div>;

  return <div className="fleet-setup">
    {notice && <p className="success-note" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}

    {upkeep && <FleetReminders load={upkeep.reminders} />}

    <section className="panel">
      <div className="section-title"><div><p className="eyebrow">FLEET</p><h2>Trucks</h2></div>
        <button type="button" className="secondary" onClick={() => { setTruckOpen(open => !open); setError(""); }}>{truckOpen ? "Cancel" : "+ Add truck"}</button></div>
      {truckOpen && <form className="form-grid" onSubmit={addTruck} aria-label="Add truck">
        <label>Unit number<input value={truck.unit_number} maxLength={40} onChange={event => setTruck({ ...truck, unit_number: event.target.value })} /></label>
        <label>Class<select value={truck.truck_class} onChange={event => setTruck({ ...truck, truck_class: event.target.value })}>{TRUCK_CLASSES.map(item => <option key={item} value={item}>{item}</option>)}</select></label>
        <label>Body<select value={truck.body_type} onChange={event => setTruck({ ...truck, body_type: event.target.value })}>{BODY_TYPES.map(item => <option key={item} value={item}>{label(item)}</option>)}</select></label>
        <label>Max tow weight (lbs, optional)<input inputMode="numeric" value={truck.max_tow_weight_lbs} onChange={event => setTruck({ ...truck, max_tow_weight_lbs: event.target.value })} /></label>
        <label>Plate (optional)<input value={truck.plate} maxLength={12} onChange={event => setTruck({ ...truck, plate: event.target.value })} /></label>
        <label>VIN (optional)<input value={truck.vin} maxLength={20} onChange={event => { setTruck({ ...truck, vin: event.target.value, allow_unverified_vin: false }); setVinCheckFailed(false); }} /></label>
        {vinCheckFailed && <label className="check-row span-two"><input type="checkbox" checked={truck.allow_unverified_vin} onChange={event => setTruck({ ...truck, allow_unverified_vin: event.target.checked })} /> I checked this VIN against the truck's title or door sticker; save it as typed</label>}
        <fieldset className="check-group"><legend>Equipment</legend>
          {(["has_winch", "has_dollies", "has_go_jacks", "low_clearance_capable"] as const).map(key => <label key={key} className="check-row">
            <input type="checkbox" checked={truck[key]} onChange={event => setTruck({ ...truck, [key]: event.target.checked })} /> {label(key.replace("has_", ""))}</label>)}
        </fieldset>
        <button className="primary" disabled={busy}>{busy ? "Saving…" : "Add truck"}</button>
      </form>}
      {!trucks.length ? <p className="muted">No trucks yet. Add your first unit to start assigning jobs.</p>
        : <table className="data-table"><thead><tr><th>Unit</th><th>Class</th><th>Body</th><th>Equipment</th><th>Status</th><th>Change status</th>{upkeep && <th>Records</th>}</tr></thead>
          <tbody>{trucks.map(item => <tr key={item.id}>
            <td>{item.unit_number}</td><td>{item.truck_class}</td><td>{label(item.body_type)}</td>
            <td>{[item.has_winch && "winch", item.has_dollies && "dollies", item.has_go_jacks && "go-jacks", item.low_clearance_capable && "low clearance"].filter(Boolean).join(", ") || "—"}</td>
            <td><span className={`status-chip truck-${item.status}`}>{label(item.status)}</span></td>
            <td className="inline-action"><input aria-label={`Reason for unit ${item.unit_number}`} placeholder="Reason" value={statusReason[item.id] ?? ""} onChange={event => setStatusReason(current => ({ ...current, [item.id]: event.target.value }))} />
              <button type="button" className="quiet-button" disabled={busy} onClick={() => toggleTruck(item)}>{item.status === "in_service" ? "Take out of service" : "Return to service"}</button></td>
            {upkeep && <td><button type="button" className="quiet-button" aria-expanded={recordsFor === item.id} onClick={() => setRecordsFor(recordsFor === item.id ? "" : item.id)}>{recordsFor === item.id ? "Close" : `Unit ${item.unit_number} records`}</button></td>}
          </tr>)}</tbody></table>}
      {upkeep && recordsFor && <TruckUpkeepPanel key={recordsFor} truckId={recordsFor} api={upkeep} onChanged={() => { void fleet.trucks().then(setTrucks).catch(() => undefined); }} />}
    </section>

    <section className="panel">
      <div className="section-title"><div><p className="eyebrow">TEAM</p><h2>Drivers</h2></div>
        {members && <button type="button" className="secondary" onClick={() => { setDriverOpen(open => !open); setError(""); }}>{driverOpen ? "Cancel" : "+ Add driver"}</button>}</div>
      {driverOpen && members && (eligible.length ? <form className="form-grid" onSubmit={addDriver} aria-label="Add driver">
        <label>Team member<select value={driverMember} onChange={event => setDriverMember(event.target.value)}>
          <option value="">Choose…</option>
          {eligible.map(row => <option key={row.membership_id} value={row.membership_id}>{row.display_name} ({row.email})</option>)}
        </select></label>
        <label>Phone (optional)<input type="tel" value={driverPhone} maxLength={40} onChange={event => setDriverPhone(event.target.value)} placeholder="(352) 555-0142" /></label>
        <label>License class (optional)<select value={licenseClass} onChange={event => setLicenseClass(event.target.value)}>
          <option value="">Not recorded</option>{LICENSE_CLASSES.map(item => <option key={item} value={item}>Class {item}</option>)}</select></label>
        <label>License expires (optional)<input type="date" value={licenseExpires} onChange={event => setLicenseExpires(event.target.value)} /></label>
        <fieldset className="check-group"><legend>May operate</legend>
          {(["light", "medium", "heavy"] as const).map(key => <label key={key} className="check-row">
            <input type="checkbox" checked={classes[key]} onChange={event => setClasses({ ...classes, [key]: event.target.checked })} /> {key}</label>)}
        </fieldset>
        <button className="primary" disabled={busy}>{busy ? "Saving…" : "Add driver"}</button>
      </form> : <p className="muted">Every active team member already has a driver profile. Invite someone first to add another driver.</p>)}
      {!drivers.length ? <p className="muted">No drivers yet.</p>
        : <table className="data-table"><thead><tr><th>Name</th><th>Phone</th><th>License</th><th>May operate</th><th>Duty</th><th></th></tr></thead>
          <tbody>{drivers.map(item => <Fragment key={item.id}><tr>
            <td>{item.display_name}</td>
            <td>{item.phone ? <a href={`tel:${item.phone}`}>{item.phone}</a> : "—"}</td>
            <td>{item.license_class ? `Class ${item.license_class}` : "—"}{item.license_expires_on ? ` · expires ${item.license_expires_on}` : ""}</td>
            <td>{[item.can_operate_light && "light", item.can_operate_medium && "medium", item.can_operate_heavy && "heavy"].filter(Boolean).join(", ") || "—"}</td>
            <td><span className={`status-chip duty-${item.duty_status}`}>{label(item.duty_status)}</span></td>
            <td><button type="button" className="quiet-button" disabled={busy} onClick={() => toggleDuty(item)}>{item.duty_status === "on_duty" ? "Go off duty" : "Put on duty"}</button>
              <button type="button" className="quiet-button" disabled={busy} onClick={() => editing?.id === item.id ? setEditing(null) : startEdit(item)}>{editing?.id === item.id ? "Close" : "Edit"}</button></td>
          </tr>
          {editing?.id === item.id && <tr className="edit-row"><td colSpan={6}><form className="form-grid" onSubmit={event => saveEdit(event, item)} aria-label={`Edit ${item.display_name}`}>
            <label>Phone<input type="tel" value={editing.phone} maxLength={40} onChange={event => setEditing({ ...editing, phone: event.target.value })} placeholder="(352) 555-0142" /></label>
            <label>License class<select value={editing.license_class} onChange={event => setEditing({ ...editing, license_class: event.target.value })}>
              <option value="">Not recorded</option>{LICENSE_CLASSES.map(cls => <option key={cls} value={cls}>Class {cls}</option>)}</select></label>
            <label>License expires<input type="date" value={editing.license_expires_on} onChange={event => setEditing({ ...editing, license_expires_on: event.target.value })} /></label>
            <fieldset className="check-group"><legend>May operate</legend>
              {(["light", "medium", "heavy"] as const).map(key => <label key={key} className="check-row">
                <input type="checkbox" checked={editing[key]} onChange={event => setEditing({ ...editing, [key]: event.target.checked })} /> {key}</label>)}
            </fieldset>
            <label className="span-two">Reason for the change<input value={editing.reason} maxLength={500} onChange={event => setEditing({ ...editing, reason: event.target.value })} placeholder="For example: renewed license" /></label>
            <p className="fine-print span-two">The name comes from the person's account. To make a driver inactive, suspend them on the Team page.</p>
            <button className="primary" disabled={busy}>{busy ? "Saving…" : "Save changes"}</button>
          </form></td></tr>}
          </Fragment>)}</tbody></table>}
    </section>
  </div>;
}
