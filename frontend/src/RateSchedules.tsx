import { FormEvent, useEffect, useMemo, useState } from "react";
import { ApiError, type RateRule, type RateSchedule, type RateSheet, type ScheduleRevision } from "./api";
import { basisPointsPercent, decimalMoney, nonNegativeDecimalError, normalizeDecimal } from "./decimal";

const label = (value: string) => value.replaceAll("_", " ");
const EDITABLE = new Set(["flat", "per_unit", "per_unit_with_included"]);
const EDIT_FIELDS = ["amount", "rate", "included_qty"] as const;
type EditField = typeof EDIT_FIELDS[number];

/** Plain-language summary of how a rule charges. Every number is shown exactly as stored. */
export function describeRule(rule: RateRule, currency: string): string {
  const money = (value?: string | null) => decimalMoney(value, currency);
  const unit = rule.quantity_key ? label(rule.quantity_key).replace(/s$/, "") : "unit";
  switch (rule.computation) {
    case "flat": return `${money(rule.amount)} flat`;
    case "per_unit": return `${money(rule.rate)} per ${unit}`;
    case "per_unit_with_included": return `${money(rule.rate)} per ${unit} after ${rule.included_qty ?? "0"} included`;
    case "graduated_tiers":
    case "volume_tier": {
      const kind = rule.computation === "volume_tier" ? "Volume tiers" : "Graduated tiers";
      const tiers = (rule.tiers ?? []).map(tier => `${money(tier.rate)} per ${unit} up to ${tier.up_to ?? "no limit"}`);
      return `${kind}: ${tiers.join("; ") || "none"}`;
    }
    case "percentage":
      return `${typeof rule.basis_points === "number" ? basisPointsPercent(rule.basis_points) : "—"} of ${(rule.targets ?? []).map(label).join(", ") || "the subtotal"}`;
    case "minimum_charge": return `Minimum charge ${money(rule.amount)}`;
    case "maximum_charge": return `Maximum charge ${money(rule.amount)}`;
    default: return label(rule.computation);
  }
}

const CONDITION_LABELS: [string, string][] = [
  ["tow_authorities", "Tow authority"],
  ["vehicle_classes", "Vehicle class"],
  ["truck_classes", "Truck class"],
  ["zones", "Zone"],
  ["time_windows", "Time window"],
  ["measurements", "Only when recorded"]
];

/**
 * Every condition in a rule's `applies_when` (the engine's AppliesWhen: an AND of dimensions,
 * where an empty list matches anything). Unknown keys are shown too, so nothing is hidden.
 */
export function ruleConditions(rule: RateRule): string[] {
  const when = (rule.applies_when ?? {}) as Record<string, unknown>;
  const list = (value: unknown) => (Array.isArray(value) ? value.map(item => label(String(item))) : []);
  const services = list(when.service_types);
  const conditions = [services.length ? `Services: ${services.join(", ")}` : "All services in this schedule"];
  const known = new Set(["service_types", ...CONDITION_LABELS.map(([key]) => key)]);
  for (const [key, name] of CONDITION_LABELS) {
    const values = list(when[key]);
    if (values.length) conditions.push(`${name}: ${values.join(key === "measurements" ? " and " : " or ")}${key === "measurements" ? " (more than 0)" : ""}`);
  }
  for (const [key, value] of Object.entries(when)) {
    if (known.has(key)) continue;
    const name = label(key).replace(/^./, first => first.toUpperCase());
    const values = list(value);
    if (values.length) conditions.push(`${name}: ${values.join(", ")}`);
    else if (value !== null && value !== undefined && !Array.isArray(value)) conditions.push(`${name}: ${String(value)}`);
  }
  return conditions;
}

/** Rule fields that differ between a draft and the published version it would replace. */
export function ruleChanges(draft: RateSchedule, published: RateSchedule | null): { id: string; field: EditField; from: string | null; to: string | null }[] {
  const before = new Map((published?.definition.rules ?? []).map(rule => [rule.id, rule]));
  const changes: { id: string; field: EditField; from: string | null; to: string | null }[] = [];
  for (const rule of draft.definition.rules ?? []) {
    const old = before.get(rule.id);
    for (const field of EDIT_FIELDS) {
      const from = old ? (old[field] ?? null) : null;
      const to = rule[field] ?? null;
      if (normalizeDecimal(from) !== normalizeDecimal(to)) changes.push({ id: rule.id, field, from, to });
    }
  }
  return changes;
}

function failure(err: unknown, action: string): { text: string; reload: boolean } {
  if (err instanceof ApiError) {
    if (err.status === 403) return { text: err.message || `Your role can't ${action}.`, reload: false };
    if (err.status === 404) return { text: "That schedule version no longer exists in this company.", reload: true };
    if (err.status === 409) return { text: `${err.message} The list has been reloaded.`, reload: true };
    if (err.status === 422) return { text: err.message, reload: false };
    if (err.status === 429) return { text: "Too many attempts. Wait a moment and try again.", reload: false };
  }
  return { text: `Couldn't ${action}. Check your connection and try again.`, reload: false };
}

/**
 * Company rate schedules: browse versions and rules, draft a one-rule revision, and publish a
 * draft with the signed-in approver's PIN. All loaders are bound to the active company by the
 * caller, which remounts this with `key={companyId}`; the server decides every permission.
 */
export function RateSchedules({ list, revise, publish, setPin, pinCode, approverLabel, sheets, draftFromSheet }: {
  list: () => Promise<RateSchedule[]>;
  /** Neutral starting points offered when the company has no schedule yet (optional). */
  sheets?: () => Promise<RateSheet[]>;
  draftFromSheet?: (name: string, effectiveFrom: string) => Promise<RateSchedule>;
  revise: (body: ScheduleRevision) => Promise<RateSchedule>;
  publish: (versionId: string, pin: string) => Promise<RateSchedule>;
  setPin: (pin: string, currentPassword: string, emailCode?: string) => Promise<void>;
  /** When the server sends mail, a PIN also needs a code emailed to the approver (optional). */
  pinCode?: { required: () => Promise<boolean>; send: () => Promise<string> };
  approverLabel: string;
}) {
  const [rows, setRows] = useState<RateSchedule[]>([]);
  const [loading, setLoading] = useState(true);
  const [loadFailure, setLoadFailure] = useState("");
  const [attempt, setAttempt] = useState(0);
  const [selectedId, setSelectedId] = useState("");
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState("");
  const [notice, setNotice] = useState("");
  // one-rule revision form
  const [editingRule, setEditingRule] = useState("");
  const [values, setValues] = useState<Record<EditField, string>>({ amount: "", rate: "", included_qty: "" });
  const [effective, setEffective] = useState("");
  const [reason, setReason] = useState("");
  // publish
  const [publishPin, setPublishPin] = useState("");
  const [confirmOlder, setConfirmOlder] = useState(false);
  // own approval PIN
  const [pinOpen, setPinOpen] = useState(false);
  const [newPin, setNewPin] = useState("");
  const [repeatPin, setRepeatPin] = useState("");
  const [password, setPassword] = useState("");
  const [codeNeeded, setCodeNeeded] = useState(false);
  const [emailCode, setEmailCode] = useState("");
  // first schedule from a starting sheet
  const [starters, setStarters] = useState<RateSheet[] | null>(null);

  useEffect(() => {
    let live = true;
    setLoading(true); setLoadFailure("");
    list()
      .then(result => { if (live) setRows(result); })
      .catch(err => {
        if (!live) return;
        setRows([]);
        setLoadFailure(err instanceof ApiError && err.status === 403 ? "Your role can't view rate schedules in this company." : "Rate schedules could not be loaded.");
      })
      .finally(() => { if (live) setLoading(false); });
    return () => { live = false; };
  }, [list, attempt]);

  useEffect(() => {
    if (loading || loadFailure || rows.length || !sheets) return;
    let live = true;
    sheets().then(result => { if (live) setStarters(result); }).catch(() => { if (live) setStarters([]); });
    return () => { live = false; };
  }, [loading, loadFailure, rows.length, sheets]);

  function startFromSheet(sheet: RateSheet) {
    if (!draftFromSheet) return;
    void run(`create a draft from ${sheet.title}`, async () => {
      const draft = await draftFromSheet(sheet.name, new Date().toISOString());
      setSelectedId(draft.id);
      setAttempt(value => value + 1);
      setNotice(`Draft created from "${sheet.title}". Review and adjust the prices, then publish it with your PIN.`);
    });
  }

  const groups = useMemo(() => {
    const byKey = new Map<string, RateSchedule[]>();
    for (const row of rows) byKey.set(row.schedule_key, [...(byKey.get(row.schedule_key) ?? []), row]);
    for (const versions of byKey.values()) versions.sort((a, b) => b.version - a.version);
    return [...byKey.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [rows]);
  const latestPublished = (key: string) => groups.find(([k]) => k === key)?.[1].find(row => row.status === "published") ?? null;

  const selected = rows.find(row => row.id === selectedId)
    ?? groups.map(([key]) => latestPublished(key)).find(Boolean)
    ?? groups[0]?.[1][0] ?? null;
  const published = selected ? latestPublished(selected.schedule_key) : null;
  const isLatestPublished = !!selected && selected.id === published?.id;
  const isDraft = selected?.status === "draft";
  const olderThanPublished = !!(isDraft && published && selected && selected.version < published.version);
  const changes = isDraft && selected ? ruleChanges(selected, published) : [];
  const now = Date.now();

  function choose(id: string) {
    setSelectedId(id); setEditingRule(""); setActionError(""); setNotice(""); setPublishPin(""); setConfirmOlder(false);
  }

  function startEdit(rule: RateRule) {
    setEditingRule(rule.id); setActionError(""); setNotice("");
    setValues({ amount: rule.amount ?? "", rate: rule.rate ?? "", included_qty: rule.included_qty ?? "" });
    setEffective(""); setReason("");
  }

  async function run(action: string, work: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setActionError(""); setNotice("");
    try { await work(); }
    catch (err) {
      const result = failure(err, action);
      setActionError(result.text);
      if (result.reload) setAttempt(value => value + 1);
    }
    finally { setBusy(false); }
  }

  function submitRevision(event: FormEvent<HTMLFormElement>, rule: RateRule) {
    event.preventDefault();
    if (!selected) return;
    const fields: EditField[] = rule.computation === "flat" ? ["amount"] : rule.computation === "per_unit" ? ["rate"] : ["rate", "included_qty"];
    const body: ScheduleRevision = { schedule_key: selected.schedule_key, rule_id: rule.id, effective_from: "", reason: reason.trim() };
    for (const field of fields) {
      const raw = values[field].trim();
      const problem = nonNegativeDecimalError(raw);
      if (problem) { setActionError(`${label(field)}: ${problem}`); return; }
      if (normalizeDecimal(raw) !== normalizeDecimal(rule[field] ?? null)) body[field] = raw;
    }
    if (!fields.some(field => body[field] !== undefined)) { setActionError("Change at least one value first."); return; }
    const when = effective ? new Date(effective) : null;
    if (!when || Number.isNaN(when.getTime())) { setActionError("Choose when the new price takes effect."); return; }
    if (!body.reason) { setActionError("Give a reason for the change (it is kept in the audit log)."); return; }
    body.effective_from = when.toISOString();
    void run("draft this change", async () => {
      const draft = await revise(body);
      setEditingRule("");
      setSelectedId(draft.id);
      setNotice(`Draft v${draft.version} created. Review it below, then publish it with your PIN.`);
      setAttempt(value => value + 1);
    });
  }

  function submitPublish(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!selected) return;
    if (!/^\d{6}$/.test(publishPin)) { setActionError("Enter your 6-digit approval PIN."); return; }
    if (olderThanPublished && !confirmOlder) { setActionError("Confirm that you want to publish an older draft."); return; }
    const pin = publishPin;
    void run("publish this schedule", async () => {
      const row = await publish(selected.id, pin);
      setPublishPin(""); setConfirmOlder(false);
      setNotice(`${row.schedule_key} v${row.version} is published.`);
      setAttempt(value => value + 1);
    }).finally(() => setPublishPin(""));
  }

  function submitPin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!/^\d{6}$/.test(newPin)) { setActionError("Your approval PIN must be exactly 6 digits."); return; }
    if (newPin !== repeatPin) { setActionError("The two PINs don't match."); return; }
    if (!password) { setActionError("Enter your account password to set a PIN."); return; }
    if (codeNeeded && !/^\d{8}$/.test(emailCode.replace(/\s/g, ""))) { setActionError("Enter the 8-digit code from your email."); return; }
    const [pin, pass, code] = [newPin, password, codeNeeded ? emailCode.replace(/\s/g, "") : undefined];
    void run("save your approval PIN", async () => {
      await (code ? setPin(pin, pass, code) : setPin(pin, pass));
      setPinOpen(false);
      setNotice("Your approval PIN is saved.");
    }).finally(() => { setNewPin(""); setRepeatPin(""); setPassword(""); setEmailCode(""); });
  }

  function openPinForm() {
    setPinOpen(open => !open); setActionError("");
    if (pinCode) pinCode.required().then(setCodeNeeded).catch(() => setCodeNeeded(false));
  }

  function sendCode() {
    if (!pinCode) return;
    void run("email you a PIN code", async () => { setNotice(await pinCode.send()); });
  }

  return <section className="panel rate-schedules">
    <div className="section-title"><div><p className="eyebrow">PRICING</p><h2>Rate schedules</h2><p className="muted">Published versions never change. A price change is drafted as a new version and takes effect, from its effective date, only after it is published with approval. The latest published version is not in use until its effective date.</p></div>
      <button type="button" className="secondary" onClick={openPinForm}>{pinOpen ? "Close" : "Set my approval PIN"}</button></div>
    {pinOpen && <form className="pin-form" onSubmit={submitPin} aria-label="Set approval PIN">
      <label>New 6-digit PIN<input type="password" inputMode="numeric" autoComplete="off" maxLength={6} value={newPin} onChange={event => setNewPin(event.target.value)} /></label>
      <label>Repeat PIN<input type="password" inputMode="numeric" autoComplete="off" maxLength={6} value={repeatPin} onChange={event => setRepeatPin(event.target.value)} /></label>
      <label>Account password<input type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
      {codeNeeded && <>
        <button type="button" className="secondary" disabled={busy} onClick={sendCode}>Email me a code</button>
        <label>Code from your email<input inputMode="numeric" autoComplete="one-time-code" maxLength={9} value={emailCode} onChange={event => setEmailCode(event.target.value)} /></label>
      </>}
      <button className="primary" disabled={busy}>{busy ? "Saving…" : "Save PIN"}</button>
    </form>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {actionError && <p className="error" role="alert">{actionError}</p>}
    {loading ? <p className="muted" role="status">Loading rate schedules…</p>
      : loadFailure ? <div><p className="error" role="alert">{loadFailure}</p><button type="button" className="secondary" onClick={() => setAttempt(value => value + 1)}>Try again</button></div>
      : !rows.length ? <div className="empty-state">
        <p className="muted">This company has no rate schedules yet, so quotes can't be calculated (they fail closed until a schedule is published).</p>
        {draftFromSheet && starters === null && sheets && <p className="muted" role="status">Loading starting points…</p>}
        {draftFromSheet && starters && starters.length > 0 && <div className="sheet-starters"><h3>Start from a sample</h3>
          {starters.map(sheet => <article key={sheet.name} className="panel sheet-starter">
            <h4>{sheet.title}</h4><p className="muted">Services: {sheet.service_types.map(label).join(", ")}</p>
            {sheet.notes && <p className="fine-print">{sheet.notes}</p>}
            <button type="button" className="primary" disabled={busy} onClick={() => startFromSheet(sheet)}>Create a draft from this sample</button>
          </article>)}</div>}
        {(!draftFromSheet || (starters && !starters.length)) && <p className="muted">Ask the platform administrator to set up your first schedule.</p>}
      </div>
      : <div className="schedule-layout">
        <nav className="schedule-versions" aria-label="Schedule versions">
          {groups.map(([key, versions]) => <div key={key}><h3>{key}</h3><ul>
            {versions.map(row => <li key={row.id}><button type="button" aria-pressed={row.id === selected?.id} className={row.id === selected?.id ? "version-row active" : "version-row"} onClick={() => choose(row.id)}>
              <span>v{row.version}</span>
              <span className={`status-chip schedule-${row.status}`}>{row.id === latestPublished(key)?.id ? "latest published" : row.status}</span>
              <small>effective {new Date(row.effective_from).toLocaleDateString()}{row.status === "published" && Date.parse(row.effective_from) > now ? " · not in effect yet" : ""}</small>
            </button></li>)}
          </ul></div>)}
        </nav>
        {selected && <div className="schedule-detail">
          <h3>{selected.schedule_key} · v{selected.version} <span className={`status-chip schedule-${selected.status}`}>{selected.status}</span></h3>
          <p className="muted">Services: {selected.service_types.map(label).join(", ")} · <strong>Effective {new Date(selected.effective_from).toLocaleString()}</strong>{selected.status === "published" && Date.parse(selected.effective_from) > now ? " (not in effect yet)" : ""} · {selected.published_at ? `Published ${new Date(selected.published_at).toLocaleString()}` : "Not published"}</p>
          {isDraft && <div className="draft-review">
            <h4>Changes from the latest published version{published ? ` (v${published.version})` : ""}</h4>
            {changes.length ? <ul>{changes.map(change => <li key={`${change.id}-${change.field}`}><code>{change.id}</code> {label(change.field)}: {change.from ?? "—"} → <strong>{change.to ?? "—"}</strong></li>)}</ul> : <p className="muted">No price changes from the latest published version.</p>}
            {olderThanPublished && <p className="error">This draft is older than the latest published v{published?.version}. Publishing it would make this draft the latest published version, replacing those newer prices from this draft's effective date.</p>}
            <form className="publish-form" onSubmit={submitPublish} aria-label="Publish draft">
              <p className="fine-print">Approving as {approverLabel}. The server checks your approval permission and PIN; a wrong PIN counts toward a lockout.</p>
              {olderThanPublished && <label className="check-row"><input type="checkbox" checked={confirmOlder} onChange={event => setConfirmOlder(event.target.checked)} /> I understand this replaces newer published prices.</label>}
              <label>Your approval PIN<input type="password" inputMode="numeric" autoComplete="off" maxLength={6} value={publishPin} onChange={event => setPublishPin(event.target.value)} /></label>
              <button className="primary" disabled={busy}>{busy ? "Publishing…" : `Publish v${selected.version}`}</button>
            </form>
          </div>}
          <table className="rules-table">
            <thead><tr><th>Charge</th><th>How it's charged</th><th>Applies when</th>{isLatestPublished && <th><span className="sr-only">Actions</span></th>}</tr></thead>
            <tbody>{(selected.definition.rules ?? []).map(rule => {
              return <tr key={rule.id}>
                <td><strong>{rule.description || label(rule.id)}</strong><br /><code>{rule.id}</code>{rule.mode && rule.mode !== "charge" ? <span className="muted"> · {label(rule.mode)}</span> : null}</td>
                <td>{describeRule(rule, selected.currency)}</td>
                <td><ul className="rule-conditions">{ruleConditions(rule).map(text => <li key={text}>{text}</li>)}</ul></td>
                {isLatestPublished && <td>{EDITABLE.has(rule.computation) && <button type="button" className="text-button" onClick={() => startEdit(rule)}>Change price</button>}</td>}
              </tr>;
            })}</tbody>
          </table>
          {isLatestPublished && editingRule && (() => {
            const rule = (selected.definition.rules ?? []).find(item => item.id === editingRule);
            if (!rule) return null;
            const fields: EditField[] = rule.computation === "flat" ? ["amount"] : rule.computation === "per_unit" ? ["rate"] : ["rate", "included_qty"];
            return <form className="revision-form" onSubmit={event => submitRevision(event, rule)} aria-label={`Change ${rule.id}`}>
              <h4>Change {rule.description || rule.id}</h4>
              <p className="fine-print">This drafts v{Math.max(...rows.filter(row => row.schedule_key === selected.schedule_key).map(row => row.version)) + 1} from the latest published v{selected.version} with only this change. Nothing changes until it is published, and then only from its effective date.</p>
              <div className="form-grid">
                {fields.map(field => <label key={field}>{field === "amount" ? `New amount (${selected.currency})` : field === "rate" ? `New rate (${selected.currency} per unit)` : "Included quantity"}<input inputMode="decimal" autoComplete="off" value={values[field]} onChange={event => setValues(current => ({ ...current, [field]: event.target.value }))} /></label>)}
                <label>Takes effect<input type="datetime-local" value={effective} onChange={event => setEffective(event.target.value)} /></label>
                <label className="span-two">Reason<input maxLength={500} value={reason} onChange={event => setReason(event.target.value)} placeholder="Why the price is changing" /></label>
              </div>
              <div className="assignment-actions"><button className="primary" disabled={busy}>{busy ? "Drafting…" : "Create draft"}</button><button type="button" className="secondary" onClick={() => setEditingRule("")}>Cancel</button></div>
            </form>;
          })()}
        </div>}
      </div>}
  </section>;
}
