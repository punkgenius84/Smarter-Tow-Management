import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type Job, type JobNotices, type JobParty, type NoticeEventInput, type NoticeInput, type NoticeRow } from "./api";
import { newKey } from "./Payments";

export type NoticesApi = {
  load: (jobId: string) => Promise<JobNotices>;
  parties: (jobId: string) => Promise<JobParty[]>;
  prepare: (jobId: string, body: NoticeInput) => Promise<JobNotices>;
  record: (noticeId: string, body: NoticeEventInput) => Promise<JobNotices>;
};

export const NOTICE_METHODS: Record<string, string> = {
  certified_mail: "Certified mail", first_class_mail: "First-class mail", hand_delivered: "Hand delivered", other: "Other"
};
const KINDS: Record<string, string> = { notice: "Notice", letter: "Letter" };
const STATUS: Record<string, string> = {
  prepared: "Prepared, not mailed", mailed: "Mailed", delivered: "Delivered", returned: "Came back", cancelled: "Cancelled"
};
const EVENT_LABELS: Record<string, string> = {
  mailed: "Mailed", delivered: "Delivered", returned: "Came back (returned)", cancelled: "Cancelled", note: "Note"
};
const ROLE_LABELS: Record<string, string> = { owner: "owner", lienholder: "lienholder", insurer: "insurer", other: "other party" };
const ENDED = ["delivered", "returned", "cancelled"];
const day = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString();

/** Which events make sense next, so staff can't pick an impossible one. */
export function nextEvents(status: NoticeRow["status"]): string[] {
  if (status === "prepared") return ["mailed", "cancelled", "note"];
  if (status === "mailed") return ["delivered", "returned", "note"];
  return ["note"];
}

function problem(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "Your role can't do this. Ask an owner or dispatcher.";
    if ([404, 409, 422, 429].includes(err.status)) return err.message;
  }
  return fallback;
}

function address(n: NoticeRow): string {
  const r = n.recipient;
  return [r.address_line1, r.address_line2, `${r.city}, ${r.state} ${r.postal_code}`].filter(Boolean).join(", ");
}

const EMPTY_FORM = { party_id: "", kind: "notice", method: "certified_mail", subject: "", reference: "" };
const EMPTY_EVENT = { kind: "", happened_on: "", tracking_number: "", note: "" };

function NoticeItem({ notice, canManage, busy, onRecord }: {
  notice: NoticeRow; canManage: boolean; busy: boolean; onRecord: (n: NoticeRow, body: typeof EMPTY_EVENT) => Promise<boolean>;
}) {
  const options = nextEvents(notice.status);
  const [form, setForm] = useState({ ...EMPTY_EVENT, kind: options[0] });
  const dated = ["mailed", "delivered", "returned"].includes(form.kind);
  const needsNote = ["returned", "cancelled", "note"].includes(form.kind);
  const ready = !busy && (!dated || form.happened_on) && (!needsNote || form.note.trim());
  const label = `${KINDS[notice.kind]} to ${notice.recipient.name}`;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    if (await onRecord(notice, form)) setForm({ ...EMPTY_EVENT, kind: nextEvents(notice.status)[0] });
  }

  return <li className={`notice-item notice-${notice.status}`}>
    <div className="notice-head">
      <strong>{label}</strong>
      <span className={`pill notice-${notice.status}`}>{STATUS[notice.status]}</span>
    </div>
    <span>{notice.subject}{notice.reference ? ` · ${notice.reference}` : ""}</span>
    <span className="fine-print">{NOTICE_METHODS[notice.method] ?? notice.method} · {ROLE_LABELS[notice.recipient.role] ?? notice.recipient.role} · {address(notice)}</span>
    {notice.mailed_on && <span className="fine-print">Mailed {day(notice.mailed_on)}{notice.tracking_number ? ` · tracking ${notice.tracking_number}` : ""}</span>}
    {notice.events.length > 0 && <ul className="notice-events">
      {notice.events.map(e => <li key={e.id}>
        {EVENT_LABELS[e.kind] ?? e.kind}{e.happened_on ? ` ${day(e.happened_on)}` : ""}{e.note ? `: ${e.note}` : ""}
        <span className="fine-print"> · by {e.recorded_by}</span>
      </li>)}
    </ul>}
    {canManage && <form className="form-grid" onSubmit={submit}>
      <label>What happened<select aria-label={`What happened to the ${label.toLowerCase()}`} value={form.kind} onChange={event => setForm({ ...form, kind: event.target.value })}>
        {options.map(kind => <option key={kind} value={kind}>{EVENT_LABELS[kind]}</option>)}</select></label>
      {dated && <label>Date<input type="date" value={form.happened_on} onChange={event => setForm({ ...form, happened_on: event.target.value })} /></label>}
      {form.kind === "mailed" && <label>Tracking number (optional)<input value={form.tracking_number} maxLength={40} onChange={event => setForm({ ...form, tracking_number: event.target.value })} /></label>}
      <label className="span-two">{form.kind === "returned" ? "Why it came back" : form.kind === "cancelled" ? "Why it was cancelled" : form.kind === "note" ? "Note" : "Note (optional)"}
        <input value={form.note} maxLength={1000} onChange={event => setForm({ ...form, note: event.target.value })} /></label>
      <button className="secondary" disabled={!ready}>{busy ? "Saving…" : "Save"}</button>
    </form>}
  </li>;
}

/** Notices and letters to the parties on a job: who, how it went, and what happened. */
export function JobNoticesPanel({ job, api }: { job: Job; api: NoticesApi }) {
  const [data, setData] = useState<JobNotices | null>(null);
  const [parties, setParties] = useState<JobParty[]>([]);
  const [hidden, setHidden] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [form, setForm] = useState(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState("");
  // One key per distinct request, kept until it succeeds, so a retry never records twice.
  const keys = useRef(new Map<string, string>());

  const reload = useCallback(() => {
    setLoadError("");
    api.load(job.id).then(result => {
      setData(result);
      if (result.can_manage) api.parties(job.id).then(setParties).catch(() => setParties([]));
    }).catch(err => {
      if (err instanceof ApiError && err.status === 403) setHidden(true);
      else setLoadError("Notices could not be loaded.");
    });
  }, [api, job.id]);
  useEffect(() => { reload(); }, [reload]);

  function keyFor(requestId: string, kind: string): string {
    const key = keys.current.get(requestId) ?? newKey(kind);
    keys.current.set(requestId, key);
    return key;
  }

  async function prepare(event: FormEvent) {
    event.preventDefault();
    if (busy || !form.party_id || !form.subject.trim()) return;
    const body = { party_id: form.party_id, kind: form.kind, method: form.method, subject: form.subject.trim(), reference: form.reference.trim() || null };
    const requestId = JSON.stringify(["notice", job.id, body]);
    setBusy(true); setError(""); setSaved("");
    try {
      const next = await api.prepare(job.id, { ...body, idempotency_key: keyFor(requestId, "notice") });
      keys.current.delete(requestId);
      setData(next); setForm(EMPTY_FORM); setSaved(`${KINDS[body.kind]} recorded.`);
    } catch (err) {
      setError(problem(err, "That wasn't saved. Check your connection and try again; it won't be recorded twice."));
    } finally {
      setBusy(false);
    }
  }

  async function record(notice: NoticeRow, values: typeof EMPTY_EVENT): Promise<boolean> {
    const body = {
      kind: values.kind, happened_on: values.happened_on || null,
      tracking_number: values.kind === "mailed" ? values.tracking_number.trim() || null : null, note: values.note.trim() || null
    };
    const requestId = JSON.stringify(["notice-event", notice.id, body]);
    setBusy(true); setError(""); setSaved("");
    try {
      const next = await api.record(notice.id, { ...body, idempotency_key: keyFor(requestId, "noticeevent") });
      keys.current.delete(requestId);
      setData(next); setSaved("Saved.");
      return true;
    } catch (err) {
      setError(problem(err, "That wasn't saved. Try again; it won't be recorded twice."));
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (hidden) return null;
  if (!data) return <div className="workflow-step"><h3>Notices and letters</h3>{loadError ? <p className="error" role="alert">{loadError}</p> : <p className="muted" role="status">Loading notices…</p>}</div>;
  const mailable = parties.filter(p => p.has_mailing_address);
  const open = data.notices.filter(n => !ENDED.includes(n.status)).length;

  return <div className="workflow-step notices"><h3>Notices and letters</h3>
    {data.notices.length > 0 && <p className="fine-print">{data.notices.length} recorded, {open} still open.</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {saved && <p className="notice" role="status">{saved}</p>}
    {data.notices.length > 0 ? <ul className="notice-list">
      {data.notices.map(n => <NoticeItem key={`${n.id}:${n.status}:${n.events.length}`} notice={n} canManage={data.can_manage} busy={busy} onRecord={record} />)}
    </ul> : <p className="muted">No notices or letters recorded for this job.</p>}
    {data.can_manage && (mailable.length === 0
      ? <p className="fine-print">To record a notice, first add the owner, lienholder or insurer with a mailing address under Impound.</p>
      : <form className="form-grid" onSubmit={prepare}>
        <label>Send to<select value={form.party_id} onChange={event => setForm({ ...form, party_id: event.target.value })}>
          <option value="">Choose a party</option>
          {mailable.map(p => <option key={p.id} value={p.id}>{p.name} ({ROLE_LABELS[p.role] ?? p.role}) · {p.city}, {p.state}</option>)}</select></label>
        <label>Type<select value={form.kind} onChange={event => setForm({ ...form, kind: event.target.value })}>
          {Object.entries(KINDS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
        <label>How it's sent<select value={form.method} onChange={event => setForm({ ...form, method: event.target.value })}>
          {Object.entries(NOTICE_METHODS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></label>
        <label>Subject<input value={form.subject} maxLength={160} placeholder="Vehicle towed and stored" onChange={event => setForm({ ...form, subject: event.target.value })} /></label>
        <label className="span-two">Your reference (optional)<input value={form.reference} maxLength={80} placeholder="Which letter or form you used" onChange={event => setForm({ ...form, reference: event.target.value })} /></label>
        <button className="primary" disabled={busy || !form.party_id || !form.subject.trim()}>{busy ? "Saving…" : "Record notice"}</button>
      </form>)}
    <p className="fine-print">This keeps a record of notices and letters and what happened to them. It doesn't write, mail or time them; letter wording and legal deadlines come later, from checked sources.</p>
  </div>;
}
