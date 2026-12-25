import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type WebIntake, type WebRequest } from "./api";
import { displayPhone } from "./PrintDocument";

export const WEB_REQUEST_POLL_MS = 30_000;
/** Services the New call form offers today (the rest have no rate sheet yet). */
const OFFERED_SERVICES = new Set(["tow", "jump_start", "lockout", "tire_change"]);
export type WebRequestQueue = "dispatch" | "quote";
export const DISMISS_REASONS: Record<WebRequestQueue, string[]> = {
  dispatch: ["Spam or fake", "Duplicate", "Couldn't reach them", "Customer cancelled", "Out of our area"],
  quote: ["Called back with a quote", "Booked a shop visit", "Couldn't reach them", "Spam or fake", "Duplicate"]
};
const QUEUE_TEXT: Record<WebRequestQueue, { eyebrow: string; title: string; hint: string; close: string }> = {
  dispatch: {
    eyebrow: "FROM YOUR WEBSITE", title: "Web tow requests", close: "Dismiss",
    hint: "Not dispatched. Call the customer to confirm the location and price, then take it as a call."
  },
  quote: {
    eyebrow: "SHOP CALLBACKS", title: "Quote callbacks", close: "Done",
    hint: "Auto repair and \"just pricing it\" requests from your website. Call them back with a quote. If one needs a truck after all, take it as a call."
  }
};

export type WebRequestsApi = {
  list: (queue: WebRequestQueue) => Promise<WebRequest[]>;
  dismiss: (id: string, reason: string) => Promise<WebRequest>;
};

export type WebRequestPrefill = {
  name: string; phone: string; email: string; pickup: string; destination: string;
  serviceType: string; pickupNotes: string; pickupLat: string | null; pickupLng: string | null;
};

const LEAD_LABELS: Record<WebRequest["lead"], string | null> = {
  service: null, quote: "Price check only", shop: "Shop lead, not a tow"
};

/** What the New call form starts with when a dispatcher takes a website request. */
export function webRequestPrefill(request: WebRequest): WebRequestPrefill {
  const notes = [
    `Website request${request.service_label ? `: ${request.service_label}` : ""}.`,
    request.vehicle ? `Vehicle: ${request.vehicle}.` : "",
    request.when_needed ? `When: ${request.when_needed}.` : "",
    request.problem ? `What happened: ${request.problem}` : ""
  ].filter(Boolean).join("\n");
  return {
    name: request.customer_name,
    phone: displayPhone(request.phone),
    email: request.email ?? "",
    pickup: request.pickup_address,
    destination: request.destination_address ?? "",
    serviceType: request.service && OFFERED_SERVICES.has(request.service) ? request.service : "",
    pickupNotes: notes.slice(0, 2000),
    pickupLat: request.pickup_lat,
    pickupLng: request.pickup_lng
  };
}

function beep() {
  try {
    const Ctx = window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    const tone = ctx.createOscillator();
    const gain = ctx.createGain();
    tone.frequency.value = 880; gain.gain.value = 0.15;
    tone.connect(gain); gain.connect(ctx.destination);
    tone.start(); tone.stop(ctx.currentTime + 0.4);
    tone.onended = () => { void ctx.close(); };
  } catch { /* sound is a nice-to-have */ }
}

function notify(count: number) {
  try {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    new Notification(count === 1 ? "New website tow request" : `${count} new website tow requests`, {
      body: "Open Smarter Tow to call the customer back.", tag: "stm-web-requests"
    });
  } catch { /* some browsers only allow notifications from a service worker */ }
}

/** The dispatch board's queue of website requests. Polls, and beeps when a new one lands. */
export function WebRequestsPanel({ api, onTake, queue = "dispatch", refreshKey = 0 }: {
  api: WebRequestsApi;
  onTake: (request: WebRequest) => void;
  queue?: WebRequestQueue;
  refreshKey?: number;
}) {
  const text = QUEUE_TEXT[queue];
  const reasons = DISMISS_REASONS[queue];
  const [requests, setRequests] = useState<WebRequest[] | null>(null);
  const [error, setError] = useState("");
  const [dismissing, setDismissing] = useState("");
  const [reason, setReason] = useState(DISMISS_REASONS[queue][0]);
  const [busy, setBusy] = useState(false);
  const [canNotify, setCanNotify] = useState(() => typeof Notification !== "undefined" && Notification.permission === "default");
  const seen = useRef<Set<string> | null>(null);

  const load = useCallback(async () => {
    try {
      const rows = await api.list(queue);
      const ids = new Set(rows.map(row => row.id));
      if (seen.current) {
        const fresh = rows.filter(row => !seen.current?.has(row.id)).length;
        // Only "come get my car" requests are urgent enough to beep.
        if (fresh > 0 && queue === "dispatch") { beep(); notify(fresh); }
      }
      seen.current = ids;
      setRequests(rows); setError("");
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) { setRequests([]); return; }
      setError("Website requests couldn't be loaded. Retrying shortly.");
    }
  }, [api, queue]);

  useEffect(() => {
    void load();
    const timer = window.setInterval(() => { void load(); }, WEB_REQUEST_POLL_MS);
    return () => window.clearInterval(timer);
  }, [load, refreshKey]);

  async function dismiss(event: FormEvent<HTMLFormElement>, id: string) {
    event.preventDefault();
    setBusy(true);
    try {
      await api.dismiss(id, reason);
      setDismissing(""); await load();
    } catch (err) { setError(err instanceof Error ? err.message : "Couldn't dismiss it."); await load(); }
    finally { setBusy(false); }
  }

  if (!requests?.length && !error) return null;
  return <section className={`panel web-requests web-requests-${queue}`} aria-label={text.title}>
    <div className="section-title"><div><p className="eyebrow">{text.eyebrow}</p>
      <h2>{text.title} <span className="tab-count">{requests?.length ?? 0}</span></h2>
      <p className="muted">{text.hint}</p></div>
      {canNotify && queue === "dispatch" && <button type="button" className="quiet-button" onClick={() => { void Notification.requestPermission().then(() => setCanNotify(false)); }}>Turn on pop-up alerts</button>}
    </div>
    {error && <p className="error" role="alert">{error}</p>}
    <ul className="web-request-list">{(requests ?? []).map(request => {
      const lead = LEAD_LABELS[request.lead];
      return <li key={request.id} className="web-request">
        <div className="job-card-top">
          <strong>{request.customer_name}</strong>
          {lead && <span className="paper-badge">{lead}</span>}
          <time className="muted" dateTime={request.received_at}>{new Date(request.received_at).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" })}</time>
        </div>
        <p><a href={`tel:${request.phone}`}>{displayPhone(request.phone)}</a>{request.email ? <> · <span className="no-caps">{request.email}</span></> : null}</p>
        <p className="no-caps"><strong>Pickup:</strong> {request.pickup_address}{request.pickup_lat ? <span className="muted"> (GPS pin from their phone)</span> : null}</p>
        {request.destination_address && <p className="no-caps"><strong>Drop-off:</strong> {request.destination_address}</p>}
        <p className="muted">{[request.service_label, request.vehicle, request.when_needed].filter(Boolean).join(" · ") || "No service picked"}</p>
        {request.problem && <p className="no-caps web-request-problem">{request.problem}</p>}
        {dismissing === request.id ? <form className="inline-form" onSubmit={event => dismiss(event, request.id)} aria-label={`Close request from ${request.customer_name}`}>
          <label>Reason<select value={reason} onChange={event => setReason(event.target.value)}>{reasons.map(item => <option key={item}>{item}</option>)}</select></label>
          <button className="secondary" disabled={busy}>{text.close}</button>
          <button type="button" className="quiet-button" onClick={() => setDismissing("")}>Keep it</button>
        </form> : <div className="header-actions">
          <button type="button" className="primary" onClick={() => onTake(request)}>Take as call</button>
          <button type="button" className="quiet-button" onClick={() => { setDismissing(request.id); setReason(reasons[0]); }}>{text.close}</button>
        </div>}
      </li>;
    })}</ul>
  </section>;
}

export type WebIntakeApi = {
  load: () => Promise<WebIntake>;
  createKey: () => Promise<WebIntake & { key: string }>;
  removeKey: () => Promise<WebIntake>;
  setAlertEmail: (email: string | null) => Promise<WebIntake>;
};

/** Owner settings: the website form's key and the email that hears about each request. */
export function WebIntakeSettings({ api }: { api: WebIntakeApi }) {
  const [settings, setSettings] = useState<WebIntake | null>(null);
  const [ownerOnly, setOwnerOnly] = useState(false);
  const [newKey, setNewKey] = useState("");
  const [confirmReplace, setConfirmReplace] = useState(false);
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  useEffect(() => {
    let live = true;
    api.load().then(value => { if (live) { setSettings(value); setEmail(value.alert_email ?? ""); } })
      .catch(err => { if (live) { if (err instanceof ApiError && err.status === 403) setOwnerOnly(true); else setError("Website form settings couldn't be loaded."); } });
    return () => { live = false; };
  }, [api]);

  if (ownerOnly) return null;

  async function run(action: () => Promise<void>) {
    setBusy(true); setError(""); setNotice("");
    try { await action(); }
    catch (err) { setError(err instanceof Error ? err.message : "That didn't work. Try again."); }
    finally { setBusy(false); }
  }

  const createKey = () => run(async () => {
    const made = await api.createKey();
    setSettings(made); setNewKey(made.key); setConfirmReplace(false);
  });
  const removeKey = () => run(async () => {
    setSettings(await api.removeKey()); setNewKey("");
    setNotice("The website form is off. Requests from it will be refused until you make a new key.");
  });
  const saveEmail = (event: FormEvent<HTMLFormElement>) => { event.preventDefault(); void run(async () => {
    const next = await api.setAlertEmail(email.trim() || null);
    setSettings(next); setEmail(next.alert_email ?? "");
    setNotice(next.alert_email ? `Each new request will be emailed to ${next.alert_email}.` : "Alert emails are off.");
  }); };

  return <section className="panel web-intake-settings">
    <div className="section-title"><div><p className="eyebrow">WEBSITE</p><h2>Website tow-request form</h2>
      <p className="muted">Your website sends each request here with this key. Tow requests wait under Web tow requests on the dispatch board, and auto repair or "just pricing it" requests under Quote callbacks, until someone calls the customer. Nothing is dispatched by the website.</p></div></div>
    {settings && <p>{settings.enabled ? <>On. Key starts with <code>{settings.key_hint}</code>.</> : "Off. Make a key to turn it on."}</p>}
    {newKey && <div className="success-note" role="status">
      <p><strong>Copy this key now.</strong> It won't be shown again. Paste it into your website's secret settings, not into the page itself.</p>
      <input readOnly value={newKey} aria-label="New website key" onFocus={event => event.currentTarget.select()} className="no-caps" />
      <button type="button" className="secondary" onClick={() => { void navigator.clipboard?.writeText(newKey).then(() => setNotice("Key copied.")); }}>Copy key</button>
    </div>}
    <div className="header-actions">
      {!settings?.enabled && <button type="button" className="primary" disabled={busy || !settings} onClick={createKey}>Make website key</button>}
      {settings?.enabled && !confirmReplace && <button type="button" className="secondary" disabled={busy} onClick={() => setConfirmReplace(true)}>Replace key</button>}
      {confirmReplace && <><span className="muted">The old key stops working right away.</span><button type="button" className="primary" disabled={busy} onClick={createKey}>Make a new key</button><button type="button" className="quiet-button" onClick={() => setConfirmReplace(false)}>Cancel</button></>}
      {settings?.enabled && <button type="button" className="quiet-button" disabled={busy} onClick={() => { void removeKey(); }}>Turn off website form</button>}
    </div>
    <form className="form-grid" onSubmit={saveEmail} aria-label="Website request alert email">
      <label className="span-two">Email each new request to<input type="email" value={email} maxLength={254} disabled={!settings} onChange={event => setEmail(event.target.value)} placeholder="dispatch@yourshop.com" /></label>
      <p className="fine-print span-two">Leave empty for no email. The email holds the customer's name, phone and location, so use an address only your staff reads.</p>
      <button className="secondary" disabled={busy || !settings || email.trim() === (settings?.alert_email ?? "")}>Save alert email</button>
    </form>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="success-note" role="status">{notice}</p>}
  </section>;
}
