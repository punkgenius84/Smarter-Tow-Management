/**
 * Names for the idempotency keys App keeps per pending action (issue #52).
 *
 * App holds one random key per action name until the action succeeds (or the server
 * rejects the request), so a retry of the *same* request reuses its key and the server
 * returns the original record instead of creating a duplicate. The name includes the
 * request's content: if the user edits the request before retrying, it gets a new key
 * instead of a 409 for reusing the old one with a different payload.
 */
const stable = (value: unknown): string => JSON.stringify(value, (_key, item) =>
  item && typeof item === "object" && !Array.isArray(item)
    ? Object.fromEntries(Object.entries(item as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)))
    : item);

export const customerActionName = (companyId: string, body: unknown) => `create-customer:${companyId}:${stable(body)}`;
export const noteActionName = (companyId: string, jobId: string, note: string) => `add-note:${companyId}:${jobId}:${stable(note)}`;
export const estimateActionName = (companyId: string, jobId: string, body: unknown) => `send-estimate:${companyId}:${jobId}:${stable(body)}`;
