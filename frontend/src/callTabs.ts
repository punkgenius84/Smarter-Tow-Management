/** The tabs over the Dispatching call list. */
export type CallTab = "active" | "completed" | "all";
export const CALL_TABS: Record<CallTab, string> = { active: "Current", completed: "Finished", all: "All" };
const FINISHED_STATUSES = new Set(["completed", "cancelled", "unable_to_service"]);
/** Which list a call shows in: current calls first, finished ones on their own tab. */
export function inCallTab(job: { status: string }, tab: CallTab): boolean {
  if (tab === "all") return true;
  return tab === "completed" ? FINISHED_STATUSES.has(job.status) : !FINISHED_STATUSES.has(job.status);
}
