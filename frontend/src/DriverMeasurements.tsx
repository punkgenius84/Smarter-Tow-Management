import { FormEvent, useEffect, useState } from "react";
import { ApiError, isTowingService, type DriverReportKind, type Job, type Measurement, type OdometerStage } from "./api";

// Mirrors backend job_invoicing: when the active driver may record each item.
const ODOMETER_STATUSES: Record<OdometerStage, ReadonlySet<string>> = {
  loaded: new Set(["loaded", "en_route_to_dest", "at_dest"]),
  at_dest: new Set(["at_dest"])
};
const REPORT_STATUSES: ReadonlySet<string> = new Set(["on_scene", "loaded", "en_route_to_dest", "at_dest"]);
const SHOWN_STATUSES: ReadonlySet<string> = new Set([...REPORT_STATUSES, "completed"]);

const KIND_LABELS: Record<string, string> = {
  odometer_loaded: "Odometer when loaded",
  odometer_at_dest: "Odometer at destination",
  winch_feet: "Winch feet",
  skates_dollies: "Skates / dollies",
  deadhead_miles: "Deadhead miles",
  routing_estimate: "Routing estimate (loaded miles)"
};
export const measurementLabel = (kind: string) => KIND_LABELS[kind] ?? kind.replaceAll("_", " ");

const thousandths = (whole: string, fraction = "") => BigInt(`${whole}${fraction.padEnd(3, "0")}`);

/** A non-negative decimal string with up to 3 places, at most `max`. Compared as integers, never floats. */
export function decimalError(raw: string, max: string): string {
  const value = raw.trim();
  if (!value) return "Enter a number.";
  const match = /^(\d+)(?:\.(\d{1,3}))?$/.exec(value);
  if (!match) return "Use digits only, with at most 3 decimal places (for example 48213.5).";
  const [maxWhole, maxFraction] = max.split(".");
  if (thousandths(match[1], match[2]) > thousandths(maxWhole, maxFraction)) return `Must be at most ${max}.`;
  return "";
}
// Backend limits: MAX_ODOMETER and the winch_feet maximum in job_invoicing.py.
const ODOMETER_MAX = "9999999.999";
const WINCH_MAX = "5000";

function displayValue(row: Measurement): string {
  if (row.kind === "skates_dollies") return row.value.startsWith("1") ? "Used" : "Not used";
  if (row.kind === "winch_feet") return `${row.value} ft`;
  return row.value;
}

function failureMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Only the driver assigned to this job can record this.";
    if (err.status === 404) return "This job is no longer assigned to you.";
    if (err.status === 409) return `${err.message} Contact dispatch if it needs fixing.`;
    if (err.status === 422) return err.message;
    if (err.status === 429) return "Too many requests. Wait a moment and try again.";
  }
  return "Not saved. Check your signal and try again; repeating the same entry is safe.";
}

type Entry = { key: string; title: string; save: () => Promise<Measurement> };

/**
 * On-scene capture for one assigned job in the driver workspace. `load`, `recordOdometer` and
 * `recordReport` must already be bound to the active company (stable across renders); the server alone decides
 * whether this user is the job's active driver.
 */
export function DriverMeasurements({ job, load, recordOdometer, recordReport }: {
  job: Job;
  load: (jobId: string) => Promise<Measurement[]>;
  recordOdometer: (jobId: string, body: { stage: OdometerStage; reading: string }) => Promise<Measurement>;
  recordReport: (jobId: string, body: { kind: DriverReportKind; value: string }) => Promise<Measurement>;
}) {
  const [rows, setRows] = useState<Measurement[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailure, setLoadFailure] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [loadedReading, setLoadedReading] = useState("");
  const [destReading, setDestReading] = useState("");
  const [winchFeet, setWinchFeet] = useState("");
  const [skates, setSkates] = useState("");
  const [saving, setSaving] = useState("");
  const [failures, setFailures] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState("");

  const relevant = isTowingService(job.service_type) && SHOWN_STATUSES.has(job.status);

  useEffect(() => {
    if (!relevant) return;
    let live = true;
    setLoading(true); setLoadFailure("");
    load(job.id)
      .then(result => { if (live) setRows(result); })
      .catch(err => {
        if (!live) return;
        setRows([]);
        setLoadFailure(err instanceof ApiError && err.status === 403 ? "You can't view this job's measurements." : "Measurements could not be loaded.");
      })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [load, job.id, attempt, relevant]);

  if (!relevant) return null;

  const superseded = new Set(rows.map(row => row.supersedes_id).filter(Boolean));
  const has = (kind: string) => rows.some(row => row.kind === kind && !superseded.has(row.id));

  async function save(entry: Entry) {
    if (saving) return;
    setSaving(entry.key); setSaved(""); setFailures(current => ({ ...current, [entry.key]: "" }));
    try {
      await entry.save();
      setSaved(`${entry.title} saved.`);
      setAttempt(value => value + 1);
    } catch (err) {
      setFailures(current => ({ ...current, [entry.key]: failureMessage(err) }));
      if (err instanceof ApiError && err.status === 409) setAttempt(value => value + 1);
    } finally {
      setSaving("");
    }
  }

  function submitDecimal(event: FormEvent<HTMLFormElement>, key: string, title: string, raw: string, max: string, send: (value: string) => Promise<Measurement>) {
    event.preventDefault();
    const problem = decimalError(raw, max);
    if (problem) { setFailures(current => ({ ...current, [key]: problem })); return; }
    void save({ key, title, save: () => send(raw.trim()) });
  }

  const canRecord = !loading && !loadFailure;
  const forms: JSX.Element[] = [];
  if (canRecord && ODOMETER_STATUSES.loaded.has(job.status) && !has("odometer_loaded")) {
    forms.push(<form key="odo-loaded" onSubmit={event => submitDecimal(event, "odo-loaded", "Loaded odometer", loadedReading, ODOMETER_MAX, reading => recordOdometer(job.id, { stage: "loaded", reading }))}>
      <label>Odometer when loaded<input inputMode="decimal" autoComplete="off" value={loadedReading} onChange={event => setLoadedReading(event.target.value)} placeholder="Truck odometer" /></label>
      <button className="primary touch-button" disabled={!!saving}>{saving === "odo-loaded" ? "Saving…" : "Save reading"}</button>
      {failures["odo-loaded"] && <p className="error" role="alert">{failures["odo-loaded"]}</p>}
    </form>);
  }
  if (canRecord && ODOMETER_STATUSES.at_dest.has(job.status) && !has("odometer_at_dest")) {
    forms.push(<form key="odo-dest" onSubmit={event => submitDecimal(event, "odo-dest", "Destination odometer", destReading, ODOMETER_MAX, reading => recordOdometer(job.id, { stage: "at_dest", reading }))}>
      <label>Odometer at destination<input inputMode="decimal" autoComplete="off" value={destReading} onChange={event => setDestReading(event.target.value)} placeholder="Truck odometer" /></label>
      <button className="primary touch-button" disabled={!!saving}>{saving === "odo-dest" ? "Saving…" : "Save reading"}</button>
      {failures["odo-dest"] && <p className="error" role="alert">{failures["odo-dest"]}</p>}
    </form>);
  }
  if (canRecord && REPORT_STATUSES.has(job.status) && !has("winch_feet")) {
    forms.push(<form key="winch" onSubmit={event => submitDecimal(event, "winch", "Winch feet", winchFeet, WINCH_MAX, value => recordReport(job.id, { kind: "winch_feet", value }))}>
      <label>Winch feet (0 if none)<input inputMode="decimal" autoComplete="off" value={winchFeet} onChange={event => setWinchFeet(event.target.value)} /></label>
      <button className="primary touch-button" disabled={!!saving}>{saving === "winch" ? "Saving…" : "Save winch feet"}</button>
      {failures.winch && <p className="error" role="alert">{failures.winch}</p>}
    </form>);
  }
  if (canRecord && REPORT_STATUSES.has(job.status) && !has("skates_dollies")) {
    forms.push(<form key="skates" onSubmit={event => {
      event.preventDefault();
      if (skates !== "0" && skates !== "1") { setFailures(current => ({ ...current, skates: "Choose whether skates or dollies were used." })); return; }
      void save({ key: "skates", title: "Skates / dollies", save: () => recordReport(job.id, { kind: "skates_dollies", value: skates }) });
    }}>
      <fieldset><legend>Skates or dollies used?</legend>
        <label className="check-row"><input type="radio" name={`skates-${job.id}`} value="1" checked={skates === "1"} onChange={() => setSkates("1")} /> Yes</label>
        <label className="check-row"><input type="radio" name={`skates-${job.id}`} value="0" checked={skates === "0"} onChange={() => setSkates("0")} /> No</label>
      </fieldset>
      <button className="primary touch-button" disabled={!!saving}>{saving === "skates" ? "Saving…" : "Save"}</button>
      {failures.skates && <p className="error" role="alert">{failures.skates}</p>}
    </form>);
  }

  return <section className="driver-measurements" aria-label="Job measurements">
    <h3>Measurements</h3>
    {loading ? <p className="muted" role="status">Loading measurements…</p>
      : loadFailure ? <div><p className="error" role="alert">{loadFailure}</p><button type="button" className="secondary touch-button" onClick={() => setAttempt(value => value + 1)}>Try again</button></div>
      : !rows.length ? <p className="muted">Nothing recorded for this job yet.</p>
      : <ul className="measurement-list">{rows.map(row => <li key={row.id} className={superseded.has(row.id) ? "superseded" : undefined}>
          <span>{measurementLabel(row.kind)}</span><strong>{displayValue(row)}</strong>
          <small>{new Date(row.recorded_at).toLocaleString()}{row.supersedes_id ? " · correction" : ""}{superseded.has(row.id) ? " · replaced" : ""}</small>
        </li>)}</ul>}
    {saved && <p className="success-note" role="status">{saved}</p>}
    {forms}
  </section>;
}
