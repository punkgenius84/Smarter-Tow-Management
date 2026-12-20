import { FormEvent, useState } from "react";
import { ApiError } from "./api";

const MIN_PASSWORD_CHARS = 12;

function message(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const wait = err.retryAfterSeconds > 0 ? ` Try again in ${err.retryAfterSeconds} seconds.` : "";
    return `${err.message}${wait}`;
  }
  return fallback;
}

/**
 * "Forgot your password?" on the sign-in screen. The server always gives the same answer,
 * whether or not the address has an account, so this screen says the same thing either way.
 */
export function ForgotPassword({ preAuth, request, back }: {
  preAuth: () => Promise<string>;
  request: (email: string, preAuth: string) => Promise<{ detail: string }>;
  back: () => void;
}) {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState("");
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy || !email.trim()) return;
    setBusy(true); setError("");
    try {
      const result = await request(email.trim(), await preAuth());
      setSent(result.detail);
    } catch (err) {
      setError(message(err, "That didn't go through. Check your connection and try again."));
    } finally { setBusy(false); }
  }

  return <>
    <p className="eyebrow">PASSWORD HELP</p><h1>Reset your password.</h1>
    {sent ? <>
      <p className="success-note" role="status">{sent}</p>
      <p className="muted">The link works for 30 minutes. Check your spam folder if it doesn't arrive in a few minutes.</p>
    </> : <>
      <p className="muted">Enter the email address you sign in with, and we'll email you a link to choose a new password.</p>
      <form onSubmit={submit} aria-label="Reset password">
        <label>Email address<input type="email" autoComplete="username" value={email} onChange={event => setEmail(event.target.value)} required /></label>
        {error && <p className="error" role="alert">{error}</p>}
        <button className="primary full" disabled={busy || !email.trim()}>{busy ? "Sending…" : "Email me a reset link"}</button>
      </form>
    </>}
    <button type="button" className="text-button subdued" onClick={back}>Back to sign in</button>
  </>;
}

/** The page a reset link opens: choose a new password, then go to sign in. */
export function ResetPassword({ token, preAuth, complete, done }: {
  token: string;
  preAuth: () => Promise<string>;
  complete: (token: string, newPassword: string, preAuth: string) => Promise<{ detail: string }>;
  done: (notice: string) => void;
}) {
  const [password, setPassword] = useState("");
  const [repeat, setRepeat] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (password.length < MIN_PASSWORD_CHARS) { setError(`Choose a password of at least ${MIN_PASSWORD_CHARS} characters.`); return; }
    if (password !== repeat) { setError("The passwords don't match."); return; }
    setBusy(true); setError("");
    try {
      const result = await complete(token, password, await preAuth());
      setPassword(""); setRepeat("");
      done(result.detail);
    } catch (err) {
      setError(message(err, "That didn't go through. Check your connection and try again."));
    } finally { setBusy(false); }
  }

  return <>
    <p className="eyebrow">PASSWORD HELP</p><h1>Choose a new password.</h1>
    <p className="muted">This signs you out on every device. If you use an authenticator app, you'll still need it to sign in.</p>
    <form onSubmit={submit} aria-label="Choose a new password">
      <label>New password (12+ characters)<input type="password" autoComplete="new-password" value={password} onChange={event => setPassword(event.target.value)} /></label>
      <label>Repeat the new password<input type="password" autoComplete="new-password" value={repeat} onChange={event => setRepeat(event.target.value)} /></label>
      {error && <p className="error" role="alert">{error}</p>}
      <button className="primary full" disabled={busy}>{busy ? "Saving…" : "Save new password"}</button>
    </form>
    <button type="button" className="text-button subdued" onClick={() => done("")}>Back to sign in</button>
  </>;
}

/**
 * The page a verification link opens. It waits for a click instead of verifying on load,
 * so a mail scanner that opens links can't use up the link.
 */
export function VerifyEmailLink({ token, preAuth, verify, done }: {
  token: string;
  preAuth: () => Promise<string>;
  verify: (token: string, preAuth: string) => Promise<{ detail: string }>;
  done: (notice: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function confirm() {
    if (busy) return;
    setBusy(true); setError("");
    try {
      const result = await verify(token, await preAuth());
      done(result.detail);
    } catch (err) {
      setError(message(err, "That didn't go through. Check your connection and try again."));
    } finally { setBusy(false); }
  }

  return <>
    <p className="eyebrow">ACCOUNT EMAIL</p><h1>Verify your email address.</h1>
    <p className="muted">A verified email lets you recover your approval PIN by email.</p>
    {error && <p className="error" role="alert">{error}</p>}
    <button type="button" className="primary full" disabled={busy} onClick={confirm}>{busy ? "Verifying…" : "Verify my email"}</button>
    <button type="button" className="text-button subdued" onClick={() => done("")}>Back to sign in</button>
  </>;
}

/** On the security page: whether the account's email is verified, and a way to send the link. */
export function EmailVerificationPanel({ email, verified, request }: {
  email: string;
  verified: boolean;
  request: () => Promise<{ detail: string }>;
}) {
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  async function send() {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { setNotice((await request()).detail); }
    catch (err) { setError(message(err, "That didn't go through. Check your connection and try again.")); }
    finally { setBusy(false); }
  }

  return <section className="panel security-panel" aria-label="Account email">
    <div className="section-title"><div><p className="eyebrow">ACCOUNT EMAIL</p><h2>Email address</h2>
      <p className="muted">Password reset links and approval PIN codes go to this address.</p></div></div>
    <p className="security-status">{email} · <strong>{verified ? "Verified" : "Not verified"}</strong></p>
    {!verified && !notice && <button type="button" className="secondary" disabled={busy} onClick={send}>{busy ? "Sending…" : "Send verification email"}</button>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
