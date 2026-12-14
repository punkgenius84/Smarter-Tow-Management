import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, type CompanyRole, type CreatedInvite, type Invite, type InvitePreview, type Member } from "./api";

export const INVITE_ROLES = [
  { key: "driver", label: "Driver", hint: "Sees and works only their own assigned jobs" },
  { key: "dispatcher", label: "Dispatcher", hint: "Takes calls, prices jobs, dispatches drivers" },
  { key: "billing", label: "Billing", hint: "Invoices and pricing records" },
  { key: "owner", label: "Owner", hint: "Full control, including team and prices" }
] as const;

export type TeamApi = {
  members: () => Promise<Member[]>;
  invites: () => Promise<Invite[]>;
  createInvite: (body: { email: string; display_name: string; role: string; ttl_hours: number }) => Promise<CreatedInvite>;
  revokeInvite: (inviteId: string) => Promise<void>;
  roles: () => Promise<CompanyRole[]>;
  changeRole: (membershipId: string, role: string, grant: boolean) => Promise<{ changed: boolean }>;
  setStatus: (membershipId: string, status: "active" | "suspended", reason: string) => Promise<{ changed: boolean }>;
};

/** The shareable link. The token goes in the fragment, which browsers never send to the server. */
export function inviteLink(origin: string, token: string): string {
  return `${origin}/#invite=${token}`;
}

const when = (iso: string) => new Date(iso).toLocaleString();

/**
 * Team members and invite links for the active company. An invite link is shown **once**,
 * right after it's created; only its hash is stored. Remounted with `key={companyId}`.
 */
export function Team({ team, origin, selfUserId }: { team: TeamApi; origin: string; selfUserId: string }) {
  const [members, setMembers] = useState<Member[]>([]);
  const [invites, setInvites] = useState<Invite[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState("driver");
  const [ttl, setTtl] = useState("72");
  const [link, setLink] = useState<{ url: string; email: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const [managing, setManaging] = useState("");

  const load = useCallback(async () => {
    setLoading(true); setLoadError("");
    try { setMembers(await team.members()); }
    catch (err) { setLoadError(err instanceof ApiError && err.status === 403 ? "Your role can't view the team." : "The team could not be loaded."); }
    finally { setLoading(false); }
    try { setInvites(await team.invites()); } catch { setInvites(null); }
  }, [team]);
  useEffect(() => { void load(); }, [load]);

  async function create(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!email.trim() || !name.trim()) { setError("Enter the person's name and email."); return; }
    setBusy(true); setError(""); setLink(null); setCopied(false);
    try {
      const created = await team.createInvite({ email: email.trim(), display_name: name.trim(), role, ttl_hours: Number(ttl) });
      setLink({ url: inviteLink(origin, created.token), email: created.email });
      setInvites(current => [{ id: created.id, email: created.email, display_name: created.display_name, role: created.role, created_at: created.created_at, expires_at: created.expires_at }, ...(current ?? [])]);
      setEmail(""); setName("");
    } catch (err) {
      setError(err instanceof ApiError ? (err.status === 403 ? "Your role can't invite people with that role." : err.message) : "The invite could not be created.");
    } finally { setBusy(false); }
  }

  async function revoke(item: Invite) {
    if (busy) return;
    setBusy(true); setError("");
    try {
      await team.revokeInvite(item.id);
      setInvites(current => current?.filter(row => row.id !== item.id) ?? null);
      if (link?.email === item.email) setLink(null);
    } catch (err) { setError(err instanceof ApiError ? err.message : "The invite could not be revoked."); }
    finally { setBusy(false); }
  }

  async function copy() {
    if (!link) return;
    try { await navigator.clipboard.writeText(link.url); setCopied(true); }
    catch { setCopied(false); setError("Copy didn't work here. Select the link and copy it by hand."); }
  }

  if (loading) return <p className="muted" role="status">Loading the team…</p>;
  if (loadError) return <div><p className="error" role="alert">{loadError}</p><button type="button" className="secondary" onClick={() => void load()}>Try again</button></div>;

  return <div className="fleet-setup">
    {error && <p className="error" role="alert">{error}</p>}
    {invites !== null && <section className="panel">
      <div className="section-title"><div><p className="eyebrow">TEAM</p><h2>Invite someone</h2></div></div>
      <p className="muted">You'll get a one-time link to send them yourself (by text or chat). They set their own password. The link works once and expires.</p>
      <form className="form-grid" onSubmit={create} aria-label="Invite someone">
        <label>Name<input value={name} maxLength={160} onChange={event => setName(event.target.value)} /></label>
        <label>Email (their sign-in)<input type="email" value={email} maxLength={254} onChange={event => setEmail(event.target.value)} /></label>
        <label>Role<select value={role} onChange={event => setRole(event.target.value)}>
          {INVITE_ROLES.map(item => <option key={item.key} value={item.key}>{item.label}: {item.hint}</option>)}</select></label>
        <label>Link expires after<select value={ttl} onChange={event => setTtl(event.target.value)}>
          <option value="24">1 day</option><option value="72">3 days</option><option value="168">7 days</option></select></label>
        <button className="primary" disabled={busy}>{busy ? "Creating…" : "Create invite link"}</button>
      </form>
      {link && <div className="invite-link success-note" role="status">
        <p>Send this link to <strong>{link.email}</strong>. It's shown only now; anyone with it can join as that person until it's used or expires.</p>
        <input readOnly aria-label="Invite link" value={link.url} onFocus={event => event.currentTarget.select()} />
        <button type="button" className="secondary" onClick={() => void copy()}>{copied ? "Copied" : "Copy link"}</button>
      </div>}
      {invites.length > 0 && <>
        <h3>Pending invites</h3>
        <table className="data-table"><thead><tr><th>Name</th><th>Email</th><th>Role</th><th>Expires</th><th></th></tr></thead>
          <tbody>{invites.map(item => <tr key={item.id}><td>{item.display_name}</td><td className="no-caps">{item.email}</td><td>{item.role}</td><td>{when(item.expires_at)}</td>
            <td><button type="button" className="quiet-button" disabled={busy} onClick={() => void revoke(item)}>Revoke</button></td></tr>)}</tbody></table>
      </>}
    </section>}
    <section className="panel">
      <div className="section-title"><div><p className="eyebrow">TEAM</p><h2>Members</h2></div></div>
      <table className="data-table"><thead><tr><th>Name</th><th>Email</th><th>Roles</th><th>Status</th><th>Driver</th><th></th></tr></thead>
        <tbody>{members.map(item => <tr key={item.membership_id}><td>{item.display_name}</td><td className="no-caps">{item.email}</td>
          <td>{item.roles.join(", ") || "—"}</td><td><span className="status-chip">{item.status}</span></td><td>{item.driver_id ? "Yes" : "—"}</td>
          <td>{item.user_id === selfUserId ? <span className="fine-print">You</span>
            : item.status === "invited" ? null
            : <button type="button" className="quiet-button" aria-expanded={managing === item.membership_id} onClick={() => setManaging(managing === item.membership_id ? "" : item.membership_id)}>{managing === item.membership_id ? "Close" : "Manage"}</button>}</td></tr>)}</tbody></table>
      {(() => {
        const target = members.find(item => item.membership_id === managing);
        return target ? <MemberManager key={target.membership_id} member={target} team={team} onChanged={async () => setMembers(await team.members())} /> : null;
      })()}
    </section>
  </div>;
}

function changeMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    if (err.status === 403) return "You can't make that change. Only someone with at least this member's access can.";
    if (err.status === 404) return "That member isn't in this company any more. Reload the page.";
    if (err.status === 422) return err.message;
    if (err.status === 429) return "Too many requests. Wait a moment and try again.";
  }
  return fallback;
}

/**
 * Roles and suspension for one member. The server decides who may change whom (no granting
 * access you don't have, no changing yourself, never the last owner); this only asks and shows
 * the answer.
 */
export function MemberManager({ member, team, onChanged }: { member: Member; team: TeamApi; onChanged: () => Promise<void> }) {
  const [roles, setRoles] = useState<CompanyRole[] | null>(null);
  const [rolesError, setRolesError] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [reason, setReason] = useState("");

  useEffect(() => {
    let live = true;
    team.roles().then(rows => { if (live) setRoles(rows); })
      .catch(() => { if (live) setRolesError("Roles could not be loaded."); });
    return () => { live = false; };
  }, [team]);

  async function toggle(role: CompanyRole, grant: boolean) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try {
      await team.changeRole(member.membership_id, role.key, grant);
      setNotice(grant ? `${member.display_name} now has the ${role.name} role.` : `Removed the ${role.name} role from ${member.display_name}.`);
      await onChanged();
    } catch (err) { setError(changeMessage(err, "The role change didn't save. Try again.")); }
    finally { setBusy(false); }
  }

  async function changeStatus(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!reason.trim()) { setError("Enter a reason. It's kept in the audit log."); return; }
    const next = member.status === "suspended" ? "active" : "suspended";
    setBusy(true); setError(""); setNotice("");
    try {
      await team.setStatus(member.membership_id, next, reason.trim());
      setReason("");
      setNotice(next === "suspended" ? `${member.display_name} is suspended and can't sign in to this company.` : `${member.display_name} is active again.`);
      await onChanged();
    } catch (err) { setError(changeMessage(err, "The change didn't save. Try again.")); }
    finally { setBusy(false); }
  }

  return <div className="member-manager workflow-step" aria-label={`Manage ${member.display_name}`}>
    <h3>{member.display_name}</h3>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    <fieldset disabled={busy || member.status !== "active"}>
      <legend>Roles</legend>
      {member.status !== "active" && <p className="fine-print">Reactivate this member to change their roles.</p>}
      {rolesError ? <p className="error">{rolesError}</p>
        : !roles ? <p className="muted" role="status">Loading roles…</p>
        : roles.map(role => <label key={role.key} className="check-row">
          <input type="checkbox" checked={member.roles.includes(role.key)} onChange={event => void toggle(role, event.target.checked)} />
          {role.name}{role.description ? <span className="fine-print"> · {role.description}</span> : null}
        </label>)}
    </fieldset>
    <form onSubmit={changeStatus} aria-label={member.status === "suspended" ? "Reactivate member" : "Suspend member"}>
      <label>Reason{member.status === "suspended" ? " for reactivating" : " for suspending"}<input value={reason} maxLength={500} onChange={event => setReason(event.target.value)} /></label>
      <p className="fine-print">{member.status === "suspended"
        ? "They'll be able to sign in to this company again with their existing roles."
        : "They lose access to this company on their next click. Their records stay. A driver with assigned jobs has to be taken off them first."}</p>
      <button className={member.status === "suspended" ? "secondary" : "danger"} disabled={busy}>{member.status === "suspended" ? "Reactivate" : "Suspend"}</button>
    </form>
  </div>;
}

/**
 * The page an invitee lands on from their link: shows what they're joining, then creates
 * their account (or, for an existing account, asks for its password) and sends them to sign in.
 */
export function AcceptInvite({ token, preAuth, preview, accept, done }: {
  token: string;
  preAuth: () => Promise<string>;
  preview: (token: string, preAuth: string) => Promise<InvitePreview>;
  accept: (token: string, password: string, displayName: string | null, preAuth: string) => Promise<{ email: string }>;
  done: (email: string | null) => void;
}) {
  const [details, setDetails] = useState<InvitePreview | null>(null);
  const [csrf, setCsrf] = useState("");
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");

  useEffect(() => {
    let live = true;
    (async () => {
      try {
        const token0 = await preAuth();
        const info = await preview(token, token0);
        if (!live) return;
        setCsrf(token0); setDetails(info); setName(info.display_name);
      } catch (err) {
        if (live) setFailure(err instanceof ApiError ? err.message : "This invite couldn't be checked. Check your connection and reload.");
      }
    })();
    return () => { live = false; };
  }, [token, preAuth, preview]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!details || busy) return;
    if (!details.existing_account) {
      if (password.length < 12) { setError("Choose a password of at least 12 characters."); return; }
      if (password !== repeat) { setError("The passwords don't match."); return; }
    }
    setBusy(true); setError("");
    try {
      const result = await accept(token, password, details.existing_account ? null : name.trim(), csrf);
      setPassword(""); setRepeat("");
      done(result.email);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "Joining failed. Check your connection and try again.");
    } finally { setBusy(false); }
  }

  if (failure) return <><p className="error" role="alert">{failure}</p><button type="button" className="text-button" onClick={() => done(null)}>Go to sign in</button></>;
  if (!details) return <p className="muted" role="status">Checking your invite…</p>;
  return <>
    <p className="eyebrow">YOU'RE INVITED</p><h1>Join {details.company_name}</h1>
    <p className="muted">As <strong>{details.role}</strong>, signing in with <strong>{details.email}</strong>. This link expires {new Date(details.expires_at).toLocaleString()}.</p>
    <form onSubmit={submit} aria-label="Accept invite">
      {details.existing_account ? <>
        <p className="muted">You already have an account with this email. Enter its password to add this company to it.</p>
        <label>Your current password<input type="password" autoComplete="current-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
      </> : <>
        <label>Your name<input value={name} maxLength={160} onChange={event => setName(event.target.value)} /></label>
        <label>Choose a password (12+ characters)<input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
        <label>Repeat the password<input type="password" autoComplete="new-password" value={repeat} onChange={event => setRepeat(event.target.value)} /></label>
      </>}
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary full" disabled={busy}>{busy ? "Joining…" : "Join"}</button>
    </form>
  </>;
}
