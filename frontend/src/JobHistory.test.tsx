import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { JobEvent } from "./api";
import { describeEvent, JobHistoryList } from "./JobHistory";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const event = (seq: number, event_type: string, extra: Partial<JobEvent> = {}): JobEvent => ({
  id: `e${seq}`, seq, event_type, from_status: null, to_status: null, actor_user_id: null,
  occurred_at: "2026-11-30T12:00:00Z", reported_at: null, payload: {}, ...extra
});

let container: HTMLDivElement;
let root: Root;
beforeEach(() => { container = document.createElement("div"); document.body.append(container); root = createRoot(container); });
afterEach(() => { act(() => root.unmount()); container.remove(); });

const show = (props: Parameters<typeof JobHistoryList>[0]) => act(() => root.render(<JobHistoryList {...props} />));

describe("JobHistoryList", () => {
  it("shows a loading state", () => {
    show({ events: [], loading: true, failed: false });
    expect(container.querySelector("[role=status]")?.textContent).toContain("Loading job history");
  });

  it("shows an error state instead of an empty list", () => {
    show({ events: [], loading: false, failed: true });
    expect(container.querySelector("[role=alert]")?.textContent).toContain("could not be loaded");
    expect(container.textContent).not.toContain("No history");
  });

  it("shows an empty state", () => {
    show({ events: [], loading: false, failed: false });
    expect(container.textContent).toContain("No history recorded for this job yet.");
  });

  it("lists events oldest first", () => {
    show({
      events: [
        event(3, "note_added", { payload: { note: "Gate code 1234" } }),
        event(1, "job_created"),
        event(2, "status_changed", { from_status: "new", to_status: "quoted" })
      ],
      loading: false, failed: false
    });
    const items = [...container.querySelectorAll("li")].map(item => item.textContent ?? "");
    expect(items).toHaveLength(3);
    expect(items[0]).toContain("job created");
    expect(items[1]).toContain("Status new → quoted");
    expect(items[2]).toContain("Note: Gate code 1234");
  });

  it("renders note text as text, not HTML", () => {
    show({ events: [event(1, "note_added", { payload: { note: "<img src=x onerror=alert(1)>" } })], loading: false, failed: false });
    expect(container.querySelector("img")).toBeNull();
    expect(container.textContent).toContain("<img src=x onerror=alert(1)>");
  });
});

describe("describeEvent", () => {
  it("falls back to the event type when a payload is missing or unexpected", () => {
    expect(describeEvent(event(1, "note_added", { payload: { note: 42 } }))).toBe("note added");
    expect(describeEvent(event(1, "invoice_issued"))).toBe("invoice issued");
  });
});
