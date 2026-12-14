import { describe, expect, it, vi } from "vitest";
import { ApiError, type FleetReminder, type TruckUpkeep } from "./api";
import { FleetReminders, parseCost, TruckUpkeepPanel, type UpkeepApi } from "./FleetUpkeep";
import { byLabel, change, click, render, settle } from "./testDom";

const UPKEEP: TruckUpkeep = {
  truck: { id: "t1", unit_number: "D-101", truck_class: "light", body_type: "rollback", status: "out_of_service" },
  inspections: [{ id: "i1", kind: "pre_trip", odometer: 48210, notes: null, inspected_by: "Dee", created_at: "2026-12-14T12:00:00Z",
    items: [{ item: "brakes", ok: false, note: "Soft", severity: "out_of_service" }, { item: "lights", ok: true }] }],
  defects: [
    { id: "d1", inspection_id: "i1", item: "brakes", description: "Soft pedal", severity: "out_of_service", reported_by: "Dee",
      created_at: "2026-12-14T12:00:00Z", resolved_at: null, resolved_by: null, resolution_note: null },
    { id: "d2", inspection_id: null, item: null, description: "Strap frayed", severity: "minor", reported_by: "Dee",
      created_at: "2026-12-10T12:00:00Z", resolved_at: "2026-12-11T12:00:00Z", resolved_by: "Olivia", resolution_note: "New strap" }
  ],
  maintenance: [{ id: "m1", performed_on: "2026-12-01", work: "Oil and filter", odometer: 48000, vendor: "Main St Garage", cost_minor: 8999,
    notes: null, next_due_on: "2027-03-01", next_due_odometer: 53000, recorded_by: "Olivia", created_at: "2026-12-01T12:00:00Z" }],
  documents: [
    { id: "x2", kind: "insurance", reference: "POL-2", label: null, expires_on: "2027-12-20", current: true, recorded_by: "Olivia", created_at: "2026-12-02T00:00:00Z" },
    { id: "x1", kind: "insurance", reference: "POL-1", label: null, expires_on: "2026-12-20", current: false, recorded_by: "Olivia", created_at: "2026-12-01T00:00:00Z" }
  ]
};

function upkeepApi(overrides: Partial<UpkeepApi> = {}): UpkeepApi {
  return {
    reminders: vi.fn(async () => []),
    load: vi.fn(async () => UPKEEP),
    resolveDefect: vi.fn(async () => ({})),
    recordMaintenance: vi.fn(async () => ({ id: "m2" })),
    recordDocument: vi.fn(async () => ({ id: "x3" })),
    ...overrides
  };
}
const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

describe("parseCost", () => {
  it("turns dollars into whole cents", () => {
    expect(parseCost("")).toEqual({ value: null, error: "" });
    expect(parseCost("$89.99")).toEqual({ value: 8999, error: "" });
    expect(parseCost("1,200.5")).toEqual({ value: 120050, error: "" });
    expect(parseCost("15")).toEqual({ value: 1500, error: "" });
    for (const bad of ["1.999", "-5", "abc", "12345678"]) expect(parseCost(bad).error).not.toBe("");
  });
});

describe("FleetReminders", () => {
  it("lists overdue and upcoming items and reloads for a new window", async () => {
    const rows: FleetReminder[] = [
      { kind: "registration", subject: "D-101", truck_id: "t1", driver_id: null, detail: "Registration ABC123", due_on: "2026-12-13", overdue: true },
      { kind: "driver_license", subject: "Dee", truck_id: null, driver_id: "d1", detail: "Driver license", due_on: "2026-12-30", overdue: false },
      { kind: "defect", subject: "D-201", truck_id: "t2", driver_id: null, detail: "No brakes", due_on: null, overdue: true }
    ];
    const load = vi.fn(async () => rows);
    const view = render(<FleetReminders load={load} />);
    await settle();
    const items = [...view.querySelectorAll(".reminder-list li")];
    expect(items.map(item => item.querySelector("strong")?.textContent)).toEqual(["Registration", "Driver license", "Unsafe truck"]);
    expect(items[0].className).toBe("overdue");
    expect(items[0].textContent).toContain("Unit D-101: Registration ABC123");
    expect(items[1].textContent).toContain("Dee: Driver license");
    expect(items[2].textContent).toContain("Out of service");
    change(byLabel<HTMLSelectElement>(view, "Look ahead"), "90");
    await settle();
    expect(load).toHaveBeenLastCalledWith(90);
  });

  it("hides itself for roles without fleet access", async () => {
    const view = render(<FleetReminders load={async () => { throw new ApiError("Forbidden", 403); }} />);
    await settle();
    expect(view.textContent).toBe("");
  });
});

describe("TruckUpkeepPanel", () => {
  it("shows open and fixed problems, current documents and service", async () => {
    const view = render(<TruckUpkeepPanel truckId="t1" api={upkeepApi()} onChanged={vi.fn()} />);
    await settle();
    expect(view.querySelector(".defect-list li.unsafe")?.textContent).toContain("Unsafe to drive: Soft pedal");
    expect(view.textContent).toContain("Fixed problems (1)");
    expect(view.querySelector(".document-list")?.textContent).toBe("Insurance POL-2, expires " + new Date("2027-12-20T12:00:00").toLocaleDateString());
    expect(view.querySelector(".maintenance-list")?.textContent).toContain("Oil and filter · Main St Garage · $89.99");
    expect(view.querySelector(".inspection-list")?.textContent).toContain("1 problem");
  });

  it("marks a problem fixed with a note and reloads", async () => {
    const api = upkeepApi();
    const onChanged = vi.fn();
    const view = render(<TruckUpkeepPanel truckId="t1" api={api} onChanged={onChanged} />);
    await settle();
    click(button(view, "Mark fixed"));
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Say what was done to fix it.");
    change(view.querySelector<HTMLInputElement>("input[aria-label='What was done: Soft pedal']")!, " New master cylinder ");
    click(button(view, "Mark fixed"));
    await settle();
    expect(api.resolveDefect).toHaveBeenCalledWith("d1", "New master cylinder");
    expect(api.load).toHaveBeenCalledTimes(2);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it("records service with cost in cents and optional fields as null", async () => {
    const api = upkeepApi();
    const view = render(<TruckUpkeepPanel truckId="t1" api={api} onChanged={vi.fn()} />);
    await settle();
    const form = view.querySelector("form[aria-label='Record service']")!;
    change(byLabel<HTMLInputElement>(view, "Service date"), "2026-12-14");
    change(byLabel<HTMLInputElement>(view, "What was done"), " Tires ");
    change(byLabel<HTMLInputElement>(view, "Cost"), "612.40");
    click(form.querySelector("button")!);
    await settle();
    expect(api.recordMaintenance).toHaveBeenCalledWith("t1", {
      performed_on: "2026-12-14", work: "Tires", odometer: null, vendor: null, cost_minor: 61240, next_due_on: null, next_due_odometer: null
    });
  });

  it("records insurance and shows the server's refusal", async () => {
    const api = upkeepApi({ recordDocument: vi.fn(async () => { throw new ApiError("Your role can't", 403); }) });
    const view = render(<TruckUpkeepPanel truckId="t1" api={api} onChanged={vi.fn()} />);
    await settle();
    const form = view.querySelector("form[aria-label='Add insurance or registration']")!;
    change(byLabel<HTMLInputElement>(view, "Policy or registration number"), "POL-3");
    change(byLabel<HTMLInputElement>(view, "Expires"), "2027-06-01");
    click(form.querySelector("button")!);
    await settle();
    expect(api.recordDocument).toHaveBeenCalledWith("t1", { kind: "insurance", reference: "POL-3", expires_on: "2027-06-01", label: null });
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Your role can't make this change.");
  });
});
