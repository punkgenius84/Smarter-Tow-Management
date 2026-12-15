import { describe, expect, it, vi, type Mock } from "vitest";
import { ApiError, type Job, type JobVehicle } from "./api";
import { EditCall, type EditCallApi } from "./EditCall";
import { byLabel, change, click, render, settle } from "./testDom";

const job = (extra: Partial<Job> = {}): Job => ({
  id: "j1", number: 12, version: 4, source: "phone", service_type: "tow", status: "new", tow_authority: "consent",
  urgency: null, customer_id: null, pickup_address: "1 Main St, Ocala, FL", pickup_notes: null,
  destination_address: "Yard", destination_notes: null, created_at: "2026-12-15T12:00:00Z", ...extra
} as Job);

const car: JobVehicle = {
  id: "v1", job_id: "j1", vin: null, model_year: 2015, make: "Ford", model: "F-150", color: "Blue", plate: null,
  plate_state: null, drivable: null, keys_present: null, condition_notes: null, vehicle_class: "light", weight_lbs: null, low_clearance: null
};

function fakeApi(over: Partial<EditCallApi> = {}): EditCallApi {
  return {
    vehicle: vi.fn().mockResolvedValue(car),
    saveDetails: vi.fn(async (j: Job, changes: Record<string, unknown>) => ({ ...j, ...changes, version: j.version + 1 }) as Job),
    saveVehicle: vi.fn().mockResolvedValue(undefined),
    reload: vi.fn(async () => job({ version: 6 })),
    ...over
  };
}

const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent?.includes(text)) as HTMLButtonElement;

async function open(j: Job, api: EditCallApi, extra: { onSaved?: Mock<(job: Job, message: string) => void>; onRequote?: Mock<() => void> } = {}) {
  const onSaved = extra.onSaved ?? vi.fn<(job: Job, message: string) => void>();
  const onRequote = extra.onRequote ?? vi.fn<() => void>();
  const root = render(<EditCall job={j} customers={[{ id: "c1", customer_type: "person", display_name: "Pat Lee", created_at: "" }]} api={api} onSaved={onSaved} onRequoteNeeded={onRequote} onClose={vi.fn()} />);
  await settle();
  return { root, onSaved, onRequote };
}

describe("EditCall", () => {
  it("corrects the address and vehicle of a new call without a reason", async () => {
    const api = fakeApi();
    const { root, onSaved } = await open(job(), api);
    change(byLabel(root, "Pickup address"), "9 Oak Ave, Ocala, FL");
    change(byLabel(root, "Make"), "Chevrolet");
    change(byLabel(root, "Customer"), "c1");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveDetails).toHaveBeenCalledWith(expect.objectContaining({ id: "j1", version: 4 }),
      { customer_id: "c1", pickup_address: "9 Oak Ave, Ocala, FL", pickup_lat: null, pickup_lng: null }, null, false);
    expect(api.saveVehicle).toHaveBeenCalledWith("j1", 5, { make: "Chevrolet" }, null, false);
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ version: 6 }), expect.stringContaining("Call updated"));
  });

  it("locks the priced fields after dispatch and needs a reason", async () => {
    const api = fakeApi();
    const { root } = await open(job({ status: "en_route" }), api);
    expect(root.textContent).toContain("locked once the call is dispatched");
    expect(() => byLabel(root, "Service type")).toThrow();
    expect(() => byLabel(root, "Vehicle class")).toThrow();
    change(byLabel(root, "Destination notes"), "Gate code at the office");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveDetails).not.toHaveBeenCalled();
    expect(root.textContent).toContain("Say why");
    change(byLabel(root, "Reason for the correction"), "Customer called back");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveDetails).toHaveBeenCalledWith(expect.anything(), { destination_notes: "Gate code at the office" }, "Customer called back", false);
  });

  it("re-prices a dispatched call only when the dispatcher asks to", async () => {
    const api = fakeApi();
    const onRequote = vi.fn<() => void>();
    const { root, onSaved } = await open(job({ status: "en_route" }), api, { onRequote });
    click(byLabel(root, "Re-price this call (change service, tow authority or vehicle class)"));
    await settle();
    change(byLabel(root, "Service type"), "lockout");
    await settle();
    expect(root.textContent).toContain("can't be invoiced until then");
    change(byLabel(root, "Reason for the correction"), "Customer only locked out");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveDetails).toHaveBeenCalledWith(expect.anything(), { service_type: "lockout", tow_authority: null }, "Customer only locked out", true);
    expect(onSaved).toHaveBeenCalledWith(expect.anything(), expect.stringContaining("old quote no longer counts"));
    expect(onRequote).toHaveBeenCalled();
  });

  it("warns that a priced change on a quoted call needs a new estimate", async () => {
    const api = fakeApi();
    const { root, onRequote } = await open(job({ status: "quoted" }), api);
    change(byLabel(root, "Vehicle class"), "heavy");
    expect(root.textContent).toContain("the old quote no longer counts");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveVehicle).toHaveBeenCalledWith("j1", 4, { vehicle_class: "heavy" }, null, false);
    expect(onRequote).toHaveBeenCalled();
  });

  it("clears the tow authority when the service stops being a tow", async () => {
    const api = fakeApi();
    const { root } = await open(job(), api);
    change(byLabel(root, "Service type"), "lockout");
    click(button(root, "Save changes"));
    await settle();
    expect(api.saveDetails).toHaveBeenCalledWith(expect.anything(), { service_type: "lockout", tow_authority: null }, null, false);
  });

  it("offers to confirm a VIN whose check digit doesn't match", async () => {
    const saveVehicle = vi.fn()
      .mockRejectedValueOnce(new ApiError("The VIN's check digit doesn't match.", 422))
      .mockResolvedValue(undefined);
    const api = fakeApi({ saveVehicle });
    const { root } = await open(job(), api);
    change(byLabel(root, "VIN"), "1HGCM82633A004353");
    click(button(root, "Save changes"));
    await settle();
    expect(root.textContent).toContain("check digit");
    click(byLabel<HTMLInputElement>(root, "I checked the VIN"));
    click(button(root, "Save changes"));
    await settle();
    expect(saveVehicle).toHaveBeenLastCalledWith("j1", 4, { vin: "1HGCM82633A004353", allow_unverified_vin: true }, null, false);
  });

  it("says which part saved when the vehicle fails after the details", async () => {
    const api = fakeApi({ saveVehicle: vi.fn().mockRejectedValue(new ApiError("weight_lbs must be a whole number of pounds (1–200000).", 422)) });
    const { root, onSaved } = await open(job(), api);
    change(byLabel(root, "Pickup instructions"), "Behind the store");
    change(byLabel(root, "Weight (lbs)"), "999999");
    click(button(root, "Save changes"));
    await settle();
    expect(root.textContent).toContain("were saved, but the vehicle wasn't");
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ version: 5 }), "");
  });

  it("shows a closed call as locked", async () => {
    const { root } = await open(job({ status: "completed" }), fakeApi());
    expect(root.textContent).toContain("This call is closed");
    expect(root.querySelector("form")).toBeNull();
  });
});
