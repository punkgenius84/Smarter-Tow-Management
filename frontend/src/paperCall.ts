/** Paper back-entry (issue #55): a call taken on the run sheet during an outage. */

export const PAPER_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000; // server: 7 days
export const PAPER_MAX_SKEW_MS = 2 * 60 * 1000; // server: 2 minutes
const PAPER_REF = /^[A-Za-z0-9][A-Za-z0-9 #._/:-]{0,39}$/;

export type PaperCallDraft = { enabled: boolean; receivedLocal: string; ref: string };
export const emptyPaperCall: PaperCallDraft = { enabled: false, receivedLocal: "", ref: "" };

/**
 * The extra fields for a paper call, or an error to show. `receivedLocal` is a
 * `datetime-local` value in the dispatcher's time zone; it's sent as a UTC instant.
 * The server repeats every check and stays authoritative.
 */
export function paperCallFields(draft: PaperCallDraft, now: Date = new Date()):
  { error: string } | { fields: { received_at?: string; paper_ref?: string } } {
  if (!draft.enabled) return { fields: {} };
  const ref = draft.ref.trim().replace(/\s+/g, " ");
  if (!draft.receivedLocal) return { error: "Enter the time the call was received, from the run sheet." };
  const received = new Date(draft.receivedLocal);
  if (Number.isNaN(received.getTime())) return { error: "That received time isn't a valid date and time." };
  if (received.getTime() > now.getTime() + PAPER_MAX_SKEW_MS) return { error: "The received time can't be in the future." };
  if (received.getTime() < now.getTime() - PAPER_MAX_AGE_MS) return { error: "Paper calls older than 7 days can't be entered here. Ask the owner how to record them." };
  if (!PAPER_REF.test(ref)) return { error: "Enter the run-sheet reference (for example \"2026-12-01 A-07\"): letters, digits, spaces and # . _ / : -, up to 40 characters." };
  return { fields: { received_at: received.toISOString(), paper_ref: ref } };
}

/** "Paper A-07 · received 9:12 AM" for a back-entered job; null for live intake. */
export function paperBadge(job: { paper_ref?: string | null }): string | null {
  return job.paper_ref ? `Paper ${job.paper_ref}` : null;
}
