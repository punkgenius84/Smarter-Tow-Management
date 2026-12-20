import { describe, expect, it, vi } from "vitest";
import { ApiError, type ImpoundDetail, type Job, type JobParty } from "./api";
import { billNotice, ImpoundLot, storageText, ImpoundRecord, JobImpound, PartiesPanel, vehicleLabel, type ImpoundApi } from "./Impound";
import { byLabel, change, click, render, settle } from "./testDom";

const VEHICLE = {
  vin: "1HGCM82633A004352", model_year: 2019, make: "Honda", model: "Accord", color: "Blue", plate: "ABC123",
  plate_state: "FL", drivable: true, keys_present: true, condition_notes: null
};
const PARTY: JobParty = {
  id: "p1", role: "owner", name: "Pat Rivera", address_line1: "12 Palm Ave", address_line2: null, city: "Tampa", state: "FL",
  postal_code: "33601", phone: null, email: null, source: "Registration lookup", has_mailing_address: true,
  recorded_by: "Dana", recorded_at: "2026-12-14T15:00:00Z", changed: false
};

function detail(overrides: Partial<ImpoundDetail> = {}): ImpoundDetail {
  return {
    id: "i1", job_id: "j1", job_number: 42, vehicle: VEHICLE, intake_location: "Row A", location: "Row A",
    condition_notes: "Scratch on bumper", keys_present: true, intake_by: "Dana", intake_at: "2026-12-14T15:00:00Z",
    days_held: 2, released_at: null, released: null, holds: [], events: [], parties: [], can_manage: true, can_release: true,
    ...overrides
  };
}

const HOLD = {
  id: "h1", hold_kind: "law_enforcement", reason: "Evidence", requested_by: "Officer Diaz", reference: "24-1188",
  placed_by: "Dana", placed_at: "2026-12-14T15:10:00Z", active: true, lifted_at: null, lifted_by: null, lift_reason: null
};

function impoundApi(overrides: Partial<ImpoundApi> = {}): ImpoundApi {
  return {
    list: vi.fn(async () => []),
    load: vi.fn(async () => detail()),
    forJob: vi.fn(async () => ({ impound_id: null })),
    intake: vi.fn(async () => detail()),
    move: vi.fn(async () => detail({ location: "Back lot" })),
    hold: vi.fn(async () => detail({ holds: [HOLD] })),
    lift: vi.fn(async () => detail()),
    note: vi.fn(async () => detail()),
    release: vi.fn(async () => detail({ released_at: "2026-12-16T15:00:00Z" })),
    addParty: vi.fn(async () => [PARTY]),
    changeParty: vi.fn(async () => [{ ...PARTY, address_line1: "40 Bay St", changed: true }]),
    withdrawParty: vi.fn(async () => []),
    ...overrides
  };
}

const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;
const job = (over: Partial<Job> = {}): Job => ({
  id: "j1", number: 42, version: 3, source: "phone", service_type: "tow", status: "at_dest", urgency: "standard",
  pickup_address: "1 Main St", pickup_notes: null, destination_address: "Lot", destination_notes: null, created_at: "2026-12-14T14:00:00Z",
  ...over
});

describe("vehicleLabel", () => {
  it("names the vehicle from what was recorded", () => {
    expect(vehicleLabel(VEHICLE)).toBe("2019 Honda Accord, blue · FL ABC123 · VIN ending 004352");
    expect(vehicleLabel({ ...VEHICLE, model_year: null, make: null, model: null, color: null, vin: null })).toBe("Vehicle · FL ABC123");
  });
});

describe("billNotice", () => {
  it("describes each bill state", () => {
    expect(billNotice("paid", 0)).toEqual({ text: "The tow bill is paid in full.", unpaid: false });
    expect(billNotice("not_invoiced", 0)).toEqual({ text: "The tow isn't invoiced yet.", unpaid: true });
    expect(billNotice("unpaid", 14110).text).toBe("$141.10 is still owed on the tow bill.");
    expect(billNotice("partial", null)).toEqual({ text: "The tow bill isn't paid in full.", unpaid: true });
    expect(billNotice(undefined, undefined)).toEqual({ text: "", unpaid: false });
  });
});

describe("ImpoundRecord", () => {
  it("shows where the vehicle is and blocks release while a hold is active", async () => {
    const api = impoundApi({ load: vi.fn(async () => detail({ holds: [HOLD] })) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    expect(view.textContent).toContain("At Row A · held 2 days");
    expect(view.textContent).toContain("Police hold");
    expect(view.textContent).toContain("1 hold is still active");
    expect(button(view, "Release vehicle")).toBeUndefined();
    change(byLabel(view, "Why it's lifted"), "Officer cleared it");
    click(button(view, "Lift hold"));
    await settle();
    expect(api.lift).toHaveBeenCalledWith("i1", "h1", "Officer cleared it");
    expect(view.textContent).toContain("Hold lifted.");
  });

  it("needs a name and the ID check before releasing", async () => {
    const api = impoundApi();
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    const release = button(view, "Release vehicle");
    expect(release.disabled).toBe(true);
    change(byLabel(view, "Released to"), "Pat Rivera");
    expect(release.disabled).toBe(true);
    click(byLabel(view, "I checked their photo ID"));
    expect(release.disabled).toBe(false);
    click(release);
    await settle();
    expect(api.release).toHaveBeenCalledWith("i1", { released_to_name: "Pat Rivera", released_to_role: "owner", id_checked: true, note: null, unpaid_acknowledged: false });
    expect(view.textContent).toContain("after 2 days");
  });

  it("shows what's owed and asks before releasing an unpaid vehicle", async () => {
    const api = impoundApi({ load: vi.fn(async () => detail({ bill_status: "partial", bill_balance_minor: 10000 })) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    expect(view.textContent).toContain("$100.00 is still owed on the tow bill.");
    const release = button(view, "Release vehicle");
    change(byLabel(view, "Released to"), "Pat Rivera");
    click(byLabel(view, "I checked their photo ID"));
    expect(release.disabled).toBe(true);
    click(byLabel(view, "Release it anyway"));
    expect(release.disabled).toBe(false);
    click(release);
    await settle();
    expect(api.release).toHaveBeenCalledWith("i1", expect.objectContaining({ unpaid_acknowledged: true }));
  });

  it("shows the storage total on the release step when the owner set a rate", async () => {
    const storage = { daily_rate_minor: 3500, days: 4, total_minor: 14000 };
    const api = impoundApi({ load: vi.fn(async () => detail({ bill_status: "paid", bill_balance_minor: 0, storage })) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    expect(view.querySelector(".storage-line")?.textContent).toBe("Storage: $35.00 a day × 4 days = $140.00. It isn't added to the tow invoice.");
  });

  it("leaves the storage line off without a rate", async () => {
    const view = render(<ImpoundRecord impoundId="i1" api={impoundApi({ load: vi.fn(async () => detail({ storage: null })) })} />);
    await settle();
    expect(view.querySelector(".storage-line")).toBeNull();
    expect(storageText({ daily_rate_minor: 2500, days: 1, total_minor: 2500 })).toContain("× 1 day =");
  });

  it("releases a paid vehicle without the extra question", async () => {
    const api = impoundApi({ load: vi.fn(async () => detail({ bill_status: "paid", bill_balance_minor: 0 })) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    expect(view.textContent).toContain("The tow bill is paid in full.");
    expect(() => byLabel(view, "Release it anyway")).toThrow();
  });

  it("places a hold with optional details", async () => {
    const api = impoundApi();
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    change(byLabel(view, "Hold type"), "unpaid");
    change(byLabel(view, "Reason"), "Balance due");
    click(button(view, "Place hold"));
    await settle();
    expect(api.hold).toHaveBeenCalledWith("i1", { kind: "unpaid", reason: "Balance due", requested_by: null, reference: null });
  });

  it("hides changes from roles that can only look", async () => {
    const api = impoundApi({ load: vi.fn(async () => detail({ can_manage: false, can_release: false, holds: [HOLD] })) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    for (const label of ["Place hold", "Move", "Release vehicle", "Lift hold", "Add note", "Add party"]) expect(button(view, label)).toBeUndefined();
  });

  it("shows the server's reason when an action is refused", async () => {
    const api = impoundApi({ move: vi.fn(async () => { throw new ApiError("The vehicle is already at that location.", 422); }) });
    const view = render(<ImpoundRecord impoundId="i1" api={api} />);
    await settle();
    change(byLabel(view, "New spot"), "Row A");
    click(button(view, "Move"));
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("The vehicle is already at that location.");
  });
});

describe("PartiesPanel", () => {
  it("adds a party with where the details came from", async () => {
    const api = impoundApi();
    const onChanged = vi.fn();
    const view = render(<PartiesPanel jobId="j1" parties={[]} canManage api={api} onChanged={onChanged} />);
    change(byLabel(view, "Name"), "Pat Rivera");
    expect(button(view, "Add party").disabled).toBe(true);
    change(byLabel(view, "Where this came from"), "Registration lookup");
    change(byLabel(view, "State"), "FL");
    click(button(view, "Add party"));
    await settle();
    expect(api.addParty).toHaveBeenCalledWith("j1", expect.objectContaining({ role: "owner", name: "Pat Rivera", source: "Registration lookup", state: "FL", city: null }));
    expect(view.textContent).toContain("Owner: Pat Rivera");
    expect(onChanged).toHaveBeenCalled();
  });

  it("corrects and removes a party with a reason", async () => {
    const api = impoundApi();
    const view = render(<PartiesPanel jobId="j1" parties={[PARTY]} canManage api={api} onChanged={() => {}} />);
    click(button(view, "Correct"));
    change(byLabel(view, "Street address"), "40 Bay St");
    expect(button(view, "Save correction").disabled).toBe(true);
    change(byLabel(view, "Reason for the correction"), "Owner moved");
    click(button(view, "Save correction"));
    await settle();
    expect(api.changeParty).toHaveBeenCalledWith("p1", expect.objectContaining({ address_line1: "40 Bay St", change_reason: "Owner moved" }));
    click(button(view, "Remove"));
    change(byLabel(view, "Why remove"), "Recorded in error");
    click(button(view, "Remove party"));
    await settle();
    expect(api.withdrawParty).toHaveBeenCalledWith("p1", "Recorded in error");
    expect(view.textContent).toContain("No one recorded yet.");
  });

  it("flags a party with no mailing address", () => {
    const view = render(<PartiesPanel jobId="j1" parties={[{ ...PARTY, address_line1: null, city: null, state: null, postal_code: null, has_mailing_address: false }]} canManage={false} api={impoundApi()} onChanged={() => {}} />);
    expect(view.textContent).toContain("no mailing address yet");
  });
});

describe("JobImpound", () => {
  it("takes a finished tow into impound", async () => {
    const api = impoundApi();
    const view = render(<JobImpound job={job()} api={api} />);
    await settle();
    change(byLabel(view, "Lot location"), "Row C");
    change(byLabel(view, "Keys"), "no");
    click(button(view, "Take into impound"));
    await settle();
    expect(api.intake).toHaveBeenCalledWith("j1", { location: "Row C", condition_notes: null, keys_present: false });
    expect(view.textContent).toContain("At Row A");
  });

  it("waits until the job reaches its destination, and skips non-tows and roles without access", async () => {
    const early = render(<JobImpound job={job({ status: "loaded" })} api={impoundApi()} />);
    await settle();
    expect(early.textContent).toContain("once the job reaches its destination");
    const lockout = impoundApi();
    const none = render(<JobImpound job={job({ service_type: "lockout" })} api={lockout} />);
    await settle();
    expect(none.textContent).toBe("");
    expect(lockout.forJob).not.toHaveBeenCalled();
    const denied = render(<JobImpound job={job()} api={impoundApi({ forJob: vi.fn(async () => { throw new ApiError("no", 403); }) })} />);
    await settle();
    expect(denied.textContent).toBe("");
  });

  it("shows the record when the vehicle is already in the lot", async () => {
    const api = impoundApi({ forJob: vi.fn(async () => ({ impound_id: "i1" })) });
    const view = render(<JobImpound job={job({ status: "completed" })} api={api} />);
    await settle();
    await settle();
    expect(api.load).toHaveBeenCalledWith("i1");
    expect(view.textContent).toContain("Job #42");
  });
});

describe("ImpoundLot", () => {
  it("lists vehicles, filters, and opens a record", async () => {
    const list = vi.fn(async (state: string) => state === "in_custody"
      ? [{ id: "i1", job_id: "j1", job_number: 42, vehicle: VEHICLE, location: "Row A", intake_at: "2026-12-14T15:00:00Z", days_held: 1, active_holds: 2, released_at: null }]
      : []);
    const api = impoundApi({ list });
    const view = render(<ImpoundLot api={api} />);
    await settle();
    expect(view.textContent).toContain("Job #42 · Row A · 1 day");
    expect(view.querySelector(".hold-badge")?.textContent).toBe("2 holds");
    click(button(view, vehicleLabel(VEHICLE)));
    await settle();
    expect(api.load).toHaveBeenCalledWith("i1");
    change(byLabel(view, "Show"), "released");
    await settle();
    expect(list).toHaveBeenLastCalledWith("released");
    expect(view.textContent).toContain("Nothing to show.");
  });
});
