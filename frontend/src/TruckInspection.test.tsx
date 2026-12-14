import { describe, expect, it, vi } from "vitest";
import { ApiError, type InspectionInput } from "./api";
import { parseOdometer, TruckInspection, type InspectionApi } from "./TruckInspection";
import { byLabel, change, click, render, settle } from "./testDom";

const CHECKLIST = [
  { item: "lights", label: "Lights and signals" },
  { item: "brakes", label: "Brakes" }
];
const TRUCKS = [
  { id: "t1", unit_number: "D-101", truck_class: "light", body_type: "rollback", status: "in_service", open_defects: 0, out_of_service_defects: 0 },
  { id: "t2", unit_number: "D-201", truck_class: "medium", body_type: "wheel_lift", status: "out_of_service", open_defects: 1, out_of_service_defects: 1 }
];

function setup(overrides: Partial<InspectionApi> = {}) {
  const api: InspectionApi = {
    setup: vi.fn(async () => ({ checklist: CHECKLIST, trucks: TRUCKS })),
    submit: vi.fn(async (_truck: string, _body: InspectionInput) => ({ inspection_id: "i1", defects: 0, truck_status: "in_service" })),
    ...overrides
  };
  return { api, view: render(<TruckInspection api={api} />) };
}
const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;
const choice = (view: HTMLElement, label: string, text: "Pass" | "Problem") =>
  view.querySelector(`[role=group][aria-label="${label}"]`)!.querySelectorAll("button")[text === "Pass" ? 0 : 1];
const send = (view: HTMLElement) => button(view, "Send inspection");

describe("parseOdometer", () => {
  it("accepts blank or whole miles", () => {
    expect(parseOdometer("")).toEqual({ value: null, error: "" });
    expect(parseOdometer("48,210")).toEqual({ value: 48210, error: "" });
    for (const bad of ["1.5", "-3", "12345678", "abc"]) expect(parseOdometer(bad).error).not.toBe("");
  });
});

describe("TruckInspection", () => {
  it("shows nothing for members who can't inspect", async () => {
    const { view } = setup({ setup: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    await settle();
    expect(view.textContent).toBe("");
  });

  it("lists trucks with their status and open problems", async () => {
    const { view } = setup();
    await settle();
    click(button(view, "Inspect a truck"));
    const options = [...byLabel<HTMLSelectElement>(view, "Truck").options].map(item => item.textContent);
    expect(options).toEqual(["Choose a truck", "Unit D-101", "Unit D-201 (out of service), 1 open problem"]);
  });

  it("requires every item answered and a note for each problem", async () => {
    const { view, api } = setup();
    await settle();
    click(button(view, "Inspect a truck"));
    change(byLabel<HTMLSelectElement>(view, "Truck"), "t1");
    expect(send(view).disabled).toBe(true);
    expect(view.textContent).toContain("Answer every item (2 left).");
    click(choice(view, "Lights and signals", "Pass"));
    click(choice(view, "Brakes", "Problem"));
    expect(view.textContent).toContain("Describe the problem with brakes.");
    expect(send(view).disabled).toBe(true);
    change(byLabel<HTMLInputElement>(view, "What's wrong with brakes"), "Soft pedal");
    expect(send(view).disabled).toBe(false);
    expect(api.submit).not.toHaveBeenCalled();
  });

  it("sends a passing inspection", async () => {
    const { view, api } = setup();
    await settle();
    click(button(view, "Inspect a truck"));
    change(byLabel<HTMLSelectElement>(view, "Truck"), "t1");
    change(byLabel<HTMLSelectElement>(view, "When"), "post_trip");
    change(byLabel<HTMLInputElement>(view, "Odometer"), "48,210");
    click(choice(view, "Lights and signals", "Pass"));
    click(choice(view, "Brakes", "Pass"));
    click(send(view));
    await settle();
    expect(api.submit).toHaveBeenCalledWith("t1", {
      kind: "post_trip", odometer: 48210, notes: null,
      items: [{ item: "lights", ok: true }, { item: "brakes", ok: true }]
    });
    expect(view.querySelector("[role=status]")?.textContent).toBe("Inspection sent. Unit D-101 passed.");
    expect(api.setup).toHaveBeenCalledTimes(2);
  });

  it("warns, then sends an unsafe problem as out of service", async () => {
    const submit = vi.fn(async (_truck: string, _body: InspectionInput) => ({ inspection_id: "i1", defects: 1, truck_status: "out_of_service" }));
    const { view } = setup({ submit });
    await settle();
    click(button(view, "Inspect a truck"));
    change(byLabel<HTMLSelectElement>(view, "Truck"), "t1");
    click(choice(view, "Lights and signals", "Pass"));
    click(choice(view, "Brakes", "Problem"));
    change(byLabel<HTMLInputElement>(view, "What's wrong with brakes"), " Pedal to the floor ");
    click(byLabel<HTMLInputElement>(view, "Unsafe to drive"));
    expect(view.textContent).toContain("takes the truck out of service");
    click(send(view));
    await settle();
    expect(submit.mock.calls[0][1].items[1]).toEqual({ item: "brakes", ok: false, note: "Pedal to the floor", severity: "out_of_service" });
    expect(view.querySelector("[role=status]")?.textContent).toContain("Unit D-101 is out of service until the problem is fixed.");
  });

  it("keeps the answers when sending fails", async () => {
    const submit = vi.fn(async () => { throw new TypeError("Failed to fetch"); });
    const { view } = setup({ submit });
    await settle();
    click(button(view, "Inspect a truck"));
    change(byLabel<HTMLSelectElement>(view, "Truck"), "t1");
    click(choice(view, "Lights and signals", "Pass"));
    click(choice(view, "Brakes", "Pass"));
    click(send(view));
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("didn't send");
    expect(send(view).disabled).toBe(false);
  });
});
