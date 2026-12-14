import { FormEvent, PointerEvent, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, type Attachment, type AttachmentInput } from "./api";

export type EvidenceApi = {
  list: () => Promise<Attachment[]>;
  add: (body: AttachmentInput) => Promise<Attachment>;
  contentUrl: (attachmentId: string) => string;
};

const MAX_EDGE = 1600;

/**
 * Re-encode a camera photo as a JPEG no larger than 1600 px on its long edge. Re-encoding
 * through a canvas also drops embedded metadata (EXIF), including the phone's GPS position.
 */
export async function prepareJpeg(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error("Choose a photo.");
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, MAX_EDGE / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale);
  canvas.height = Math.round(bitmap.height * scale);
  canvas.getContext("2d")?.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas.toDataURL("image/jpeg", 0.82).split(",", 2)[1];
}

/** Directions in the phone's map app. The address goes to the chosen map provider. */
export function directionsUrl(address: string): string {
  return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(address.trim())}`;
}

function failure(err: unknown, action: string): string {
  if (err instanceof ApiError) return err.status === 403 ? `Your role can't ${action}.` : err.message;
  return err instanceof Error && err.message ? err.message : `Couldn't ${action}. Check your connection and try again.`;
}

/** A finger/mouse signature pad. Returns PNG base64 via `exportPng`, or null when blank. */
function SignaturePad({ padRef }: { padRef: React.MutableRefObject<{ exportPng: () => string | null; clear: () => void } | null> }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const drawing = useRef(false);
  const inked = useRef(false);

  useEffect(() => {
    padRef.current = {
      exportPng: () => (inked.current && canvas.current ? canvas.current.toDataURL("image/png").split(",", 2)[1] : null),
      clear: () => {
        const c = canvas.current; const ctx = c?.getContext("2d");
        if (c && ctx) { ctx.clearRect(0, 0, c.width, c.height); }
        inked.current = false;
      }
    };
  }, [padRef]);

  function point(event: PointerEvent<HTMLCanvasElement>) {
    const rect = event.currentTarget.getBoundingClientRect();
    return { x: (event.clientX - rect.left) * (event.currentTarget.width / rect.width), y: (event.clientY - rect.top) * (event.currentTarget.height / rect.height) };
  }
  function down(event: PointerEvent<HTMLCanvasElement>) {
    const ctx = event.currentTarget.getContext("2d"); if (!ctx) return;
    drawing.current = true; event.currentTarget.setPointerCapture?.(event.pointerId);
    const p = point(event); ctx.lineWidth = 3; ctx.lineCap = "round"; ctx.strokeStyle = "#0b1220";
    ctx.beginPath(); ctx.moveTo(p.x, p.y);
  }
  function move(event: PointerEvent<HTMLCanvasElement>) {
    if (!drawing.current) return;
    const ctx = event.currentTarget.getContext("2d"); if (!ctx) return;
    const p = point(event); ctx.lineTo(p.x, p.y); ctx.stroke(); inked.current = true;
  }
  return <canvas ref={canvas} className="signature-pad" width={600} height={200} aria-label="Signature pad"
    onPointerDown={down} onPointerMove={move} onPointerUp={() => { drawing.current = false; }} onPointerLeave={() => { drawing.current = false; }} />;
}

/**
 * Photos and the customer signature for one job. Drivers (on their own job) and dispatchers
 * add evidence; anyone who can read the job sees it. Evidence is append-only on the server.
 */
export function JobEvidence({ evidence, canAdd, prepare = prepareJpeg }: {
  evidence: EvidenceApi;
  canAdd: boolean;
  prepare?: (file: File) => Promise<string>;
}) {
  const [rows, setRows] = useState<Attachment[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [caption, setCaption] = useState("");
  const [signer, setSigner] = useState("");
  const [signOpen, setSignOpen] = useState(false);
  const pad = useRef<{ exportPng: () => string | null; clear: () => void } | null>(null);

  const load = useCallback(async () => {
    try { setRows(await evidence.list()); setError(""); }
    catch (err) { setError(failure(err, "load photos")); }
    finally { setLoaded(true); }
  }, [evidence]);
  useEffect(() => { void load(); }, [load]);

  async function upload(body: AttachmentInput, done: string) {
    setBusy(true); setError(""); setNotice("");
    try {
      const row = await evidence.add(body);
      setRows(current => [...current, row]);
      setNotice(done);
      return true;
    } catch (err) { setError(failure(err, "save this")); return false; }
    finally { setBusy(false); }
  }

  async function takePhoto(file: File | undefined) {
    if (!file || busy) return;
    let data: string;
    try { data = await prepare(file); }
    catch (err) { setError(failure(err, "read that photo")); return; }
    if (await upload({ kind: "photo", content_type: "image/jpeg", data_base64: data, caption: caption.trim() || null }, "Photo saved.")) setCaption("");
  }

  async function saveSignature(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (busy) return;
    if (!signer.trim()) { setError("Enter the signer's name."); return; }
    const png = pad.current?.exportPng();
    if (!png) { setError("Have the customer sign in the box first."); return; }
    if (await upload({ kind: "signature", content_type: "image/png", data_base64: png, signer_name: signer.trim() }, "Signature saved.")) {
      setSigner(""); pad.current?.clear(); setSignOpen(false);
    }
  }

  const photos = rows.filter(row => row.kind === "photo");
  const signatures = rows.filter(row => row.kind === "signature");
  return <section className="job-evidence" aria-label="Photos and signature">
    <h3>Photos & signature</h3>
    {error && <p className="error" role="alert">{error}</p>}
    {notice && <p className="success-note" role="status">{notice}</p>}
    {canAdd && <div className="evidence-actions">
      <label>Photo note (optional)<input value={caption} maxLength={500} onChange={event => setCaption(event.target.value)} placeholder="e.g. damage on rear bumper" /></label>
      <label className="file-button">{busy ? "Saving…" : "Take or add photo"}
        <input type="file" accept="image/*" capture="environment" disabled={busy} onChange={event => { void takePhoto(event.target.files?.[0]); event.target.value = ""; }} /></label>
      {!signOpen && <button type="button" className="secondary" onClick={() => setSignOpen(true)}>Customer signature</button>}
    </div>}
    {canAdd && signOpen && <form className="signature-form" onSubmit={saveSignature} aria-label="Customer signature">
      <SignaturePad padRef={pad} />
      <label>Signer's name<input value={signer} maxLength={160} onChange={event => setSigner(event.target.value)} /></label>
      <div className="evidence-actions">
        <button type="button" className="quiet-button" onClick={() => pad.current?.clear()}>Clear</button>
        <button type="button" className="quiet-button" onClick={() => setSignOpen(false)}>Cancel</button>
        <button className="primary" disabled={busy}>Save signature</button>
      </div>
    </form>}
    {loaded && !rows.length && <p className="muted">No photos yet.</p>}
    {photos.length > 0 && <ul className="evidence-grid">{photos.map(row => <li key={row.id}>
      <a href={evidence.contentUrl(row.id)} target="_blank" rel="noreferrer"><img src={evidence.contentUrl(row.id)} alt={row.caption ?? "Job photo"} loading="lazy" /></a>
      <small>{row.caption ?? "Photo"} · {row.job_status.replaceAll("_", " ")} · {new Date(row.created_at).toLocaleTimeString()}</small>
    </li>)}</ul>}
    {signatures.map(row => <p key={row.id} className="signature-row">Signed by <strong>{row.signer_name}</strong> at {new Date(row.created_at).toLocaleString()} · <a href={evidence.contentUrl(row.id)} target="_blank" rel="noreferrer">view</a></p>)}
  </section>;
}
