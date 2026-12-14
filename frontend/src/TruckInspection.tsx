import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, type ChecklistItem, type InspectableTruck, type InspectionInput, type InspectionResult } from "./api";

export type InspectionApi = {
  setup: () => Promise<{ checklist: ChecklistItem[]; trucks: InspectableTruck[] }>;
  submit: (truckId: string, body: InspectionInput) => Promise<InspectionResult>;
};

type Answer = { ok: boolean | null; note: string; unsafe: boolean };

function loadMessage(err: unknown): string {
  if (err instanceof ApiError && err.status === 403) return "";
  return "The truck list could not be loaded. Try again.";
}

function submitMessage(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't inspect trucks.";
    if (err.status === 404) return "That truck is no longer in this company.";
    if (err.status === 422 || err.status === 429) return err.message;
  }
  return "The inspection didn't send. Check your connection and send it again.";
}

/** Whole miles 0 to 9,999,999, or blank. */
export function parseOdometer(value: string): { value: number | null; error: string } {
  const text = value.trim().replaceAll(",", "");
  if (!text) return { value: null, error: "" };
  if (!/^\d{1,7}$/.test(text)) return { value: null, error: "Enter the odometer as whole miles." };
  return { value: Number(text), error: "" };
}

/**
 * A driver's walk-around for one truck. Every item is answered Pass or Problem; a problem
 * needs a note, and "unsafe to drive" takes the truck out of service at once (server rule).
 * Hidden entirely for members who are neither drivers nor fleet managers (the setup call 403s).
 */
export function TruckInspection({ api }: { api: InspectionApi }) {
  const [checklist, setChecklist] = useState<ChecklistItem[]>([]);
  const [trucks, setTrucks] = useState<InspectableTruck[]>([]);
  const [state, setState] = useState<"loading" | "hidden" | "failed" | "ready">("loading");
  const [loadError, setLoadError] = useState("");
  const [open, setOpen] = useState(false);
  const [truckId, setTruckId] = useState("");
  const [kind, setKind] = useState<InspectionInput["kind"]>("pre_trip");
  const [odometer, setOdometer] = useState("");
  const [notes, setNotes] = useState("");
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const load = useCallback(async () => {
    setState("loading");
    try {
      const data = await api.setup();
      setChecklist(data.checklist); setTrucks(data.trucks); setState("ready");
    } catch (err) {
      const text = loadMessage(err);
      setLoadError(text); setState(text ? "failed" : "hidden");
    }
  }, [api]);

  useEffect(() => { void load(); }, [load]);

  function reset() {
    setTruckId(""); setKind("pre_trip"); setOdometer(""); setNotes(""); setAnswers({}); setError("");
  }

  function answer(item: string, patch: Partial<Answer>) {
    setAnswers(current => ({ ...current, [item]: { ...(current[item] ?? { ok: null, note: "", unsafe: false }), ...patch } }));
  }

  const unanswered = checklist.filter(item => typeof answers[item.item]?.ok !== "boolean");
  const missingNotes = checklist.filter(item => answers[item.item]?.ok === false && !answers[item.item].note.trim());
  const reading = parseOdometer(odometer);
  const problem = !truckId ? "Choose the truck."
    : unanswered.length ? `Answer every item (${unanswered.length} left).`
    : missingNotes.length ? `Describe the problem with ${missingNotes[0].label.toLowerCase()}.`
    : reading.error;
  const unsafeCount = checklist.filter(item => answers[item.item]?.ok === false && answers[item.item].unsafe).length;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || problem) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const unit = trucks.find(item => item.id === truckId)?.unit_number ?? "";
      const result = await api.submit(truckId, {
        kind,
        odometer: reading.value,
        notes: notes.trim() || null,
        items: checklist.map(item => {
          const a = answers[item.item];
          return a.ok ? { item: item.item, ok: true }
            : { item: item.item, ok: false, note: a.note.trim(), severity: a.unsafe ? "out_of_service" : "minor" };
        })
      });
      setNotice(result.truck_status === "out_of_service"
        ? `Inspection sent. Unit ${unit} is out of service until the problem is fixed. Tell dispatch.`
        : result.defects
          ? `Inspection sent with ${result.defects} problem${result.defects === 1 ? "" : "s"} noted. Unit ${unit} stays in service.`
          : `Inspection sent. Unit ${unit} passed.`);
      reset(); setOpen(false);
      void load();
    } catch (err) {
      setError(submitMessage(err));
    } finally {
      setBusy(false);
    }
  }

  if (state === "hidden") return null;
  if (state === "loading") return null;

  return <section className="panel truck-inspection">
    <div className="section-title"><div><p className="eyebrow">TRUCK</p><h2>Inspection</h2></div>
      {state === "ready" && <button type="button" className="secondary" onClick={() => { setOpen(value => !value); reset(); setNotice(""); }}>{open ? "Cancel" : "Inspect a truck"}</button>}</div>
    {state === "failed" && <div><p className="error" role="alert">{loadError}</p><button type="button" className="secondary" onClick={() => void load()}>Try again</button></div>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {open && <form onSubmit={submit} aria-label="Truck inspection">
      <label>Truck<select value={truckId} onChange={event => setTruckId(event.target.value)}>
        <option value="">Choose a truck</option>
        {trucks.map(item => <option key={item.id} value={item.id}>
          Unit {item.unit_number}{item.status === "out_of_service" ? " (out of service)" : ""}{item.open_defects ? `, ${item.open_defects} open problem${item.open_defects === 1 ? "" : "s"}` : ""}
        </option>)}
      </select></label>
      <label>When<select value={kind} onChange={event => setKind(event.target.value as InspectionInput["kind"])}>
        <option value="pre_trip">Before the shift</option><option value="post_trip">After the shift</option>
      </select></label>
      <label>Odometer (optional)<input inputMode="numeric" value={odometer} onChange={event => setOdometer(event.target.value)} /></label>
      <ol className="checklist">
        {checklist.map(item => {
          const a = answers[item.item];
          return <li key={item.item}>
            <span className="checklist-label">{item.label}</span>
            <span className="checklist-choice" role="group" aria-label={item.label}>
              <button type="button" className={a?.ok === true ? "choice selected" : "choice"} aria-pressed={a?.ok === true} onClick={() => answer(item.item, { ok: true })}>Pass</button>
              <button type="button" className={a?.ok === false ? "choice selected problem" : "choice"} aria-pressed={a?.ok === false} onClick={() => answer(item.item, { ok: false })}>Problem</button>
            </span>
            {a?.ok === false && <div className="checklist-problem">
              <label>What's wrong with {item.label.toLowerCase()}<input value={a.note} maxLength={1000} onChange={event => answer(item.item, { note: event.target.value })} /></label>
              <label className="check-row"><input type="checkbox" checked={a.unsafe} onChange={event => answer(item.item, { unsafe: event.target.checked })} />Unsafe to drive</label>
            </div>}
          </li>;
        })}
      </ol>
      <label>Other notes (optional)<input value={notes} maxLength={1000} onChange={event => setNotes(event.target.value)} /></label>
      {unsafeCount > 0 && <p className="fine-print warning-note">Sending this takes the truck out of service until a manager marks the problem fixed.</p>}
      {problem && <p className="muted">{problem}</p>}
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary full touch-button" disabled={busy || Boolean(problem)}>{busy ? "Sending…" : "Send inspection"}</button>
    </form>}
  </section>;
}
