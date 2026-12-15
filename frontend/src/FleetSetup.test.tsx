import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Driver, type Member, type Truck } from "./api";
import { FleetSetup, parseWeight, type FleetApi } from "./FleetSetup";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => vi.restoreAllMocks());

const truck = (id: string, unit: string, extra: Partial<Truck> = {}): Truck => ({
  id, unit_number: unit, truck_class: "light", body_type: "rollback", status: "in_service",
  has_winch: true, has_dollies: false, has_go_jacks: false, low_clearance_capable: false, max_tow_weight_lbs: 10000, plate: null, vin: null, ...extra
});
const driver = (id: string, name: string, extra: Partial<Driver> = {}): Driver => ({
  id, membership_id: `m-${id}`, display_name: name, duty_status: "off_duty", can_operate_light: true, can_operate_medium: false, can_operate_heavy: false, ...extra
});
const member = (id: string, name: string, extra: Partial<Member> = {}): Member => ({
  membership_id: id, user_id: `u-${id}`, display_name: name, email: `${id}@example.test`, status: "active", roles: ["driver"], driver_id: null, ...extra
});

function setup(overrides: Partial<FleetApi> = {}) {
  const fleet: FleetApi = {
    trucks: vi.fn(async () => [truck("t1", "D-101")]),
    drivers: vi.fn(async () => [driver("d1", "Dee Driver")]),
    members: vi.fn(async () => [member("m-d1", "Dee Driver", { driver_id: "d1" }), member("m2", "Sam New")]),
    createTruck: vi.fn(async body => truck("t2", body.unit_number, { truck_class: body.truck_class, body_type: body.body_type })),
    setTruckStatus: vi.fn(async (id, status) => truck(id, "D-101", { status })),
    createDriver: vi.fn(async body => driver("d2", "Sam New", { membership_id: body.membership_id })),
    setDuty: vi.fn(async (id, status) => driver(id, "Dee Driver", { duty_status: status })),
    updateDriver: vi.fn(async (id, body) => driver(id, "Dee Driver", { phone: body.phone ?? null, license_class: body.license_class ?? null, can_operate_medium: body.can_operate_medium ?? false })),
    ...overrides
  };
  const view = render(<FleetSetup fleet={fleet} />);
  return { view, fleet };
}
const button = (view: HTMLElement, text: string) =>
  [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;
const submit = (form: Element | null) => click(form!.querySelector("button.primary")!);

describe("parseWeight", () => {
  it("accepts blank or whole pounds only", () => {
    expect(parseWeight("")).toEqual({ value: null, error: "" });
    expect(parseWeight(" 10000 ")).toEqual({ value: 10000, error: "" });
    for (const bad of ["0", "-5", "1.5", "10k", "1234567"]) expect(parseWeight(bad).error).not.toBe("");
  });
});

describe("FleetSetup", () => {
  it("lists trucks and drivers", async () => {
    const { view } = setup();
    await settle();
    expect(view.textContent).toContain("D-101");
    expect(view.textContent).toContain("Dee Driver");
    expect(view.textContent).toContain("off duty");
  });

  it("adds a truck with trimmed fields and optional values as null", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "+ Add truck"));
    const form = view.querySelector("form[aria-label='Add truck']");
    change(byLabel<HTMLInputElement>(view, "Unit number"), "  H-1 ");
    change(byLabel<HTMLSelectElement>(view, "Class"), "heavy");
    change(byLabel<HTMLSelectElement>(view, "Body"), "heavy_wrecker");
    submit(form);
    await settle();
    expect(fleet.createTruck).toHaveBeenCalledWith({
      unit_number: "H-1", truck_class: "heavy", body_type: "heavy_wrecker", has_winch: false, has_dollies: false,
      has_go_jacks: false, low_clearance_capable: false, max_tow_weight_lbs: null, plate: null, vin: null
    });
    expect(view.textContent).toContain("Truck H-1 added.");
  });

  it("refuses a bad weight before calling the server", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "+ Add truck"));
    change(byLabel<HTMLInputElement>(view, "Unit number"), "X");
    change(byLabel<HTMLInputElement>(view, "Max tow weight"), "ten tons");
    submit(view.querySelector("form[aria-label='Add truck']"));
    await settle();
    expect(fleet.createTruck).not.toHaveBeenCalled();
    expect(view.querySelector("[role=alert]")?.textContent).toMatch(/whole number/);
  });

  it("needs a reason to take a truck out of service", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "Take out of service"));
    expect(fleet.setTruckStatus).not.toHaveBeenCalled();
    change(view.querySelector<HTMLInputElement>("input[aria-label='Reason for unit D-101']")!, "Brake repair");
    click(button(view, "Take out of service"));
    await settle();
    expect(fleet.setTruckStatus).toHaveBeenCalledWith("t1", "out_of_service", "Brake repair");
    expect(view.textContent).toContain("out of service");
  });

  it("offers only active members without a driver profile", async () => {
    const { view, fleet } = setup({
      members: vi.fn(async () => [
        member("m-d1", "Dee Driver", { driver_id: "d1" }), member("m2", "Sam New"), member("m3", "Pat Invited", { status: "invited" })
      ])
    });
    await settle();
    click(button(view, "+ Add driver"));
    const options = [...byLabel<HTMLSelectElement>(view, "Team member").options].map(option => option.textContent);
    expect(options).toEqual(["Choose…", "Sam New (m2@example.test)"]);
    change(byLabel<HTMLSelectElement>(view, "Team member"), "m2");
    submit(view.querySelector("form[aria-label='Add driver']"));
    await settle();
    expect(fleet.createDriver).toHaveBeenCalledWith({
      membership_id: "m2", license_class: null, license_expires_on: null, can_operate_light: true, can_operate_medium: false, can_operate_heavy: false
    });
    expect(view.textContent).toContain("Sam New can now be assigned jobs");
  });

  it("hides adding drivers when the member directory isn't permitted", async () => {
    const { view } = setup({ members: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    await settle();
    expect(button(view, "+ Add driver")).toBeUndefined();
    expect(view.textContent).toContain("Dee Driver");
  });

  it("toggles duty and shows server refusals", async () => {
    const { view, fleet } = setup({ setDuty: vi.fn(async () => { throw new ApiError("This driver has an active job.", 422); }) });
    await settle();
    click(button(view, "Put on duty"));
    await settle();
    expect(fleet.setDuty).toHaveBeenCalledWith("d1", "on_duty");
    expect(view.querySelector("[role=alert]")?.textContent).toBe("This driver has an active job.");
  });

  it("edits a driver and sends only what changed, with a reason", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "Edit"));
    const form = view.querySelector("form[aria-label='Edit Dee Driver']")!;
    change(form.querySelector("select") as HTMLSelectElement, "B");
    const medium = [...form.querySelectorAll("label.check-row")].find(row => row.textContent?.includes("medium"))!.querySelector("input")!;
    click(medium);
    submit(form);
    expect(fleet.updateDriver).not.toHaveBeenCalled();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("reason");
    change(byLabel<HTMLInputElement>(view, "Reason for the change"), "Got Class B");
    submit(form);
    await settle();
    expect(fleet.updateDriver).toHaveBeenCalledWith("d1", { reason: "Got Class B", license_class: "B", can_operate_medium: true });
    expect(view.textContent).toContain("Class B");
    expect(view.querySelector("form[aria-label='Edit Dee Driver']")).toBeNull();
  });

  it("edits a driver's phone", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "Edit"));
    change(byLabel<HTMLInputElement>(view, "Phone"), " (352) 555-0142 ");
    change(byLabel<HTMLInputElement>(view, "Reason for the change"), "New cell");
    submit(view.querySelector("form[aria-label='Edit Dee Driver']"));
    await settle();
    expect(fleet.updateDriver).toHaveBeenCalledWith("d1", { reason: "New cell", phone: "(352) 555-0142" });
    expect(view.querySelector("a[href^='tel:']")?.textContent).toBe("(352) 555-0142");
  });

  it("closes the edit form without a call when nothing changed", async () => {
    const { view, fleet } = setup();
    await settle();
    click(button(view, "Edit"));
    submit(view.querySelector("form[aria-label='Edit Dee Driver']"));
    await settle();
    expect(fleet.updateDriver).not.toHaveBeenCalled();
    expect(view.querySelector("form[aria-label='Edit Dee Driver']")).toBeNull();
  });

  it("explains a fleet permission refusal on load", async () => {
    const { view } = setup({ trucks: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    await settle();
    expect(view.textContent).toContain("Your role can't view the fleet");
  });
});
