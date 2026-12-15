import { useState } from "react";
import type { Job } from "./api";
import { nextDriverStatus } from "./api";

const STATUS_LABELS: Record<string, string> = {
  new: "New", quoted: "Quoted", dispatched: "Dispatched", accepted: "Accepted by driver",
  en_route: "En route to pickup", on_scene: "On scene", loaded: "Loaded",
  en_route_to_dest: "En route to destination", at_dest: "At destination", completed: "Completed",
  on_hold: "On hold", cancelled: "Cancelled", unable_to_service: "Unable to service"
};
export const statusLabel = (status: string) => STATUS_LABELS[status] ?? status.replaceAll("_", " ");

const TERMINAL = new Set(["completed", "cancelled", "unable_to_service"]);
const UNABLE_FROM = new Set(["on_scene", "loaded", "en_route_to_dest"]);
const RETURNABLE = new Set(["dispatched", "accepted"]);

/** True when the job is at its last field step: the drop-off (tow) or on scene (roadside). */
export function atFinishLine(job: Job): boolean {
  return nextDriverStatus(job) === "completed";
}

/** The wrap-up checklist shown once a job is at its last field step. */
export function FinishSteps({ job, forDriver = false }: { job: Job; forDriver?: boolean }) {
  if (!atFinishLine(job)) return null;
  const towing = job.status === "at_dest";
  return <div className="finish-steps" aria-label="Finish this job">
    <h3>Finish this job</h3>
    <ol>
      {towing && <li>Record the drop-off odometer{forDriver ? "" : " (Measurements)"}.</li>}
      <li>Take photos and the customer signature (Photos &amp; signature{forDriver ? " below" : ""}).</li>
      {!forDriver && <li>Issue the final invoice (Invoice).</li>}
      {!forDriver && <li>Record the payment if the customer paid (Payments).</li>}
      <li>Mark the job completed.</li>
    </ol>
  </div>;
}

type Props = {
  job: Job;
  busy: boolean;
  change: (job: Job, toStatus: string, reason: string) => Promise<boolean>;
};

/**
 * Dispatch-side status controls for a job after it's dispatched. Moving a driver's job
 * forward from the office is recorded as "on behalf of the driver" and needs a reason
 * (the server enforces this). Only the driver can accept a job.
 */
export function JobStatusControls({ job, busy, change }: Props) {
  const [reason, setReason] = useState("");
  const [confirmCancel, setConfirmCancel] = useState(false);
  if (TERMINAL.has(job.status) || job.status === "new" || job.status === "quoted") {
    return TERMINAL.has(job.status)
      ? <p className="fine-print">This job is {statusLabel(job.status).toLowerCase()} and closed.</p>
      : null;
  }
  const hasReason = reason.trim().length > 0;
  const next = job.status === "on_hold" ? null : nextDriverStatus(job);
  const run = async (to: string) => {
    if (await change(job, to, reason.trim())) { setReason(""); setConfirmCancel(false); }
  };
  return <div className="workflow-step job-status-controls">
    <h3>Job status: {statusLabel(job.status)}</h3>
    <FinishSteps job={job} />
    {job.status === "dispatched" && <p className="fine-print">Waiting for the driver to accept. Only the driver can accept a job.</p>}
    <label className="span-two">Reason<input value={reason} onChange={event => setReason(event.target.value)} maxLength={500}
      placeholder="Needed when you update a driver's job, cancel, or send it back" /></label>
    <div className="assignment-actions">
      {next && next !== "accepted" && <button type="button" className="primary" disabled={busy || !hasReason} onClick={() => run(next)}>
        Mark {statusLabel(next).toLowerCase()} for the driver</button>}
      {job.status === "on_hold" && job.held_from_status && <button type="button" className="primary" disabled={busy} onClick={() => run(job.held_from_status!)}>
        Resume ({statusLabel(job.held_from_status).toLowerCase()})</button>}
      {job.status !== "on_hold" && <button type="button" className="secondary" disabled={busy} onClick={() => run("on_hold")}>Put on hold</button>}
      {RETURNABLE.has(job.status) && <button type="button" className="secondary" disabled={busy || !hasReason} onClick={() => run("quoted")}>Send back to the queue</button>}
      {UNABLE_FROM.has(job.status) && <button type="button" className="secondary" disabled={busy || !hasReason} onClick={() => run("unable_to_service")}>Unable to service</button>}
      {!confirmCancel
        ? <button type="button" className="danger" disabled={busy || !hasReason} onClick={() => setConfirmCancel(true)}>Cancel job</button>
        : <><button type="button" className="danger" disabled={busy || !hasReason} onClick={() => run("cancelled")}>Yes, cancel this job</button>
          <button type="button" className="quiet-button" onClick={() => setConfirmCancel(false)}>Keep it</button></>}
    </div>
    {next && next !== "accepted" && !hasReason && <p className="fine-print">Add a reason to update the job for the driver. It goes in the job history.</p>}
  </div>;
}
