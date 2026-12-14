import { describe, expect, it, vi } from "vitest";
import { ApiError, type Job, type Measurement } from "./api";
import { DispatchMeasurements, type DispatchMeasurementsApi } from "./DispatchMeasurements";
import { byLabel, change, click, render, settle } from "./testDom";

const job = (overrides: Partial<Job> = {}): Job => ({
  id: "job-1", number: 7, version: 3, source: "phone", service_type: "tow", status: "at_dest",
  urgency: null, pickup_address: "1 Main St", pickup_notes: null, destination_address: "2 Main St",
  destination_notes: null, created_at: "2026-11-30T12:00:00Z", ...overrides
});
const row = (id: string, kind: string, value: string, extra: Partial<Measurement> = {}): Measurement => ({
  id, job_id: "job-1", kind, value, provider: null, source: null, on_behalf_reason: null, recorded_by_user_id: "u1",
  recorded_at: "2026-11-30T13:00:00Z", reported_at: null, reported_by_user_id: "u1", report_method: null,
  supersedes_id: null, correction_reason: null, ...extra
});
const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement | undefined;
const submit = (view: HTMLElement, form: string) => click(view.querySelector(`form[aria-label='${form}'] button.primary`)!);

function setup(overrides: Partial<Job> = {}, rows: Measurement[] = [], handlers: Partial<DispatchMeasurementsApi> = {}) {
  const made = (kind: string, value: string) => row("new", kind, value);
  const measurementsApi: DispatchMeasurementsApi = {
    load: vi.fn(async () => rows),
    odometerForDriver: vi.fn(async body => made(`odometer_${body.stage}`, body.reading)),
    relayReport: vi.fn(async body => made(body.kind, body.value)),
    correctOdometer: vi.fn(async body => made("odometer_at_dest", body.reading)),
    deadhead: vi.fn(async body => made("deadhead_miles", body.miles)),
    routingEstimate: vi.fn(async body => made("routing_estimate", body.loaded_miles)),
    ...handlers
  };
  return { measurementsApi, view: render(<DispatchMeasurements job={job(overrides)} measurementsApi={measurementsApi} />) };
}

describe("DispatchMeasurements", () => {
  it("is hidden before the job is under way and for non-towing jobs", async () => {
    expect(setup({ status: "quoted" }).view.textContent).toBe("");
    expect(setup({ service_type: "lockout" }).view.textContent).toBe("");
  });

  it("shows who entered what, and marks replaced readings", async () => {
    const { view } = setup({}, [
      row("a", "odometer_loaded", "100", { on_behalf_reason: "App was down" }),
      row("b", "odometer_loaded", "110", { supersedes_id: "a", correction_reason: "Typo" }),
      row("c", "winch_feet", "20", { report_method: "radio" })
    ]);
    await settle();
    const items = [...view.querySelectorAll(".measurement-list li")];
    expect(items[0].className).toBe("superseded");
    expect(items[0].textContent).toContain("entered for the driver: App was down");
    expect(items[1].textContent).toContain("correction: Typo");
    expect(items[2].textContent).toContain("relayed by radio");
  });

  it("enters a missing odometer reading for the driver, with a required reason", async () => {
    const { view, measurementsApi } = setup({}, [row("a", "odometer_loaded", "100")]);
    await settle();
    click(button(view, "Enter an odometer reading for the driver")!);
    expect(byLabel<HTMLSelectElement>(view, "Reading").value).toBe("at_dest");  // loaded is already there
    change(byLabel<HTMLInputElement>(view, "Odometer"), "142.5");
    submit(view, "Odometer for the driver");
    await settle();
    expect(measurementsApi.odometerForDriver).not.toHaveBeenCalled();
    expect(view.textContent).toContain("Enter a reason");
    change(byLabel<HTMLInputElement>(view, "Why you're entering it"), "Driver phoned it in");
    submit(view, "Odometer for the driver");
    await settle();
    expect(measurementsApi.odometerForDriver).toHaveBeenCalledWith({ stage: "at_dest", reading: "142.5", reason: "Driver phoned it in" });
    expect(measurementsApi.load).toHaveBeenCalledTimes(2);
  });

  it("relays a driver report with how it was received", async () => {
    const { view, measurementsApi } = setup({ status: "on_scene" });
    await settle();
    expect(button(view, "Record deadhead miles")).toBeUndefined();  // only after drop-off
    click(button(view, "Enter what the driver reported")!);
    change(byLabel<HTMLSelectElement>(view, "What"), "skates_dollies");
    change(byLabel<HTMLSelectElement>(view, "Used?"), "1");
    change(byLabel<HTMLSelectElement>(view, "How the driver told you"), "in_person");
    submit(view, "Driver report");
    await settle();
    expect(measurementsApi.relayReport).toHaveBeenCalledWith({ kind: "skates_dollies", value: "1", report_method: "in_person" });
  });

  it("records deadhead and a routing estimate with its source", async () => {
    const { view, measurementsApi } = setup();
    await settle();
    click(button(view, "Record deadhead miles")!);
    change(byLabel<HTMLInputElement>(view, "Miles from drop-off"), "12");
    submit(view, "Deadhead miles");
    await settle();
    expect(measurementsApi.deadhead).toHaveBeenCalledWith({ miles: "12", source: "dispatcher_entered" });
    click(button(view, "Record a routing estimate")!);
    change(byLabel<HTMLInputElement>(view, "Loaded miles"), "18.4");
    submit(view, "Routing estimate");
    await settle();
    expect(measurementsApi.routingEstimate).not.toHaveBeenCalled();
    change(byLabel<HTMLInputElement>(view, "Where the miles came from"), "Google Maps route");
    submit(view, "Routing estimate");
    await settle();
    expect(measurementsApi.routingEstimate).toHaveBeenCalledWith({ loaded_miles: "18.4", provider: "Google Maps route" });
  });

  it("corrects the current reading and shows a refusal for a role without the permission", async () => {
    const correctOdometer = vi.fn(async () => { throw new ApiError("Missing permission jobs.measurements.correct.", 403); });
    const { view } = setup({ status: "completed" }, [row("a", "odometer_loaded", "100"), row("b", "odometer_at_dest", "140")], { correctOdometer });
    await settle();
    click(button(view, "Correct an odometer reading")!);
    change(byLabel<HTMLSelectElement>(view, "Reading"), "at_dest");
    change(byLabel<HTMLInputElement>(view, "Corrected odometer"), "141");
    change(byLabel<HTMLInputElement>(view, "Reason for the correction"), "Misread");
    submit(view, "Correct odometer");
    await settle();
    expect(correctOdometer).toHaveBeenCalledWith({ stage: "at_dest", corrects_id: "b", reading: "141", reason: "Misread" });
    expect(view.textContent).toContain("Corrections need a supervisor or owner");
  });
});
