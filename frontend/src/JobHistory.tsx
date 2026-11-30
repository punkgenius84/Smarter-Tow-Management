import type { JobEvent } from "./api";

const label = (value: string) => value.replaceAll("_", " ");

export function describeEvent(event: JobEvent): string {
  if (event.from_status || event.to_status) {
    return `Status ${event.from_status ? label(event.from_status) : "—"} → ${event.to_status ? label(event.to_status) : "—"}`;
  }
  const note = event.payload?.note;
  if (event.event_type === "note_added" && typeof note === "string") return `Note: ${note}`;
  return label(event.event_type);
}

export function JobHistoryList({ events, loading, failed }: { events: JobEvent[]; loading: boolean; failed: boolean }) {
  if (loading) return <p className="muted" role="status">Loading job history…</p>;
  if (failed) return <p className="error" role="alert">Job history could not be loaded. Close and reopen the job to try again.</p>;
  if (!events.length) return <p className="muted">No history recorded for this job yet.</p>;
  return <ol className="job-history">
    {[...events].sort((a, b) => a.seq - b.seq).map(event => <li key={event.id}>
      <time dateTime={event.occurred_at}>{new Date(event.occurred_at).toLocaleString()}</time> · {describeEvent(event)}
    </li>)}
  </ol>;
}
