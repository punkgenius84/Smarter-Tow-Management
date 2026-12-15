import { afterEach, describe, expect, it, vi, type Mock } from "vitest";
import { api, ApiError, type Job, type Measurement } from "./api";
import { decimalError, DriverMeasurements } from "./DriverMeasurements";
import { byLabel, change, click, render, settle } from "./testDom";
type Props = Parameters<typeof DriverMeasurements>[0];

afterEach(() => vi.unstubAllGlobals());

const job = (overrides: Partial<Job> = {}): Job => ({
  id: "job-1", number: 7, version: 3, source: "phone", service_type: "tow", status: "on_scene",
  urgency: null, pickup_address: "1 Main St", pickup_notes: null, destination_address: "2 Main St",
  destination_notes: null, created_at: "2026-11-30T12:00:00Z", ...overrides
});
const row = (id: string, kind: string, value: string, extra: Partial<Measurement> = {}): Measurement => ({
  id, job_id: "job-1", kind, value, provider: null, source: null, on_behalf_reason: null, recorded_by_user_id: "u1",
  recorded_at: "2026-11-30T13:00:00Z", reported_at: null, reported_by_user_id: "u1", report_method: "driver_app",
  supersedes_id: null, correction_reason: null, ...extra
});

function setup(overrides: Partial<Job> = {}, rows: Measurement[] = [], handlers: Partial<{
  load: (jobId: string) => Promise<Measurement[]>;
  recordOdometer: Mock<Props["recordOdometer"]>;
  recordReport: Mock<Props["recordReport"]>;
}> = {}) {
  const load = vi.fn(handlers.load ?? (async () => rows));
  const recordOdometer = handlers.recordOdometer ?? vi.fn(async (_: string, body: { stage: string; reading: string }) => row("new", `odometer_${body.stage}`, body.reading));
  const recordReport = handlers.recordReport ?? vi.fn(async (_: string, body: { kind: string; value: string }) => row("new", body.kind, body.value));
  const view = render(<DriverMeasurements job={job(overrides)} load={load} recordOdometer={recordOdometer} recordReport={recordReport} />);
  return { view, load, recordOdometer, recordReport };
}
const labels = (view: HTMLElement) => [...view.querySelectorAll("form label, form legend")].map(item => item.textContent?.trim());
const submit = (view: HTMLElement, label: string) => click(byLabel<HTMLInputElement>(view, label).closest("form")!.querySelector("button")!);

describe("decimalError", () => {
  it.each(["0", "48213", "48213.5", "48213.125", "007.100", "9999999.999"])("accepts %s", value => {
    expect(decimalError(value, "9999999.999")).toBe("");
  });
  it.each(["", " ", "-5", "1e3", "12.3456", "12.", ".5", "1,000", "abc", "Infinity", "0x10"])("rejects %j", value => {
    expect(decimalError(value, "9999999.999")).not.toBe("");
  });
  it("enforces the maximum without float rounding", () => {
    expect(decimalError("5000", "5000")).toBe("");
    expect(decimalError("5000.001", "5000")).toBe("Must be at most 5000.");
    expect(decimalError("10000000", "9999999.999")).toBe("Must be at most 9999999.999.");
  });
});

describe("DriverMeasurements visibility", () => {
  it.each(["jump_start", "lockout", "tire_change", "fuel_delivery", "winch_out"])("renders nothing for roadside %s", async service_type => {
    const { view, load } = setup({ service_type });
    await settle();
    expect(view.innerHTML).toBe("");
    expect(load).not.toHaveBeenCalled();
  });

  it.each(["dispatched", "accepted", "en_route"])("renders nothing before the driver is on scene (%s)", async status => {
    const { view, load } = setup({ status });
    await settle();
    expect(view.innerHTML).toBe("");
    expect(load).not.toHaveBeenCalled();
  });

  it.each([
    ["on_scene", ["Winch feet (0 if none)", "Skates or dollies used?"]],
    ["loaded", ["Odometer when loaded", "Winch feet (0 if none)", "Skates or dollies used?"]],
    ["en_route_to_dest", ["Odometer when loaded", "Winch feet (0 if none)", "Skates or dollies used?"]],
    ["at_dest", ["Odometer when loaded", "Odometer at destination", "Winch feet (0 if none)", "Skates or dollies used?"]],
    ["completed", []]
  ])("offers the right captures while %s", async (status, expected) => {
    const { view } = setup({ status: status as string, service_type: "transport" });
    await settle();
    expect(labels(view).filter(item => !["Yes", "No"].includes(item ?? ""))).toEqual(expected);
  });

  it("hides a capture once it is recorded, and shows the saved history", async () => {
    const { view } = setup({ status: "at_dest", service_type: "accident_recovery" }, [
      row("a", "odometer_loaded", "48213.000"),
      row("b", "odometer_loaded", "48210.000", { supersedes_id: "a", correction_reason: "typo" }),
      row("c", "skates_dollies", "1.000")
    ]);
    await settle();
    expect(labels(view).filter(item => !["Yes", "No"].includes(item ?? ""))).toEqual(["Odometer at destination", "Winch feet (0 if none)"]);
    const items = [...view.querySelectorAll(".measurement-list li")];
    expect(items.map(item => item.querySelector("strong")?.textContent)).toEqual(["48213.000", "48210.000", "Used"]);
    expect(items[0].className).toBe("superseded");
    expect(items[1].textContent).toContain("correction");
  });
});

describe("DriverMeasurements loading", () => {
  it("shows loading, then an empty state", async () => {
    let resolve!: (rows: Measurement[]) => void;
    const { view, load } = setup({}, [], { load: () => new Promise(res => { resolve = res; }) });
    expect(view.querySelector("[role=status]")?.textContent).toBe("Loading measurements…");
    expect(view.querySelector("form")).toBeNull();
    expect(load).toHaveBeenCalledWith("job-1");
    resolve([]);
    await settle();
    expect(view.textContent).toContain("Nothing recorded for this job yet.");
  });

  it("shows permission-denied and a retryable failure", async () => {
    const denied = setup({}, [], { load: async () => { throw new ApiError("Not found", 403); } });
    await settle();
    expect(denied.view.querySelector("[role=alert]")?.textContent).toBe("You can't view this job's measurements.");
    expect(denied.view.querySelector("form")).toBeNull();

    let calls = 0;
    const { view, load } = setup({}, [], { load: async () => { calls += 1; if (calls === 1) throw new Error("offline"); return []; } });
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Measurements could not be loaded.");
    click([...view.querySelectorAll("button")].find(item => item.textContent === "Try again")!);
    await settle();
    expect(load).toHaveBeenCalledTimes(2);
    expect(view.querySelector("form")).not.toBeNull();
  });
});

describe("DriverMeasurements recording", () => {
  it("sends the odometer reading as the exact decimal string typed", async () => {
    const { view, recordOdometer, load } = setup({ status: "at_dest" });
    await settle();
    change(byLabel<HTMLInputElement>(view, "Odometer at destination"), " 48250.10 ");
    submit(view, "Odometer at destination");
    await settle();
    expect(recordOdometer).toHaveBeenCalledWith("job-1", { stage: "at_dest", reading: "48250.10" });
    expect(typeof recordOdometer.mock.calls[0][1].reading).toBe("string");
    expect(view.querySelector(".success-note")?.textContent).toBe("Destination odometer saved.");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it("blocks invalid input before calling the server", async () => {
    const { view, recordReport } = setup({ status: "on_scene" });
    await settle();
    for (const bad of ["12.3456", "-4", "5000.5", "ten"]) {
      change(byLabel<HTMLInputElement>(view, "Winch feet"), bad);
      submit(view, "Winch feet");
      expect(view.querySelector("[role=alert]")?.textContent).toMatch(/^(Use digits only|Must be at most 5000\.)/);
    }
    expect(recordReport).not.toHaveBeenCalled();
    change(byLabel<HTMLInputElement>(view, "Winch feet"), "0");
    submit(view, "Winch feet");
    await settle();
    expect(recordReport).toHaveBeenCalledWith("job-1", { kind: "winch_feet", value: "0" });
  });

  it("records skates/dollies as 1 or 0 and requires a choice", async () => {
    const { view, recordReport } = setup({ status: "loaded" });
    await settle();
    const form = view.querySelector("fieldset")!.closest("form")!;
    click(form.querySelector("button")!);
    expect(form.querySelector("[role=alert]")?.textContent).toBe("Choose whether skates or dollies were used.");
    expect(recordReport).not.toHaveBeenCalled();
    click(form.querySelector("input[value='1']")!);
    click(form.querySelector("button")!);
    await settle();
    expect(recordReport).toHaveBeenCalledWith("job-1", { kind: "skates_dollies", value: "1" });
  });

  it("explains a conflict (already recorded) and reloads the history", async () => {
    const recordOdometer = vi.fn().mockRejectedValue(new ApiError("This job already has a odometer loaded recorded (48213.000). A supervisor or owner can correct it; it's never overwritten.", 409));
    const { view, load } = setup({ status: "loaded" }, [], { recordOdometer });
    await settle();
    change(byLabel<HTMLInputElement>(view, "Odometer when loaded"), "48214");
    submit(view, "Odometer when loaded");
    await settle();
    expect(view.textContent).toContain("never overwritten. Contact dispatch if it needs fixing.");
    expect(load).toHaveBeenCalledTimes(2);
  });

  it.each([
    [new ApiError("Only the job's active driver reports through the driver app.", 403), "Only the driver assigned to this job can record this."],
    [new ApiError("Not found", 404), "This job is no longer assigned to you."],
    [new ApiError("The at-destination odometer (100) is lower than the loaded reading (200); loaded miles can't be negative.", 422), "The at-destination odometer (100) is lower than the loaded reading (200); loaded miles can't be negative."],
    [new TypeError("Failed to fetch"), "Not saved. Check your signal and try again; repeating the same entry is safe."]
  ])("shows %s as a clear message", async (error, message) => {
    const recordOdometer = vi.fn().mockRejectedValue(error);
    const { view } = setup({ status: "at_dest" }, [], { recordOdometer });
    await settle();
    change(byLabel<HTMLInputElement>(view, "Odometer at destination"), "100");
    submit(view, "Odometer at destination");
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe(message);
  });

  it("ignores a second submit while saving and keeps the typed value for a retry", async () => {
    let fail!: (err: unknown) => void;
    const recordReport = vi.fn(() => new Promise<Measurement>((_, reject) => { fail = reject; }));
    const { view } = setup({ status: "on_scene" }, [], { recordReport });
    await settle();
    change(byLabel<HTMLInputElement>(view, "Winch feet"), "35.5");
    submit(view, "Winch feet");
    submit(view, "Winch feet");
    expect(recordReport).toHaveBeenCalledTimes(1);
    fail(new TypeError("Failed to fetch"));
    await settle();
    expect(byLabel<HTMLInputElement>(view, "Winch feet").value).toBe("35.5");
  });
});

describe("measurement API client", () => {
  it("uses company- and job-scoped URLs, decimal strings and driver_app", async () => {
    const ok = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(ok([]))
      .mockResolvedValueOnce(ok(row("a", "odometer_loaded", "48213.000"), 201))
      .mockResolvedValueOnce(ok(row("b", "winch_feet", "35.500"), 201));
    vi.stubGlobal("fetch", fetchMock);
    await api.measurements("co-1", "job-1");
    await api.recordOdometer("co-1", "csrf-1", "job-1", { stage: "loaded", reading: "48213" });
    await api.recordDriverReport("co-1", "csrf-1", "job-1", { kind: "winch_feet", value: "35.5" });
    expect(fetchMock.mock.calls.map(call => call[0])).toEqual([
      "/api/v1/companies/co-1/jobs/job-1/measurements",
      "/api/v1/companies/co-1/jobs/job-1/measurements/odometer",
      "/api/v1/companies/co-1/jobs/job-1/measurements/driver-reports"
    ]);
    expect(fetchMock.mock.calls[1][1].body).toBe('{"stage":"loaded","reading":"48213"}');
    expect(fetchMock.mock.calls[2][1].body).toBe('{"kind":"winch_feet","value":"35.5","report_method":"driver_app"}');
    expect(new Headers(fetchMock.mock.calls[2][1].headers).get("X-CSRF-Token")).toBe("csrf-1");
  });
});
