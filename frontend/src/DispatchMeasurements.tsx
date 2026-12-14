import { FormEvent, useEffect, useState } from "react";
import { ApiError, isTowingService, type DriverReportKind, type Job, type Measurement, type OdometerStage, type ReportMethod } from "./api";
import { decimalError, measurementLabel } from "./DriverMeasurements";

export type DispatchMeasurementsApi = {
  load: () => Promise<Measurement[]>;
  odometerForDriver: (body: { stage: OdometerStage; reading: string; reason: string }) => Promise<Measurement>;
  relayReport: (body: { kind: DriverReportKind; value: string; report_method: ReportMethod }) => Promise<Measurement>;
  correctOdometer: (body: { stage: OdometerStage; corrects_id: string; reading: string; reason: string }) => Promise<Measurement>;
  deadhead: (body: { miles: string; source: "dispatcher_entered" }) => Promise<Measurement>;
  routingEstimate: (body: { loaded_miles: string; provider: string }) => Promise<Measurement>;
};

// Mirrors backend job_invoicing: when office staff may record each item.
const ODOMETER_STATUSES: Record<OdometerStage, ReadonlySet<string>> = {
  loaded: new Set(["loaded", "en_route_to_dest", "at_dest", "completed"]),
  at_dest: new Set(["at_dest", "completed"])
};
const RELAY_STATUSES: ReadonlySet<string> = new Set(["on_scene", "loaded", "en_route_to_dest", "at_dest", "completed"]);
const DEADHEAD_STATUSES: ReadonlySet<string> = new Set(["at_dest", "completed"]);
const HIDDEN_STATUSES: ReadonlySet<string> = new Set(["new", "quoted", "cancelled", "unable_to_service"]);
const STAGE_KIND: Record<OdometerStage, string> = { loaded: "odometer_loaded", at_dest: "odometer_at_dest" };
const ODOMETER_MAX = "9999999.999";
const MILES_MAX = "2000";
const WINCH_MAX = "5000";
const METHODS: { key: ReportMethod; label: string }[] = [
  { key: "phone", label: "Phone" }, { key: "radio", label: "Radio" }, { key: "in_person", label: "In person" }
];

function value(row: Measurement): string {
  if (row.kind === "skates_dollies") return row.value.startsWith("1") ? "Used" : "Not used";
  if (row.kind === "winch_feet") return `${row.value} ft`;
  if (row.kind === "deadhead_miles" || row.kind === "routing_estimate") return `${row.value} mi`;
  return row.value;
}

function detail(row: Measurement): string {
  const parts = [new Date(row.recorded_at).toLocaleString()];
  if (row.provider) parts.push(`from ${row.provider}`);
  if (row.report_method && row.report_method !== "driver_app") parts.push(`relayed by ${row.report_method.replaceAll("_", " ")}`);
  if (row.on_behalf_reason) parts.push(`entered for the driver: ${row.on_behalf_reason}`);
  if (row.correction_reason) parts.push(`correction: ${row.correction_reason}`);
  return parts.join(" · ");
}

function failure(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't record this. Corrections need a supervisor or owner.";
    if (err.status === 404) return "This job is no longer available.";
    if (err.status === 409 || err.status === 422) return err.message;
    if (err.status === 429) return "Too many requests. Wait a moment and try again.";
  }
  return "Not saved. Try again; repeating the same entry is safe.";
}

/**
 * The office side of a towing job's measurements: the full record (with who entered what and
 * every correction), and forms to enter readings the driver phoned in, deadhead, a routing
 * estimate, or a correction. The server decides who may do each; corrections never overwrite.
 */
export function DispatchMeasurements({ job, measurementsApi }: { job: Job; measurementsApi: DispatchMeasurementsApi }) {
  const [rows, setRows] = useState<Measurement[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailure, setLoadFailure] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [open, setOpen] = useState("");
  const [stage, setStage] = useState<OdometerStage>("loaded");
  const [reading, setReading] = useState("");
  const [reason, setReason] = useState("");
  const [kind, setKind] = useState<DriverReportKind>("winch_feet");
  const [reportValue, setReportValue] = useState("");
  const [method, setMethod] = useState<ReportMethod>("phone");
  const [miles, setMiles] = useState("");
  const [provider, setProvider] = useState("");

  const shown = isTowingService(job.service_type) && !HIDDEN_STATUSES.has(job.status);

  useEffect(() => {
    if (!shown) return;
    let live = true;
    setLoading(true); setLoadFailure("");
    measurementsApi.load()
      .then(result => { if (live) setRows(result); })
      .catch(err => { if (live) { setRows([]); setLoadFailure(err instanceof ApiError && err.status === 403 ? "Your role can't view this job's measurements." : "Measurements could not be loaded."); } })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [measurementsApi, attempt, shown]);

  if (!shown) return null;

  const superseded = new Set(rows.map(row => row.supersedes_id).filter(Boolean) as string[]);
  const current = (k: string) => rows.find(row => row.kind === k && !superseded.has(row.id)) ?? null;
  const odometerStages = (Object.keys(STAGE_KIND) as OdometerStage[]);
  const missingStages = odometerStages.filter(s => ODOMETER_STATUSES[s].has(job.status) && !current(STAGE_KIND[s]));
  const correctable = odometerStages.filter(s => current(STAGE_KIND[s]));
  const missingReports = (["winch_feet", "skates_dollies"] as DriverReportKind[]).filter(k => !current(k));
  const actions = [
    missingStages.length && { key: "odometer", label: "Enter an odometer reading for the driver" },
    RELAY_STATUSES.has(job.status) && missingReports.length && { key: "report", label: "Enter what the driver reported" },
    DEADHEAD_STATUSES.has(job.status) && !current("deadhead_miles") && { key: "deadhead", label: "Record deadhead miles" },
    !current("routing_estimate") && { key: "routing", label: "Record a routing estimate" },
    correctable.length && { key: "correct", label: "Correct an odometer reading" }
  ].filter(Boolean) as { key: string; label: string }[];

  function start(key: string) {
    setOpen(open === key ? "" : key); setError(""); setNotice("");
    setReading(""); setReason(""); setReportValue(""); setMiles(""); setProvider("");
    if (key === "odometer" && missingStages.length) setStage(missingStages[0]);
    if (key === "correct" && correctable.length) setStage(correctable[0]);
    if (key === "report" && missingReports.length) setKind(missingReports[0]);
  }

  async function save(event: FormEvent<HTMLFormElement>, title: string, check: () => string, send: () => Promise<Measurement>) {
    event.preventDefault();
    if (busy) return;
    const problem = check();
    if (problem) { setError(problem); return; }
    setBusy(title); setError(""); setNotice("");
    try {
      await send();
      setNotice(`${title} saved.`);
      setOpen("");
      setAttempt(n => n + 1);
    } catch (err) {
      setError(failure(err));
      if (err instanceof ApiError && err.status === 409) setAttempt(n => n + 1);
    } finally { setBusy(""); }
  }

  const needReason = () => reason.trim() ? "" : "Enter a reason. It's kept with the reading.";
  const reportCheck = () => kind === "skates_dollies"
    ? (reportValue === "0" || reportValue === "1" ? "" : "Choose whether skates or dollies were used.")
    : decimalError(reportValue, WINCH_MAX);

  return <div className="workflow-step dispatch-measurements">
    <h3>Measurements</h3>
    {loading ? <p className="muted" role="status">Loading measurements…</p>
      : loadFailure ? <div><p className="error" role="alert">{loadFailure}</p><button type="button" className="secondary" onClick={() => setAttempt(n => n + 1)}>Try again</button></div>
      : !rows.length ? <p className="muted">Nothing recorded yet.</p>
      : <ul className="measurement-list">{rows.map(row => <li key={row.id} className={superseded.has(row.id) ? "superseded" : undefined}>
        <span>{measurementLabel(row.kind)}</span><strong>{value(row)}</strong>
        <small>{detail(row)}{superseded.has(row.id) ? " · replaced" : ""}</small>
      </li>)}</ul>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {!loading && !loadFailure && actions.length > 0 && <div className="assignment-actions">
      {actions.map(action => <button key={action.key} type="button" className="secondary" aria-expanded={open === action.key} onClick={() => start(action.key)}>{action.label}</button>)}
    </div>}

    {open === "odometer" && <form aria-label="Odometer for the driver" className="form-grid" onSubmit={event => save(event, "Odometer reading",
      () => decimalError(reading, ODOMETER_MAX) || needReason(),
      () => measurementsApi.odometerForDriver({ stage, reading: reading.trim(), reason: reason.trim() }))}>
      <label>Reading<select value={stage} onChange={event => setStage(event.target.value as OdometerStage)}>
        {missingStages.map(s => <option key={s} value={s}>{measurementLabel(STAGE_KIND[s])}</option>)}</select></label>
      <label>Odometer<input inputMode="decimal" autoComplete="off" value={reading} onChange={event => setReading(event.target.value)} /></label>
      <label className="span-two">Why you're entering it<input value={reason} maxLength={500} placeholder="For example: driver phoned it in, app was down" onChange={event => setReason(event.target.value)} /></label>
      <button className="primary" disabled={Boolean(busy)}>{busy ? "Saving…" : "Save reading"}</button>
    </form>}

    {open === "report" && <form aria-label="Driver report" className="form-grid" onSubmit={event => save(event, measurementLabel(kind),
      reportCheck,
      () => measurementsApi.relayReport({ kind, value: reportValue.trim(), report_method: method }))}>
      <label>What<select value={kind} onChange={event => { setKind(event.target.value as DriverReportKind); setReportValue(""); }}>
        {missingReports.map(k => <option key={k} value={k}>{measurementLabel(k)}</option>)}</select></label>
      {kind === "skates_dollies"
        ? <label>Used?<select value={reportValue} onChange={event => setReportValue(event.target.value)}><option value="">Choose</option><option value="1">Used</option><option value="0">Not used</option></select></label>
        : <label>Winch feet<input inputMode="decimal" autoComplete="off" value={reportValue} onChange={event => setReportValue(event.target.value)} /></label>}
      <label>How the driver told you<select value={method} onChange={event => setMethod(event.target.value as ReportMethod)}>
        {METHODS.map(m => <option key={m.key} value={m.key}>{m.label}</option>)}</select></label>
      <p className="fine-print span-two">It's recorded as the driver's report, entered by you.</p>
      <button className="primary" disabled={Boolean(busy)}>{busy ? "Saving…" : "Save report"}</button>
    </form>}

    {open === "deadhead" && <form aria-label="Deadhead miles" className="form-grid" onSubmit={event => save(event, "Deadhead miles",
      () => decimalError(miles, MILES_MAX),
      () => measurementsApi.deadhead({ miles: miles.trim(), source: "dispatcher_entered" }))}>
      <label>Miles from drop-off back toward the yard<input inputMode="decimal" autoComplete="off" value={miles} onChange={event => setMiles(event.target.value)} /></label>
      <button className="primary" disabled={Boolean(busy)}>{busy ? "Saving…" : "Save deadhead"}</button>
    </form>}

    {open === "routing" && <form aria-label="Routing estimate" className="form-grid" onSubmit={event => save(event, "Routing estimate",
      () => decimalError(miles, MILES_MAX) || (provider.trim() ? "" : "Say where the miles came from."),
      () => measurementsApi.routingEstimate({ loaded_miles: miles.trim(), provider: provider.trim() }))}>
      <label>Loaded miles<input inputMode="decimal" autoComplete="off" value={miles} onChange={event => setMiles(event.target.value)} /></label>
      <label>Where the miles came from<input value={provider} maxLength={80} placeholder="For example: Google Maps route" onChange={event => setProvider(event.target.value)} /></label>
      <p className="fine-print span-two">Kept apart from the odometer. The invoice uses it only if you pick it as the miles source.</p>
      <button className="primary" disabled={Boolean(busy)}>{busy ? "Saving…" : "Save estimate"}</button>
    </form>}

    {open === "correct" && <form aria-label="Correct odometer" className="form-grid" onSubmit={event => save(event, "Correction",
      () => decimalError(reading, ODOMETER_MAX) || needReason(),
      () => measurementsApi.correctOdometer({ stage, corrects_id: current(STAGE_KIND[stage])!.id, reading: reading.trim(), reason: reason.trim() }))}>
      <label>Reading<select value={stage} onChange={event => setStage(event.target.value as OdometerStage)}>
        {correctable.map(s => <option key={s} value={s}>{measurementLabel(STAGE_KIND[s])} (now {current(STAGE_KIND[s])!.value})</option>)}</select></label>
      <label>Corrected odometer<input inputMode="decimal" autoComplete="off" value={reading} onChange={event => setReading(event.target.value)} /></label>
      <label className="span-two">Reason for the correction<input value={reason} maxLength={500} onChange={event => setReason(event.target.value)} /></label>
      <p className="fine-print span-two">The old reading stays in the record, marked as replaced. Needs a supervisor or owner.</p>
      <button className="primary" disabled={Boolean(busy)}>{busy ? "Saving…" : "Save correction"}</button>
    </form>}
  </div>;
}
