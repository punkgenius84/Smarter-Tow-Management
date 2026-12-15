import { useEffect, useState } from "react";
import { ApiError, type RouteOption, type RouteOptions, type RouteStatus } from "./api";

export type RoutesApi = {
  status: (jobId: string) => Promise<RouteStatus>;
  lookup: (jobId: string) => Promise<RouteOptions>;
  choose: (jobId: string, token: string) => Promise<RouteStatus>;
};

const minutes = (value: number) => value >= 60 ? `${Math.floor(value / 60)} h ${value % 60} min` : `${value} min`;

function message(err: unknown): string {
  if (err instanceof ApiError && err.status === 429) return "Too many route lookups for now. Type the miles, or try again later.";
  return err instanceof Error ? err.message : "Routes couldn't be loaded.";
}

/**
 * Route choices from pickup to destination.
 *
 * - `estimate`: before a quote. Picking a route fills the estimate's loaded miles (sent as
 *   a routing estimate, replacing typed miles); nothing is recorded yet.
 * - `record`: after the quote, for the driver or dispatch. Picking records the route's
 *   miles once on the job. A difference from the quoted miles is shown for dispatch to
 *   approve when issuing the invoice.
 */
export function RoutePicker({ jobId, mode, api, forDriver = false, onPick }: {
  jobId: string;
  mode: "estimate" | "record";
  api: RoutesApi;
  forDriver?: boolean;
  onPick?: (option: RouteOption, providerLabel: string) => void;
}) {
  const [status, setStatus] = useState<RouteStatus | null>(null);
  const [options, setOptions] = useState<RouteOptions | null>(null);
  const [confirming, setConfirming] = useState<RouteOption | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    api.status(jobId).then(result => { if (live) setStatus(result); }).catch(() => { if (live) setStatus(null); });
    return () => { live = false; };
  }, [api, jobId]);

  if (!status || (!status.routing_available && !status.routed_miles)) return null;

  async function lookup() {
    setBusy(true); setError("");
    try { setOptions(await api.lookup(jobId)); } catch (err) { setError(message(err)); } finally { setBusy(false); }
  }

  async function record(option: RouteOption) {
    setBusy(true); setError("");
    try { setStatus(await api.choose(jobId, option.token)); setOptions(null); setConfirming(null); }
    catch (err) { setError(message(err)); }
    finally { setBusy(false); }
  }

  const recorded = status.routed_miles !== null;
  return <div className="route-picker" aria-label="Route miles">
    {recorded && <p className="muted">Route recorded: <strong>{status.routed_miles} mi</strong>{status.routed_by ? ` (${status.routed_by})` : ""}.</p>}
    {recorded && status.needs_approval && <p className="notice-box" role="status">
      {forDriver
        ? `This route is ${status.routed_miles} mi and the quote used ${status.quoted_miles} mi. Dispatch will check the difference before billing.`
        : `The route on this job is ${status.routed_miles} mi, but the quote used ${status.quoted_miles} mi. To bill the routed miles, choose "Routing estimate" as the miles source on the invoice; otherwise the driver's odometer miles are used.`}
    </p>}
    {!recorded && status.routing_available && !options && <button type="button" className="secondary" disabled={busy} onClick={lookup}>{busy ? "Finding routes…" : mode === "estimate" ? "Get route miles" : "Choose the route"}</button>}
    {options && <div className="route-options">
      <p className="fine-print">Routes from {options.provider_label}.{options.quoted_miles ? ` The quote used ${options.quoted_miles} mi.` : ""}</p>
      <ul>{options.options.map(option => <li key={option.token}>
        <span><strong>{option.miles} mi</strong> · {minutes(option.minutes)} · {option.summary}{option.differs_from_quote ? " · differs from the quote" : ""}</span>
        <button type="button" className="secondary" disabled={busy} onClick={() => mode === "estimate" ? (onPick?.(option, options.provider_label), setOptions(null)) : setConfirming(option)}>Use this route</button>
      </li>)}</ul>
      <button type="button" className="quiet-button" onClick={() => setOptions(null)}>Close</button>
    </div>}
    {confirming && <div className="notice-box" role="alertdialog" aria-label="Confirm route">
      <p>Record {confirming.miles} mi ({confirming.summary}) on this job? It's recorded once and can't be changed here.{confirming.differs_from_quote ? " It differs from the quote, so dispatch approves it at billing." : ""}</p>
      <button type="button" className="primary" disabled={busy} onClick={() => record(confirming)}>{busy ? "Saving…" : "Yes, record this route"}</button>
      <button type="button" className="quiet-button" disabled={busy} onClick={() => setConfirming(null)}>Pick another</button>
    </div>}
    {error && <p className="error" role="alert">{error}</p>}
  </div>;
}
