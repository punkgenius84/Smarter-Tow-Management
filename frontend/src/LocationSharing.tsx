import { useEffect, useRef, useState } from "react";
import { ApiError } from "./api";

export type GeoLike = Pick<Geolocation, "watchPosition" | "clearWatch">;
export type LocationReport = { latitude: number; longitude: number; accuracy_m: number | null; recorded_at: string };

const SEND_EVERY_MS = 15_000;

/**
 * The driver's "share my location" switch. Off by default. While on, the browser's position
 * is sent at most every 15 s; the server accepts it only while the driver has an active job.
 * Browsers pause tracking when the page is closed or in the background; we say so plainly.
 */
export function LocationSharing({ report, geo, hasActiveJob }: {
  report: (body: LocationReport) => Promise<{ stored: boolean }>;
  geo: GeoLike | null;
  hasActiveJob: boolean;
}) {
  const [on, setOn] = useState(false);
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const lastSent = useRef(0);

  useEffect(() => {
    if (!on || !geo) return;
    const id = geo.watchPosition(position => {
      const now = Date.now();
      if (now - lastSent.current < SEND_EVERY_MS) return;
      lastSent.current = now;
      report({
        latitude: position.coords.latitude, longitude: position.coords.longitude,
        accuracy_m: Number.isFinite(position.coords.accuracy) ? position.coords.accuracy : null,
        recorded_at: new Date(position.timestamp || now).toISOString()
      }).then(() => { setError(""); setStatus(`Last shared ${new Date(now).toLocaleTimeString()}`); })
        .catch(err => {
          if (err instanceof ApiError && err.status === 422) { setOn(false); setStatus(""); setError(err.message); }
          else setError("Couldn't send your location; it will retry.");
        });
    }, failure => {
      setOn(false);
      setError(failure.code === 1 ? "Location permission was denied. Allow it in your browser settings to share." : "Your position isn't available right now.");
    }, { enableHighAccuracy: true, maximumAge: 10_000, timeout: 30_000 });
    return () => geo.clearWatch(id);
  }, [on, geo, report]);

  useEffect(() => { if (!hasActiveJob) setOn(false); }, [hasActiveJob]);

  if (!geo) return <p className="fine-print">This browser can't share location.</p>;
  return <section className="panel location-sharing" aria-label="Location sharing">
    <label className="check-row"><input type="checkbox" checked={on} disabled={!hasActiveJob} onChange={event => { setError(""); setStatus(event.target.checked ? "Waiting for your position…" : ""); lastSent.current = 0; setOn(event.target.checked); }} />
      Share my location with dispatch while I'm on this job</label>
    <p className="fine-print">{hasActiveJob ? "Only while this page is open and you have an active job. It stops when the job is done or you turn it off." : "Available once you accept a job."}</p>
    {status && <p className="muted" role="status">{status}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </section>;
}
