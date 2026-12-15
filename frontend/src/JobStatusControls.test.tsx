import { describe, expect, it, vi } from "vitest";
import type { Job } from "./api";
import { FinishSteps, JobStatusControls } from "./JobStatusControls";
import { change, render, settle } from "./testDom";

const job = (extra: Partial<Job> = {}): Job => ({
  id: "j1", number: 7, version: 3, source: "phone", service_type: "tow", status: "at_dest",
  urgency: null, pickup_address: "1 Main St", pickup_notes: null, destination_address: "Yard",
  destination_notes: null, created_at: "2026-12-14T12:00:00Z", ...extra
} as Job);

const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent?.includes(text)) as HTMLButtonElement | undefined;

describe("JobStatusControls", () => {
  it("lets dispatch complete a job at the destination once a reason is given", async () => {
    const spy = vi.fn().mockResolvedValue(true);
    const root = render(<JobStatusControls job={job()} busy={false} change={spy} />);
    expect(root.textContent).toContain("Finish this job");
    const complete = button(root, "Mark completed for the driver")!;
    expect(complete.disabled).toBe(true);
    change(root.querySelector("input")!, "Driver's phone died");
    expect(button(root, "Mark completed for the driver")!.disabled).toBe(false);
    button(root, "Mark completed for the driver")!.click();
    await settle();
    expect(spy).toHaveBeenCalledWith(expect.objectContaining({ id: "j1" }), "completed", "Driver's phone died");
  });

  it("walks every field step forward", () => {
    const steps: [string, string][] = [["en_route", "on scene"], ["on_scene", "loaded"], ["loaded", "en route to destination"], ["en_route_to_dest", "at destination"]];
    for (const [status, label] of steps) {
      const root = render(<JobStatusControls job={job({ status })} busy={false} change={vi.fn()} />);
      expect(button(root, `Mark ${label} for the driver`)).toBeTruthy();
    }
  });

  it("never offers to accept for the driver", () => {
    const root = render(<JobStatusControls job={job({ status: "dispatched" })} busy={false} change={vi.fn()} />);
    expect(root.textContent).toContain("Only the driver can accept");
    expect(button(root, "accepted")).toBeUndefined();
    expect(button(root, "Send back to the queue")).toBeTruthy();
  });

  it("resumes a held job to where it was", async () => {
    const spy = vi.fn().mockResolvedValue(true);
    const root = render(<JobStatusControls job={job({ status: "on_hold", held_from_status: "loaded" })} busy={false} change={spy} />);
    expect(button(root, "Put on hold")).toBeUndefined();
    button(root, "Resume (loaded)")!.click();
    await settle();
    expect(spy).toHaveBeenCalledWith(expect.anything(), "loaded", "");
  });

  it("asks before cancelling", async () => {
    const spy = vi.fn().mockResolvedValue(true);
    const root = render(<JobStatusControls job={job({ status: "en_route" })} busy={false} change={spy} />);
    change(root.querySelector("input")!, "Customer called it off");
    button(root, "Cancel job")!.click();
    await settle();
    expect(spy).not.toHaveBeenCalled();
    button(root, "Yes, cancel this job")!.click();
    await settle();
    expect(spy).toHaveBeenCalledWith(expect.anything(), "cancelled", "Customer called it off");
  });

  it("shows closed jobs as closed with no buttons", () => {
    const root = render(<JobStatusControls job={job({ status: "completed" })} busy={false} change={vi.fn()} />);
    expect(root.querySelectorAll("button").length).toBe(0);
    expect(root.textContent).toContain("closed");
  });

  it("finishes a roadside job from on scene", () => {
    const root = render(<JobStatusControls job={job({ service_type: "jump_start", status: "on_scene" })} busy={false} change={vi.fn()} />);
    expect(button(root, "Mark completed for the driver")).toBeTruthy();
    expect(root.textContent).not.toContain("drop-off odometer");
  });
});

describe("FinishSteps", () => {
  it("shows the driver only their own steps", () => {
    const root = render(<FinishSteps job={job()} forDriver />);
    expect(root.textContent).toContain("drop-off odometer");
    expect(root.textContent).not.toContain("invoice");
  });
  it("is hidden before the last step", () => {
    const root = render(<FinishSteps job={job({ status: "loaded" })} />);
    expect(root.textContent).toBe("");
  });
});
