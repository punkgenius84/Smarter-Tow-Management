import { describe, expect, it, vi } from "vitest";
import type { Driver, Job, JobAssignment, Truck } from "./api";

// Every API call the test doesn't answer stays pending, so the rest of the app just shows
// its loading state. Only the calls this flow needs are answered.
const answers: Record<string, (...args: unknown[]) => unknown> = {};
vi.mock("./api", async importOriginal => {
  const actual = await importOriginal<typeof import("./api")>();
  const api = new Proxy({}, {
    get: (_target, name: string) => answers[name] ?? (() => new Promise(() => undefined))
  });
  return { ...actual, api };
});

import App from "./App";
import { byLabel, change, click, render, settle } from "./testDom";

const job: Job = {
  id: "j1", number: 42, version: 3, source: "phone", service_type: "lockout", status: "quoted", urgency: "standard",
  pickup_address: "1 Main St", pickup_notes: null, destination_address: null, destination_notes: null, created_at: "2026-12-20T14:00:00Z"
};
const driver: Driver = { id: "d1", membership_id: "m1", display_name: "Dee Driver", duty_status: "on_duty", phone: "+13525550142", can_operate_light: true, can_operate_medium: false, can_operate_heavy: false };
const truck = { id: "t1", unit_number: "D-101", truck_class: "light", body_type: "rollback", status: "in_service" } as Truck;
const queued: JobAssignment = { id: "a1", job_id: "j1", driver_id: "d1", truck_id: "t1", state: "queued", queue_position: 1 };

describe("App: assigned driver on the job panel", () => {
  it("shows the driver after an assignment that only joins the driver's queue", async () => {
    let assigned: JobAssignment | null = null;
    Object.assign(answers, {
      me: async () => ({ user_id: "u1", email: "disp@example.com", csrf_token: "csrf" }),
      companies: async () => [{ company_id: "c1", membership_id: "m0", name: "Demo Towing", timezone: "America/New_York" }],
      jobs: async () => [job],
      drivers: async () => [driver],
      trucks: async () => [truck],
      jobAssignment: vi.fn(async () => assigned),
      assignJob: vi.fn(async () => { assigned = queued; return queued; })
    });
    const view = render(<App />);
    await settle(); await settle(); await settle();
    click(view.querySelector("button[aria-label='Open call 42']")!);
    await settle();
    expect(view.querySelector(".assigned-driver")).toBeNull();
    change(byLabel<HTMLSelectElement>(view, "On-duty driver"), "d1");
    change(byLabel<HTMLSelectElement>(view, "Truck in service"), "t1");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Assign and dispatch")!);
    await settle(); await settle();
    expect(view.textContent).toContain("Assignment added to the driver's queue");
    // The job's version and status didn't change, but the panel still shows who has it.
    expect(view.querySelector(".assigned-driver")?.textContent).toContain("Queued for Dee Driver on D-101");
    expect(view.querySelector("a.call-driver")?.getAttribute("href")).toBe("tel:+13525550142");
  });
});
