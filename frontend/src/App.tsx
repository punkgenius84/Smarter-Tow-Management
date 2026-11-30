import { useCallback, useEffect, useMemo, useState } from "react";
import QRCode from "qrcode";

type User = { user_id: string; email: string; csrf_token: string };
type Job = {
  id: string; number: number; version: number; source: string; service_type: string;
  status: string; held_from_status?: string | null; urgency?: string | null; pickup_address: string;
  destination_address?: string | null; customer_id?: string | null;
  created_at: string; updated_at: string;
};
type Driver = { id: string; membership_id: string; duty_status: string; license_class?: string | null };
type Truck = { id: string; unit_number: string; truck_class: string; body_type: string; status: string };
type MfaStatus = { enrolled: boolean; recovery_codes_left: number; session_verified: boolean };
type ApiError = Error & { status?: number; code?: string };

const API = (import.meta as ImportMeta & { env: { VITE_API_BASE_URL?: string } }).env.VITE_API_BASE_URL ?? "";
const api = async <T,>(path: string, options: RequestInit = {}, csrf?: string): Promise<T> => {
  const headers = new Headers(options.headers);
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (csrf) headers.set("X-CSRF-Token", csrf);
  const response = await fetch(`${API}/api/v1${path}`, { ...options, headers, credentials: "include" });
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(body.detail || `Request failed (${response.status})`) as ApiError;
    error.status = response.status;
    error.code = body.code;
    throw error;
  }
  return body as T;
};
const post = (body: unknown) => ({ method: "POST", body: JSON.stringify(body) });
const dateTime = (value: string) => new Date(value).toLocaleString();
const money = (minor: number, currency = "USD") => new Intl.NumberFormat(undefined, { style: "currency", currency }).format(minor / 100);
const nextStatuses = (job: Job): string[] => {
  const field: Record<string, string[]> = {
    dispatched: ["accepted"],
    accepted: ["en_route"],
    en_route: ["on_scene", "unable_to_service"],
    on_scene: [/tow|recovery/.test(job.service_type) ? "loaded" : "completed", "unable_to_service"],
    loaded: ["en_route_to_dest", "unable_to_service"],
    en_route_to_dest: ["at_dest", "unable_to_service"],
    at_dest: ["completed"]
  };
  if (job.status === "on_hold") return job.held_from_status ? [job.held_from_status, "cancelled"] : ["cancelled"];
  const allowed = field[job.status] ?? [];
  if (!["completed", "cancelled", "unable_to_service"].includes(job.status)) {
    return [...allowed, "on_hold", "cancelled"];
  }
  return [];
};

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [csrf, setCsrf] = useState("");
  const [pendingMfa, setPendingMfa] = useState(false);
  const [loginCode, setLoginCode] = useState("");
  const [recoveryLogin, setRecoveryLogin] = useState(false);
  const [companyId, setCompanyId] = useState("");
  const [activeCompany, setActiveCompany] = useState("");
  const [page, setPage] = useState<"dispatch" | "driver" | "security">("dispatch");
  const [jobs, setJobs] = useState<Job[]>([]);
  const [drivers, setDrivers] = useState<Driver[]>([]);
  const [trucks, setTrucks] = useState<Truck[]>([]);
  const [selected, setSelected] = useState<Job | null>(null);
  const [history, setHistory] = useState<Array<Record<string, unknown>>>([]);
  const [mfa, setMfa] = useState<MfaStatus | null>(null);
  const [setup, setSetup] = useState<{ secret: string; otpauth_uri: string } | null>(null);
  const [qrDataUrl, setQrDataUrl] = useState("");
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [search, setSearch] = useState("");
  const [statusReason, setStatusReason] = useState("");
  const [showNewJob, setShowNewJob] = useState(false);
  const [newJob, setNewJob] = useState({ source: "phone", service_type: "tow", pickup_address: "", destination_address: "", urgency: "normal", year: "", make: "", model: "", color: "", plate: "" });

  const run = useCallback(async <T,>(work: () => Promise<T>): Promise<T | undefined> => {
    setBusy(true); setError(""); setNotice("");
    try { return await work(); }
    catch (e) {
      const err = e as ApiError;
      if (err.status === 401) { setUser(null); setPendingMfa(false); setCsrf(""); }
      if (err.code === "mfa_enrollment_required") { setPage("security"); setNotice("Company administrator access requires authenticator setup."); }
      if (err.code === "mfa_verification_required") { setUser(null); setPendingMfa(false); setCsrf(""); setNotice("Please sign in again and complete two-factor verification."); }
      setError(err.message);
      return undefined;
    } finally { setBusy(false); }
  }, []);

  const restore = useCallback(async () => {
    try {
      const me = await api<User>("/auth/me");
      setUser(me); setCsrf(me.csrf_token);
    } catch { /* A signed-out visitor sees the login form. */ }
  }, []);
  useEffect(() => { void restore(); }, [restore]);

  const loadWorkspace = useCallback(async (id: string) => {
    if (!id) return;
    const encoded = encodeURIComponent(id);
    if (page === "driver") {
      const mine = await api<Job[]>(`/companies/${encoded}/me/jobs`);
      setJobs(mine); setDrivers([]); setTrucks([]);
    } else {
      const [jobRows, driverRows, truckRows] = await Promise.all([
        api<Job[]>(`/companies/${encoded}/jobs?limit=200`),
        api<Driver[]>(`/companies/${encoded}/drivers`),
        api<Truck[]>(`/companies/${encoded}/trucks`)
      ]);
      setJobs(jobRows); setDrivers(driverRows); setTrucks(truckRows);
    }
    setActiveCompany(id); setSelected(null);
  }, []);

  const refreshMfa = useCallback(async () => {
    const result = await api<MfaStatus>("/auth/mfa");
    setMfa(result);
  }, []);
  useEffect(() => {
    if (user && !pendingMfa) void refreshMfa().catch(() => undefined);
  }, [user, pendingMfa, refreshMfa]);

  const signIn = async () => run(async () => {
    const pre = await api<{ csrf_token: string }>("/auth/csrf");
    const result = await api<{ csrf_token: string; user_id: string; email: string; mfa_required: boolean }>(
      "/auth/login", { ...post({ email, password }), headers: { "X-Pre-Auth-CSRF": pre.csrf_token } }
    );
    setPassword(""); setCsrf(result.csrf_token);
    if (result.mfa_required) { setPendingMfa(true); setUser({ user_id: result.user_id, email: result.email, csrf_token: result.csrf_token }); }
    else { setPendingMfa(false); setUser({ user_id: result.user_id, email: result.email, csrf_token: result.csrf_token }); }
  });

  const verifyLogin = async () => run(async () => {
    const result = await api<User & { recovery_codes_left: number }>("/auth/mfa/verify",
      post(recoveryLogin ? { recovery_code: loginCode } : { code: loginCode }), csrf);
    setUser(result); setCsrf(result.csrf_token); setPendingMfa(false); setLoginCode(""); setRecoveryLogin(false);
    setNotice("Two-factor verification complete. Your secure session has been renewed.");
  });

  const signOut = async () => run(async () => {
    await api("/auth/logout", { method: "POST" }, csrf);
    setUser(null); setCsrf(""); setActiveCompany(""); setJobs([]); setSelected(null); setMfa(null);
  });

  const chooseCompany = async () => run(async () => {
    await api("/auth/tenant", post({ company_id: companyId }), csrf);
    await loadWorkspace(companyId);
    setNotice("Company workspace loaded.");
  });

  const selectJob = async (job: Job) => run(async () => {
    setSelected(job);
    const rows = await api<Array<Record<string, unknown>>>(`/companies/${activeCompany}/jobs/${job.id}/history`);
    setHistory(rows);
  });

  const createJob = async () => run(async () => {
    const vehicle = (newJob.year || newJob.make || newJob.model || newJob.color || newJob.plate)
      ? { model_year: newJob.year ? Number(newJob.year) : null, make: newJob.make || null, model: newJob.model || null, color: newJob.color || null, plate: newJob.plate || null } : undefined;
    const created = await api<Job>(`/companies/${activeCompany}/jobs`, post({
      source: newJob.source, service_type: newJob.service_type, pickup_address: newJob.pickup_address,
      destination_address: newJob.destination_address || null, urgency: newJob.urgency,
      ...(vehicle ? { vehicle } : {}), idempotency_key: crypto.randomUUID()
    }), csrf);
    setShowNewJob(false); setNewJob({ source: "phone", service_type: "tow", pickup_address: "", destination_address: "", urgency: "normal", year: "", make: "", model: "", color: "", plate: "" });
    await loadWorkspace(activeCompany); setSelected(created); setNotice(`Job #${created.number} created.`);
  });

  const updateStatus = async (to_status: string) => {
    if (!selected) return;
    await run(async () => {
      const updated = await api<Job>(`/companies/${activeCompany}/jobs/${selected.id}/status`,
        post({ expected_version: selected.version, to_status, reason: statusReason.trim() || undefined, idempotency_key: crypto.randomUUID() }), csrf);
      await loadWorkspace(activeCompany); setSelected(updated);
      const rows = await api<Array<Record<string, unknown>>>(`/companies/${activeCompany}/jobs/${updated.id}/history`);
      setHistory(rows); setStatusReason(""); setNotice(`Job #${updated.number} updated to ${updated.status.replaceAll("_", " ")}.`);
    });
  };

  const startSetup = async () => run(async () => {
    const result = await api<{ secret: string; otpauth_uri: string }>("/auth/mfa/totp/setup", post({ current_password: password }), csrf);
    setPassword(""); setSetup(result); setRecoveryCodes([]);
  });
  const confirmSetup = async () => run(async () => {
    const result = await api<{ recovery_codes: string[] }>("/auth/mfa/totp/confirm", post({ code: loginCode }), csrf);
    setRecoveryCodes(result.recovery_codes); setLoginCode(""); setSetup(null); await refreshMfa();
    setNotice("Two-factor is enabled. Save these recovery codes now; they are shown only once.");
  });
  const regenerateCodes = async () => run(async () => {
    const result = await api<{ recovery_codes: string[] }>("/auth/mfa/recovery-codes", post({ code: loginCode }), csrf);
    setRecoveryCodes(result.recovery_codes); setLoginCode(""); await refreshMfa();
    setNotice("New recovery codes created. Previous recovery codes are no longer valid.");
  });
  const disableMfa = async () => run(async () => {
    await api("/auth/mfa/totp/disable", post({ current_password: password, code: loginCode }), csrf);
    setPassword(""); setLoginCode(""); setRecoveryCodes([]); await refreshMfa();
    setNotice("Two-factor has been disabled. Other signed-in sessions must verify again after a new enrollment.");
  });

  const filteredJobs = useMemo(() => jobs.filter(job => {
    const text = `#${job.number} ${job.service_type} ${job.status} ${job.pickup_address}`.toLowerCase();
    return text.includes(search.toLowerCase());
  }), [jobs, search]);

  if (!user || pendingMfa) return (
    <main className="auth-shell">
      <section className="auth-card">
        <div className="brand-lockup"><span className="brand-mark">ST</span><div><b>SMARTER TOW</b><small>MANAGEMENT</small></div></div>
        <p className="eyebrow">SECURE OPERATIONS WORKSPACE</p>
        <h1>{pendingMfa ? "Verify it’s you." : "Welcome back."}</h1>
        <p className="muted">{pendingMfa ? "Enter the current code from your authenticator app, or use one recovery code." : "Sign in to your towing operations workspace."}</p>
        {pendingMfa ? <>
          <label>{recoveryLogin ? "Recovery code" : "Authenticator code"}
            <input autoComplete="one-time-code" value={loginCode} onChange={e => setLoginCode(e.target.value)} placeholder={recoveryLogin ? "xxxxx-xxxxx" : "6-digit code"} />
          </label>
          <button className="primary full" disabled={busy || !loginCode.trim()} onClick={() => void verifyLogin()}>{busy ? "Verifying…" : "Verify and continue"}</button>
          <button className="link-button" onClick={() => { setRecoveryLogin(!recoveryLogin); setLoginCode(""); }}>{recoveryLogin ? "Use authenticator code" : "Use a recovery code"}</button>
        </> : <>
          <label>Email address<input type="email" autoComplete="username" value={email} onChange={e => setEmail(e.target.value)} /></label>
          <label>Password<input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} onKeyDown={e => { if (e.key === "Enter") void signIn(); }} /></label>
          <button className="primary full" disabled={busy || !email || !password} onClick={() => void signIn()}>{busy ? "Signing in…" : "Sign in"}</button>
        </>}
        {error && <p className="alert error" role="alert">{error}</p>}
        <p className="fine-print">Protected by secure sessions, CSRF checks and server-side access controls.</p>
      </section>
    </main>
  );

  return (
    <div className="app-frame">
      <aside className="sidebar">
        <div className="brand-lockup"><span className="brand-mark">ST</span><div><b>SMARTER TOW</b><small>MANAGEMENT</small></div></div>
        <div className="workspace-label">WORKSPACE</div>
        <button className={page === "dispatch" ? "nav-item active" : "nav-item"} onClick={() => setPage("dispatch")}>▦ <span>Dispatch board</span></button>
        <button className={page === "driver" ? "nav-item active" : "nav-item"} onClick={() => setPage("driver")}>⌁ <span>Driver view</span></button>
        <div className="workspace-label">ACCOUNT</div>
        <button className={page === "security" ? "nav-item active" : "nav-item"} onClick={() => setPage("security")}>◈ <span>Security & 2FA</span></button>
        <div className="sidebar-bottom"><span className="avatar">{user.email.slice(0, 1).toUpperCase()}</span><div className="user-meta"><b>{user.email}</b><small>Signed in</small></div><button className="icon-button" aria-label="Sign out" onClick={() => void signOut()}>↪</button></div>
      </aside>
      <main className="main-area">
        <header className="topbar">
          <div><span className="crumb">SMARTER TOW MANAGEMENT</span><strong>{page === "dispatch" ? "Dispatch" : page === "driver" ? "My jobs" : "Account security"}</strong></div>
          <div className="top-actions"><span className="connection"><i /> Secure session</span><button className="secondary" onClick={() => void signOut()}>Sign out</button></div>
        </header>
        <div className="content">
          {error && <div className="alert error" role="alert">{error}</div>}
          {notice && <div className="alert success" role="status">{notice}<button onClick={() => setNotice("")} aria-label="Dismiss">×</button></div>}
          {page === "security" ? <section className="page-section">
            <div className="page-heading"><div><p className="eyebrow">ACCOUNT PROTECTION</p><h1>Security & two-factor</h1><p className="muted">Use an authenticator app such as Google Authenticator, Microsoft Authenticator or 1Password.</p></div></div>
            <div className="panel security-panel">
              <div className="panel-heading"><div><h2>Authenticator app</h2><p className="muted">Company administrators must have two-factor enabled before managing a company.</p></div><span className={mfa?.enrolled ? "pill good" : "pill warn"}>{mfa?.enrolled ? "Enabled" : "Not enabled"}</span></div>
              {mfa?.enrolled ? <>
                <p className="muted">Unused recovery codes: <b>{mfa.recovery_codes_left}</b></p>
                <div className="form-row"><label>Current authenticator code<input value={loginCode} onChange={e => setLoginCode(e.target.value)} placeholder="6-digit code" /></label><button className="secondary" disabled={busy || loginCode.length !== 6} onClick={() => void regenerateCodes()}>Replace recovery codes</button></div>
                <div className="divider" />
                <div className="form-row"><div><b>Turn off two-factor</b><p className="muted">This immediately invalidates verification on all your signed-in sessions.</p></div></div>
                <label>Account password<input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></label>
                <button className="danger" disabled={busy || !password || loginCode.length !== 6} onClick={() => void disableMfa()}>Turn off two-factor</button>
              </> : <>
                <p>Set up an authenticator app and confirm it with a current six-digit code. Your recovery codes will be displayed once.</p>
                {!setup ? <>
                  <label>Confirm your account password<input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} /></label>
                  <button className="primary" disabled={busy || !password} onClick={() => void startSetup()}>Begin setup</button>
                </> : <>
                  <div className="qr-setup">{qrDataUrl ? <img src={qrDataUrl} alt="Authenticator enrollment QR code" /> : <span className="qr-loading">Preparing secure QR code…</span>}<p className="muted">Scan this code with your authenticator app. The QR is generated locally in your browser; the secret is not sent to a QR service.</p></div><div className="setup-secret"><span className="eyebrow">MANUAL SETUP KEY</span><code>{setup.secret}</code><button className="secondary" onClick={() => void navigator.clipboard.writeText(setup.secret)}>Copy key</button></div>
                  <p className="muted">If scanning is unavailable, add the account manually using the key above.</p>
                  <details><summary>Show provisioning URI</summary><code className="uri">{setup.otpauth_uri}</code></details>
                  <label>Enter the six-digit code from your app<input autoComplete="one-time-code" value={loginCode} onChange={e => setLoginCode(e.target.value)} /></label>
                  <button className="primary" disabled={busy || loginCode.length !== 6} onClick={() => void confirmSetup()}>Confirm and enable</button>
                </>}
              </>}
              {recoveryCodes.length > 0 && <div className="recovery-box"><h3>Save your recovery codes</h3><p>Each code works once. Store these somewhere safe. You cannot view them again.</p><div className="recovery-grid">{recoveryCodes.map(code => <code key={code}>{code}</code>)}</div><button className="secondary" onClick={() => void navigator.clipboard.writeText(recoveryCodes.join("\n"))}>Copy all codes</button><button className="link-button" onClick={() => setRecoveryCodes([])}>I’ve saved these codes</button></div>}
            </div>
          </section> : <>
            <section className="page-section">
              <div className="page-heading"><div><p className="eyebrow">{page === "driver" ? "FIELD WORKSPACE" : "OPERATIONS OVERVIEW"}</p><h1>{page === "driver" ? "Your assigned jobs" : "Dispatch board"}</h1><p className="muted">{page === "driver" ? "A focused view of jobs assigned to your driver account." : "Monitor active calls, assignments and job progress."}</p></div>{page === "dispatch" && <button className="primary" disabled={!activeCompany} onClick={() => setShowNewJob(true)}>＋ New tow call</button>}</div>
              <div className="company-bar"><label>Company ID<input value={companyId} onChange={e => setCompanyId(e.target.value)} placeholder="Paste your company UUID" /></label><button className="secondary" disabled={busy || !companyId.trim()} onClick={() => void chooseCompany()}>Open workspace</button>{activeCompany && <span className="connected-label">Workspace connected</span>}</div>
              {!activeCompany ? <div className="empty-state"><span className="empty-icon">▦</span><h2>Select your company workspace</h2><p>Enter a company ID you already belong to. Access is checked by the server; the ID itself does not grant access.</p></div> : <>
                {page === "dispatch" && <div className="metric-grid">
                  <div className="metric"><span>Visible jobs</span><b>{jobs.length}</b><small>Current API results</small></div>
                  <div className="metric"><span>On-duty drivers</span><b>{drivers.filter(d => d.duty_status === "on_duty").length}</b><small>Of {drivers.length} driver profiles</small></div>
                  <div className="metric"><span>Available trucks</span><b>{trucks.filter(t => t.status === "available").length}</b><small>Of {trucks.length} trucks</small></div>
                  <div className="metric"><span>Needs dispatch</span><b>{jobs.filter(j => j.status === "new" || j.status === "quoted").length}</b><small>New or quoted calls</small></div>
                </div>}
                <div className="board-toolbar"><input aria-label="Search jobs" value={search} onChange={e => setSearch(e.target.value)} placeholder="Search job, service, status or pickup…" /><button className="secondary" onClick={() => void run(() => loadWorkspace(activeCompany))}>↻ Refresh</button></div>
                <div className="board-layout">
                  <section className="panel jobs-panel"><div className="panel-heading"><div><h2>{page === "driver" ? "Assigned work" : "Job queue"}</h2><p className="muted">{filteredJobs.length} jobs shown · API-backed data</p></div></div>
                    {filteredJobs.length === 0 ? <div className="empty-inline">No jobs match this view.</div> : <div className="job-list">{filteredJobs.map(job => <button key={job.id} className={selected?.id === job.id ? "job-row selected" : "job-row"} onClick={() => void selectJob(job)}>
                      <div className="job-main"><b>#{job.number} · {job.service_type.replaceAll("_", " ")}</b><span className={`status-tag status-${job.status}`}>{job.status.replaceAll("_", " ")}</span></div>
                      <span className="job-address">{job.pickup_address}</span><small>{dateTime(job.created_at)}</small>
                    </button>)}</div>}
                  </section>
                  <section className="panel detail-panel">{selected ? <>
                    <div className="panel-heading"><div><p className="eyebrow">JOB #{selected.number}</p><h2>{selected.service_type.replaceAll("_", " ")}</h2></div><span className={`status-tag status-${selected.status}`}>{selected.status.replaceAll("_", " ")}</span></div>
                    <dl className="job-facts"><dt>Pickup</dt><dd>{selected.pickup_address}</dd><dt>Destination</dt><dd>{selected.destination_address || "Not provided"}</dd><dt>Urgency</dt><dd>{selected.urgency || "Not specified"}</dd><dt>Last updated</dt><dd>{dateTime(selected.updated_at)}</dd><dt>Version</dt><dd>{selected.version}</dd></dl>
                    <div className="divider" /><h3>Available status actions</h3><p className="muted">The server validates every transition and permission. A reason is required for cancellation, unable-to-service and dispatcher updates on a driver’s behalf.</p><label>Reason (when required)<input value={statusReason} onChange={e => setStatusReason(e.target.value)} placeholder="Explain the change when required" /></label>
                    <div className="status-actions">{nextStatuses(selected).map(status => <button key={status} className="secondary small" disabled={busy || selected.status === status} onClick={() => void updateStatus(status)}>{status.replaceAll("_", " ")}</button>)}</div>
                    <div className="divider" /><h3>Job history</h3>{history.length === 0 ? <p className="muted">No events returned.</p> : <ol className="timeline">{history.map((event, i) => <li key={String(event.id ?? i)}><b>{String(event.event_type ?? "Event").replaceAll("_", " ")}</b><small>{event.occurred_at ? dateTime(String(event.occurred_at)) : ""}</small></li>)}</ol>}
                  </> : <div className="empty-state compact"><span className="empty-icon">↗</span><h2>Select a job</h2><p>Job details, status actions and the event history appear here.</p></div>}</section>
                </div>
              </>}
            </section>
            {showNewJob && <div className="modal-backdrop" role="presentation"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="new-job-title"><div className="panel-heading"><div><p className="eyebrow">CUSTOMER INTAKE</p><h2 id="new-job-title">New tow call</h2></div><button className="icon-button" onClick={() => setShowNewJob(false)} aria-label="Close">×</button></div>
              <div className="form-grid"><label>Call source<select value={newJob.source} onChange={e => setNewJob({ ...newJob, source: e.target.value })}><option value="phone">Phone</option><option value="walk_in">Walk-in</option><option value="police">Police / agency</option><option value="web">Web</option><option value="other">Other</option></select></label><label>Service type<select value={newJob.service_type} onChange={e => setNewJob({ ...newJob, service_type: e.target.value })}><option value="tow">Tow</option><option value="jump_start">Jump start</option><option value="lockout">Lockout</option><option value="tire_change">Tire change</option><option value="fuel_delivery">Fuel delivery</option><option value="winch_out">Winch-out</option></select></label><label className="wide">Pickup address<input value={newJob.pickup_address} onChange={e => setNewJob({ ...newJob, pickup_address: e.target.value })} required /></label><label className="wide">Destination (optional)<input value={newJob.destination_address} onChange={e => setNewJob({ ...newJob, destination_address: e.target.value })} /></label><label>Urgency<select value={newJob.urgency} onChange={e => setNewJob({ ...newJob, urgency: e.target.value })}><option value="normal">Normal</option><option value="urgent">Urgent</option></select></label><label>Vehicle year<input inputMode="numeric" value={newJob.year} onChange={e => setNewJob({ ...newJob, year: e.target.value })} /></label><label>Make<input value={newJob.make} onChange={e => setNewJob({ ...newJob, make: e.target.value })} /></label><label>Model<input value={newJob.model} onChange={e => setNewJob({ ...newJob, model: e.target.value })} /></label><label>Color<input value={newJob.color} onChange={e => setNewJob({ ...newJob, color: e.target.value })} /></label><label>Plate<input value={newJob.plate} onChange={e => setNewJob({ ...newJob, plate: e.target.value })} /></label></div>
              <div className="modal-actions"><button className="secondary" onClick={() => setShowNewJob(false)}>Cancel</button><button className="primary" disabled={busy || !newJob.pickup_address.trim()} onClick={() => void createJob()}>Create job</button></div>
            </section></div>}
          </>}
        </div>
      </main>
    </div>
  );
}
