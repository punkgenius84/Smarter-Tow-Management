import "leaflet/dist/leaflet.css";
import { useEffect, useRef, useState } from "react";
import { ApiError, type LiveLocation } from "./api";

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

/** Dispatch's live view of drivers sharing their location (latest point, last 30 minutes). */
export function LiveMap({ load }: { load: () => Promise<LiveLocation[]> }) {
  const holder = useRef<HTMLDivElement>(null);
  const map = useRef<import("leaflet").Map | null>(null);
  const layer = useRef<import("leaflet").LayerGroup | null>(null);
  const [rows, setRows] = useState<LiveLocation[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    let live = true;
    const tick = () => load().then(result => { if (live) { setRows(result); setError(""); } })
      .catch(err => { if (live) setError(err instanceof ApiError && err.status === 403 ? "Your role can't see live driver locations." : "Live locations couldn't be loaded."); });
    void tick();
    const id = window.setInterval(tick, POLL_MS);
    return () => { live = false; window.clearInterval(id); };
  }, [load]);

  useEffect(() => {
    if (!rows.length) {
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
        map.current = L.map(holder.current, { zoomControl: true }).setView([rows[0].latitude, rows[0].longitude], 12);
        L.tileLayer(TILE_URL, { attribution: ATTRIBUTION, maxZoom: 19 }).addTo(map.current);
        layer.current = L.layerGroup().addTo(map.current);
      }
      layer.current?.clearLayers();
      const bounds: [number, number][] = [];
      for (const row of rows) {
        bounds.push([row.latitude, row.longitude]);
        L.circleMarker([row.latitude, row.longitude], { radius: 9, color: themeColor("--accent", "#42c4b5"), fillOpacity: 0.85 })
          .bindTooltip(`${row.display_name} · job #${row.job_number} (${row.job_status.replaceAll("_", " ")}) · ${ageLabel(row.received_at)}`)
          .addTo(layer.current!);
      }
      if (bounds.length > 1) map.current.fitBounds(bounds, { padding: [30, 30], maxZoom: 14 });
    });
    return () => { cancelled = true; };
  }, [rows]);

  useEffect(() => () => { map.current?.remove(); map.current = null; }, []);

  return <section className="panel map-panel"><p className="eyebrow">FLEET VIEW</p><h2>Live drivers</h2>
    {error && <p className="error" role="alert">{error}</p>}
    {!rows.length ? <><p className="muted">No driver is sharing a location right now. Drivers turn sharing on from their phone while on a job.</p>
      <div className="map-placeholder">Positions appear here within a minute of a driver sharing.</div></>
      : <>
        <div ref={holder} className="live-map" role="img" aria-label="Map of drivers sharing their location" />
        <ul className="live-list">{rows.map(row => <li key={row.driver_id}><strong>{row.display_name}</strong> · job #{row.job_number} · {row.job_status.replaceAll("_", " ")} · {ageLabel(row.received_at)}{row.accuracy_m !== null ? ` · ±${row.accuracy_m} m` : ""}</li>)}</ul>
      </>}
    <p className="fine-print">Pickup and drop-off pins need address lookup (geocoding), which isn't connected yet.</p>
  </section>;
}
