import { describe, expect, it, vi } from "vitest";
import { ApiError, type WebIntake, type WebRequest } from "./api";
import { byLabel, change, click, render, settle } from "./testDom";
import { WebIntakeSettings, WebRequestsPanel, webRequestPrefill, type WebIntakeApi, type WebRequestsApi } from "./WebRequests";

const request = (over: Partial<WebRequest> = {}): WebRequest => ({
  id: "r1", status: "new", lead: "service", customer_name: "Pat Rivera", phone: "+13525550142", email: "pat@example.com",
  pickup_address: "I-75 NB near exit 350, Ocala FL", pickup_lat: "29.187233", pickup_lng: "-82.140091",
  destination_address: "9 Depot Rd, Ocala FL", service: "tow", service_label: "Towing", vehicle: "2014 Mazda 6",
  problem: "Won't start.", when_needed: "Right now", site_origin: null, received_at: "2026-12-25T17:00:00Z",
  reviewed_at: null, job_id: null, dismiss_reason: null, ...over
});

const panelApi = (rows: WebRequest[]): WebRequestsApi => ({
  list: vi.fn(async () => rows),
  dismiss: vi.fn(async (id: string, reason: string) => ({ ...request({ id }), status: "dismissed" as const, dismiss_reason: reason }))
});

describe("webRequestPrefill", () => {
  it("fills the New call form from the request", () => {
    const fill = webRequestPrefill(request());
    expect(fill).toMatchObject({
      name: "Pat Rivera", phone: "(352) 555-0142", email: "pat@example.com", serviceType: "tow",
      pickup: "I-75 NB near exit 350, Ocala FL", destination: "9 Depot Rd, Ocala FL", pickupLat: "29.187233"
    });
    expect(fill.pickupNotes).toContain("Website request: Towing.");
    expect(fill.pickupNotes).toContain("Vehicle: 2014 Mazda 6.");
    expect(fill.pickupNotes).toContain("What happened: Won't start.");
  });

  it("leaves the service empty when the form doesn't offer it yet", () => {
    expect(webRequestPrefill(request({ service: "winch_out" })).serviceType).toBe("");
    expect(webRequestPrefill(request({ service: null, service_label: "Motorcycle towing" })).serviceType).toBe("");
  });
});

describe("WebRequestsPanel", () => {
  it("lists tow requests and hands one to the call form", async () => {
    const api = panelApi([request()]);
    const onTake = vi.fn();
    const view = render(<WebRequestsPanel api={api} onTake={onTake} />);
    await settle();
    expect(api.list).toHaveBeenCalledWith("dispatch");
    expect(view.textContent).toContain("Web tow requests");
    expect(view.textContent).toContain("Pat Rivera");
    expect(view.querySelector("a[href='tel:+13525550142']")?.textContent).toBe("(352) 555-0142");
    expect(view.textContent).toContain("GPS pin");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Take as call")!);
    expect(onTake).toHaveBeenCalledWith(expect.objectContaining({ id: "r1" }));
  });

  it("dismisses with a reason", async () => {
    const api = panelApi([request()]);
    const view = render(<WebRequestsPanel api={api} onTake={vi.fn()} />);
    await settle();
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Dismiss")!);
    change(byLabel<HTMLSelectElement>(view, "Reason"), "Duplicate");
    click(view.querySelector("form button.secondary")!);
    await settle();
    expect(api.dismiss).toHaveBeenCalledWith("r1", "Duplicate");
  });

  it("shows quote callbacks separately with shop reasons", async () => {
    const api = panelApi([request({ lead: "shop", service: null, service_label: "Auto repair" })]);
    const view = render(<WebRequestsPanel api={api} queue="quote" onTake={vi.fn()} />);
    await settle();
    expect(api.list).toHaveBeenCalledWith("quote");
    expect(view.textContent).toContain("Quote callbacks");
    expect(view.textContent).toContain("Shop work");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Done")!);
    const options = [...byLabel<HTMLSelectElement>(view, "Reason").options].map(o => o.value);
    expect(options[0]).toBe("Called back with a quote");
  });

  it("shows nothing when the queue is empty or the role can't see it", async () => {
    const empty = render(<WebRequestsPanel api={panelApi([])} onTake={vi.fn()} />);
    await settle();
    expect(empty.textContent).toBe("");
    const denied: WebRequestsApi = { list: vi.fn(async () => { throw new ApiError("no", 403); }), dismiss: vi.fn() };
    const hidden = render(<WebRequestsPanel api={denied} onTake={vi.fn()} />);
    await settle();
    expect(hidden.textContent).toBe("");
  });
});

describe("WebIntakeSettings", () => {
  const settings = (over: Partial<WebIntake> = {}): WebIntake => ({ enabled: false, key_hint: null, alert_email: null, updated_at: null, ...over });
  const intakeApi = (over: Partial<WebIntakeApi> = {}): WebIntakeApi => ({
    load: vi.fn(async () => settings()),
    createKey: vi.fn(async () => ({ ...settings({ enabled: true, key_hint: "stmwi_abcd" }), key: "stmwi_abcdefghijklmnop" })),
    removeKey: vi.fn(async () => settings()),
    setAlertEmail: vi.fn(async (email: string | null) => settings({ alert_email: email })),
    ...over
  });

  it("shows a new key once and saves the alert email", async () => {
    const api = intakeApi();
    const view = render(<WebIntakeSettings api={api} />);
    await settle();
    expect(view.textContent).toContain("Off.");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Make website key")!);
    await settle();
    expect(byLabel<HTMLInputElement>(view, "New website key").value).toBe("stmwi_abcdefghijklmnop");
    expect(view.textContent).toContain("won't be shown again");
    change(byLabel<HTMLInputElement>(view, "Email each new request to"), "dispatch@bigjays.example");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Save alert email")!);
    await settle();
    expect(api.setAlertEmail).toHaveBeenCalledWith("dispatch@bigjays.example");
  });

  it("asks before replacing a live key", async () => {
    const api = intakeApi({ load: vi.fn(async () => settings({ enabled: true, key_hint: "stmwi_old1" })) });
    const view = render(<WebIntakeSettings api={api} />);
    await settle();
    expect(view.textContent).toContain("stmwi_old1");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Replace key")!);
    expect(api.createKey).not.toHaveBeenCalled();
    expect(view.textContent).toContain("stops working right away");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Make a new key")!);
    await settle();
    expect(api.createKey).toHaveBeenCalledTimes(1);
  });

  it("is hidden from people who can't manage settings", async () => {
    const view = render(<WebIntakeSettings api={intakeApi({ load: vi.fn(async () => { throw new ApiError("no", 403); }) })} />);
    await settle();
    expect(view.textContent).toBe("");
  });
});
