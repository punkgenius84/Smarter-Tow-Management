import "leaflet/dist/leaflet.css";
import { useEffect, useRef, useState } from "react";
import { ApiError, type Job, type LiveLocation } from "./api";

/** A color from theme.css, so map pins follow the color scheme. */
function themeColor(name: string, fallback: string): string {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
}

// OpenStreetMap's public tiles: fine for light, attributed use. A busy production site should
// set VITE_MAP_TILE_URL to a commercial tile provider (see docs/DEV_TESTING.md).
const TILE_URL = import.meta.env.VITE_MAP_TILE_URL || "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const ATTRIBUTION = import.meta.env.VITE_MAP_ATTRIBUTION || "&copy; OpenStreetMap contributors";
const POLL_MS = 20_000;

export function ageLabel(iso: string, now = Date.now()): string {
  const minutes = Math.max(0, Math.round((now - new Date(iso).getTime()) / 60_000));
  return minutes < 1 ? "just now" : `${minutes} min ago`;
}

/** A tooltip body that shows ``text`` as plain text. Leaflet renders a string as HTML, and
 * these labels hold names and addresses that users typed, so they go in as a text node. */
export function tooltipContent(text: string): HTMLElement {
  const el = document.createElement("span");
  el.textContent = text;
  return el;
}

export type JobPin = { key: string; jobNumber: number; kind: "pickup" | "destination"; address: string; status: string; lat: number; lng: number };

const CLOSED = new Set(["completed", "cancelled", "unable_to_service"]);

/** Pickup and destination pins for open calls whose addresses have been placed on the map. */
export function jobPins(jobs: Job[]): JobPin[] {
  const pins: JobPin[] = [];
  for (const job of jobs) {
    if (CLOSED.has(job.status)) continue;
    const spots: [JobPin["kind"], string | null, string | null | undefined, string | null | undefined][] = [
      ["pickup", job.pickup_address, job.pickup_lat, job.pickup_lng],
      ["destination", job.destination_address, job.destination_lat, job.destination_lng]
    ];
    for (const [kind, address, lat, lng] of spots) {
      if (!address || lat == null || lng == null) continue;
      const point = { lat: Number(lat), lng: Number(lng) };
      if (!Number.isFinite(point.lat) || !Number.isFinite(point.lng)) continue;
      pins.push({ key: `${job.id}:${kind}`, jobNumber: job.number, kind, address, status: job.status, ...point });
    }
  }
  return pins;
}

/** Dispatch's live view: drivers sharing their location (latest point, last 30 minutes) and open calls' pickup and drop-off pins. */
export function LiveMap({ load, jobs = [] }: { load: () => Promise<LiveLocation[]>; jobs?: Job[] }) {
  const holder = useRef<HTMLDivElement>(null);
  const map = useRef<import("leaflet").Map | null>(null);
  const layer = useRef<import("leaflet").LayerGroup | null>(null);
  const [rows, setRows] = useState<LiveLocation[]>([]);
  const [error, setError] = useState("");
  const pins = jobPins(jobs);
  const pinKey = pins.map(pin => `${pin.key}@${pin.lat},${pin.lng}`).join("|");
  const shown = rows.length > 0 || pins.length > 0;

  useEffect(() => {
    let live = true;
    const tick = () => load().then(result => { if (live) { setRows(result); setError(""); } })
      .catch(err => { if (live) setError(err instanceof ApiError && err.status === 403 ? "Your role can't see live driver locations." : "Live locations couldn't be loaded."); });
    void tick();
    const id = window.setInterval(tick, POLL_MS);
    return () => { live = false; window.clearInterval(id); };
  }, [load]);

  useEffect(() => {
    if (!shown) {
      // The map's container unmounts with the empty state: drop the Leaflet instance so the
      // next non-empty result builds a fresh map in the new container.
      map.current?.remove(); map.current = null; layer.current = null;
      return;
    }
    if (!holder.current) return;
    let cancelled = false;
    void import("leaflet").then(L => {
      if (cancelled || !holder.current) return;
      if (map.current && map.current.getContainer() !== holder.current) {
        map.current.remove(); map.current = null; layer.current = null;
      }
      if (!map.current) {
        const first: [number, number] = rows.length ? [rows[0].latitude, rows[0].longitude] : [pins[0].lat, pins[0].lng];
        map.current = L.map(holder.current, { zoomControl: true }).setView(first, 12);
        L.tileLayer(TILE_URL, { attribution: ATTRIBUTION, maxZoom: 19 }).addTo(map.current);
        layer.current = L.layerGroup().addTo(map.current);
      }
      layer.current?.clearLayers();
      const bounds: [number, number][] = [];
      for (const row of rows) {
        bounds.push([row.latitude, row.longitude]);
        L.circleMarker([row.latitude, row.longitude], { radius: 9, color: themeColor("--accent", "#42c4b5"), fillOpacity: 0.85 })
          .bindTooltip(tooltipContent(`${row.display_name} · job #${row.job_number} (${row.job_status.replaceAll("_", " ")}) · ${ageLabel(row.received_at)}`))
          .addTo(layer.current!);
      }
      for (const pin of pins) {
        bounds.push([pin.lat, pin.lng]);
        const color = pin.kind === "pickup" ? themeColor("--warning", "#f97316") : themeColor("--silver", "#c3c6cb");
        L.circleMarker([pin.lat, pin.lng], { radius: 7, color, fillOpacity: 0.6 })
          .bindTooltip(tooltipContent(`Call #${pin.jobNumber} ${pin.kind === "pickup" ? "pickup" : "drop-off"} (${pin.status.replaceAll("_", " ")}): ${pin.address}`))
          .addTo(layer.current!);
      }
      if (bounds.length > 1) map.current.fitBounds(bounds, { padding: [30, 30], maxZoom: 14 });
    });
    return () => { cancelled = true; };
    // pinKey stands for pins: redraw only when a pin moves, not on every job refresh.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, pinKey, shown]);

  useEffect(() => () => { map.current?.remove(); map.current = null; }, []);

  return <section className="panel map-panel"><p className="eyebrow">FLEET VIEW</p><h2>Live drivers and calls</h2>
    {error && <p className="error" role="alert">{error}</p>}
    {!rows.length && <p className="muted">No driver is sharing a location right now. Drivers turn sharing on from their phone while on a job.</p>}
    {!shown ? <div className="map-placeholder">Positions appear here within a minute of a driver sharing, and open calls show once their addresses are on the map.</div>
      : <>
        <div ref={holder} className="live-map" role="img" aria-label="Map of drivers sharing their location and open calls" />
        {pins.length > 0 && <p className="fine-print map-legend"><span className="legend-dot legend-driver" /> Driver <span className="legend-dot legend-pickup" /> Pickup <span className="legend-dot legend-destination" /> Drop-off</p>}
        <ul className="live-list">{rows.map(row => <li key={row.driver_id}><strong>{row.display_name}</strong> · job #{row.job_number} · {row.job_status.replaceAll("_", " ")} · {ageLabel(row.received_at)}{row.accuracy_m !== null ? ` · ±${row.accuracy_m} m` : ""}</li>)}</ul>
      </>}
  </section>;
}
