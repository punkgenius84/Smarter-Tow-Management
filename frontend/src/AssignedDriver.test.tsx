import { describe, expect, it } from "vitest";
import type { Driver, JobAssignment, Truck } from "./api";
import { AssignedDriver } from "./AssignedDriver";
import { render } from "./testDom";

const driver: Driver = { id: "d1", membership_id: "m1", display_name: "Dee Driver", duty_status: "on_duty", phone: "+13525550142", can_operate_light: true, can_operate_medium: false, can_operate_heavy: false };
const truck = { id: "t1", unit_number: "D-101", truck_class: "light", body_type: "rollback", status: "in_service" } as Truck;
const assignment: JobAssignment = { id: "a1", job_id: "j1", driver_id: "d1", truck_id: "t1", state: "active", queue_position: null };

describe("AssignedDriver", () => {
  it("shows the driver, truck and a tap-to-call link", () => {
    const view = render(<AssignedDriver assignment={assignment} drivers={[driver]} trucks={[truck]} />);
    expect(view.textContent).toContain("Driver: Dee Driver on D-101");
    const call = view.querySelector("a.call-driver") as HTMLAnchorElement;
    expect(call.getAttribute("href")).toBe("tel:+13525550142");
    expect(call.textContent).toBe("Call (352) 555-0142");
  });

  it("says when no phone is on file, and marks a queued call", () => {
    const view = render(<AssignedDriver assignment={{ ...assignment, state: "queued" }} drivers={[{ ...driver, phone: null }]} trucks={[truck]} />);
    expect(view.textContent).toContain("Queued for Dee Driver");
    expect(view.textContent).toContain("No phone on file");
    expect(view.querySelector("a")).toBeNull();
  });

  it("shows nothing when nobody is assigned", () => {
    const view = render(<AssignedDriver assignment={null} drivers={[driver]} trucks={[truck]} />);
    expect(view.textContent).toBe("");
  });
});
