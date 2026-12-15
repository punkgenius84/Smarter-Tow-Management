import { useCallback, useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type RateRule, type RateSchedule, type ScheduleRevision } from "./api";
import { basisPointsPercent, decimalMoney, nonNegativeDecimalError, normalizeDecimal } from "./decimal";
import { describeRule, RateSchedules, ruleChanges, ruleConditions } from "./RateSchedules";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => vi.unstubAllGlobals());

const rule = (id: string, computation: string, extra: Partial<RateRule> = {}): RateRule => ({
  id, computation, mode: "charge", description: id.replaceAll("_", " "), amount: null, rate: null, quantity_key: null,
  included_qty: "0", tiers: [], basis_points: null, targets: [], applies_when: { service_types: ["tow"] }, ...extra
});
const rules = [
  rule("tow_hookup", "flat", { description: "Standard tow hookup", amount: "125.00" }),
  rule("tow_loaded_miles", "per_unit_with_included", { description: "Loaded miles", rate: "4.50", quantity_key: "loaded_miles", included_qty: "5" }),
  rule("fuel_pct", "percentage", { description: "Fuel surcharge", basis_points: 250, targets: ["tow_hookup"] })
];
const schedule = (id: string, version: number, status: string, ruleSet: RateRule[] = rules, key = "big-jays-standard"): RateSchedule => ({
  id, schedule_key: key, version, layer: "company", currency: "USD", service_types: ["tow", "lockout"],
  effective_from: "2026-11-29T05:00:00Z", status, definition: { rules: ruleSet, time_windows: [] },
  content_sha256: "x", created_at: "2026-11-29T05:00:00Z", published_at: status === "published" ? "2026-11-29T06:00:00Z" : null
});
const v1 = schedule("v1", 1, "published");
const v2draft = schedule("v2", 2, "draft", [{ ...rules[0], amount: "135.00" }, rules[1], rules[2]]);

function setup(rows: RateSchedule[] = [v1], overrides: Partial<{
  list: () => Promise<RateSchedule[]>;
  revise: (body: ScheduleRevision) => Promise<RateSchedule>;
  publish: (versionId: string, pin: string) => Promise<RateSchedule>;
  setPin: (pin: string, password: string, code?: string) => Promise<void>;
  pinCode: { required: () => Promise<boolean>; send: () => Promise<string> };
}> = {}) {
  const list = vi.fn(overrides.list ?? (async () => rows));
  const revise = vi.fn(overrides.revise ?? (async (_: ScheduleRevision) => schedule("v9", 9, "draft")));
  const publish = vi.fn(overrides.publish ?? (async (id: string) => ({ ...schedule(id, 2, "published") })));
  const setPin = vi.fn(overrides.setPin ?? (async () => undefined));
  const view = render(<RateSchedules list={list} revise={revise} publish={publish} setPin={setPin} pinCode={overrides.pinCode} approverLabel="owner@example.com" />);
  return { view, list, revise, publish, setPin };
}
const button = (view: HTMLElement, text: string | RegExp) =>
  [...view.querySelectorAll("button")].find(item => typeof text === "string" ? item.textContent === text : text.test(item.textContent ?? "")) as HTMLButtonElement | undefined;
const alertText = (view: HTMLElement) => view.querySelector("[role=alert]")?.textContent;

describe("decimal helpers", () => {
  it("validates non-negative decimal strings", () => {
    expect(nonNegativeDecimalError("125.00")).toBe("");
    expect(nonNegativeDecimalError("0")).toBe("");
    for (const bad of ["", "-1", "1e2", "12.", ".5", "1,000", "abc", "1.23456"]) expect(nonNegativeDecimalError(bad)).not.toBe("");
  });
  it("normalizes for comparison without floats", () => {
    expect(normalizeDecimal("0125.500")).toBe("125.5");
    expect(normalizeDecimal("3.000")).toBe("3");
    expect(normalizeDecimal("12345678901234567890.10")).toBe("12345678901234567890.1");
    expect(normalizeDecimal(null)).toBeNull();
  });
  it("formats money strings and basis points exactly", () => {
    expect(decimalMoney("125.00", "USD")).toBe("$125.00");
    expect(decimalMoney("0.1", "EUR")).toBe("0.1 EUR");
    expect(decimalMoney(null, "USD")).toBe("—");
    expect([5, 250, 1000, 12345].map(basisPointsPercent)).toEqual(["0.05%", "2.5%", "10%", "123.45%"]);
  });
});

describe("describeRule and ruleChanges", () => {
  it("summarizes each computation in plain language", () => {
    expect(rules.map(item => describeRule(item, "USD"))).toEqual([
      "$125.00 flat", "$4.50 per loaded mile after 5 included", "2.5% of tow hookup"
    ]);
    expect(describeRule(rule("tiers", "graduated_tiers", { quantity_key: "miles", tiers: [{ up_to: "10", rate: "5.00" }, { up_to: null, rate: "4.00" }] }), "USD"))
      .toBe("Graduated tiers: $5.00 per mile up to 10; $4.00 per mile up to no limit");
    expect(describeRule(rule("min", "minimum_charge", { amount: "75.00" }), "USD")).toBe("Minimum charge $75.00");
  });
  it("lists only real value changes against the latest published version", () => {
    expect(ruleChanges(v2draft, v1)).toEqual([{ id: "tow_hookup", field: "amount", from: "125.00", to: "135.00" }]);
    expect(ruleChanges(schedule("v3", 3, "draft", [{ ...rules[0], amount: "125.0" }]), v1)).toEqual([]);
  });
});

describe("ruleConditions", () => {
  const when = (applies_when: Record<string, unknown>) => ruleConditions(rule("r", "flat", { applies_when }));

  it("says the rule follows the schedule's services when it has no service filter", () => {
    expect(when({ service_types: [], tow_authorities: [], vehicle_classes: [], truck_classes: [], zones: [], time_windows: [], measurements: [] }))
      .toEqual(["All services in this schedule"]);
    expect(ruleConditions(rule("r", "flat", { applies_when: undefined }))).toEqual(["All services in this schedule"]);
  });

  it("shows a measurement-only condition instead of implying it always applies", () => {
    expect(when({ service_types: [], measurements: ["winch_feet"] }))
      .toEqual(["All services in this schedule", "Only when recorded: winch feet (more than 0)"]);
  });

  it("shows a vehicle-class-only condition", () => {
    expect(when({ service_types: [], vehicle_classes: ["heavy"] })).toEqual(["All services in this schedule", "Vehicle class: heavy"]);
  });

  it("shows every engine dimension together", () => {
    expect(when({
      service_types: ["tow", "transport"], tow_authorities: ["police"], vehicle_classes: ["medium", "heavy"],
      truck_classes: ["heavy"], zones: ["zone_2"], time_windows: ["after_hours", "weekend"], measurements: ["winch_feet", "skates_dollies"]
    })).toEqual([
      "Services: tow, transport", "Tow authority: police", "Vehicle class: medium or heavy", "Truck class: heavy",
      "Zone: zone 2", "Time window: after hours or weekend", "Only when recorded: winch feet and skates dollies (more than 0)"
    ]);
  });

  it("never hides an unrecognized condition", () => {
    expect(when({ service_types: ["tow"], customer_tiers: ["gold"] })).toEqual(["Services: tow", "Customer tiers: gold"]);
  });
});

describe("RateSchedules list", () => {
  it("shows loading, then versions grouped by schedule with the latest published version's rules", async () => {
    let resolve!: (rows: RateSchedule[]) => void;
    const { view } = setup([], { list: () => new Promise(res => { resolve = res; }) });
    expect(view.querySelector("[role=status]")?.textContent).toBe("Loading rate schedules…");
    resolve([v2draft, v1, schedule("o1", 1, "published", [rules[0]], "after-hours")]);
    await settle();
    expect([...view.querySelectorAll(".schedule-versions h3")].map(item => item.textContent)).toEqual(["after-hours", "big-jays-standard"]);
    expect([...view.querySelectorAll(".version-row")].map(item => item.textContent)).toEqual([
      expect.stringContaining("v1latest published"), expect.stringContaining("v2draft"), expect.stringContaining("v1latest published")
    ]);
    click(view.querySelectorAll(".version-row")[2]);
    const cells = [...view.querySelectorAll(".rules-table tbody tr")].map(row => [...row.querySelectorAll("td")].slice(0, 3).map(cell => cell.textContent));
    expect(cells).toEqual([
      ["Standard tow hookuptow_hookup", "$125.00 flat", "Services: tow"],
      ["Loaded milestow_loaded_miles", "$4.50 per loaded mile after 5 included", "Services: tow"],
      ["Fuel surchargefuel_pct", "2.5% of tow hookup", "Services: tow"]
    ]);
  });

  it("lists every condition in the rules table, not just services", async () => {
    const conditional = schedule("c1", 1, "published", [
      rule("winching", "per_unit", { description: "Winching", rate: "2.00", quantity_key: "winch_feet", applies_when: { service_types: [], measurements: ["winch_feet"] } }),
      rule("heavy_hookup", "flat", { description: "Heavy hookup", amount: "300.00", applies_when: { service_types: [], vehicle_classes: ["heavy"] } })
    ]);
    const { view } = setup([conditional]);
    await settle();
    const cells = [...view.querySelectorAll(".rules-table tbody tr")].map(row => [...row.querySelectorAll(".rule-conditions li")].map(item => item.textContent));
    expect(cells).toEqual([
      ["All services in this schedule", "Only when recorded: winch feet (more than 0)"],
      ["All services in this schedule", "Vehicle class: heavy"]
    ]);
    expect(view.querySelector(".rules-table th:nth-child(3)")?.textContent).toBe("Applies when");
    expect(view.textContent).not.toMatch(/All services(?! in this schedule)/);
  });

  it("calls the highest published version 'latest published', not live, and flags a future effective date", async () => {
    const future = { ...schedule("v2", 2, "published", [{ ...rules[0], amount: "150.00" }]), effective_from: "2999-01-01T05:00:00Z" };
    const { view } = setup([future, v1]);
    await settle();
    const versions = [...view.querySelectorAll(".version-row")].map(item => item.textContent);
    expect(versions[0]).toContain("latest published");
    expect(versions[0]).toContain("not in effect yet");
    expect(versions[1]).toContain("published");
    expect(versions[1]).not.toContain("not in effect yet");
    expect(view.querySelector(".schedule-detail")?.textContent).toContain("(not in effect yet)");
    expect(view.textContent?.toLowerCase()).not.toMatch(/\blive\b/);
  });

  it("shows an empty state", async () => {
    const { view } = setup([]);
    await settle();
    expect(view.textContent).toContain("This company has no rate schedules yet");
  });

  it("shows permission-denied, and retries a general failure", async () => {
    const denied = setup([], { list: async () => { throw new ApiError("Missing permission pricing.schedule.view.", 403); } });
    await settle();
    expect(alertText(denied.view)).toBe("Your role can't view rate schedules in this company.");

    const list = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce([v1]);
    const { view } = setup([], { list });
    await settle();
    expect(alertText(view)).toBe("Rate schedules could not be loaded.");
    click(button(view, "Try again")!);
    await settle();
    expect(list).toHaveBeenCalledTimes(2);
    expect(view.querySelectorAll(".rules-table tbody tr")).toHaveLength(3);
  });
});

describe("RateSchedules tenant switching", () => {
  it("clears the previous company's schedules and ignores its late response", async () => {
    const pending: Record<string, (rows: RateSchedule[]) => void> = {};
    const loader = vi.fn((companyId: string) => new Promise<RateSchedule[]>(res => { pending[companyId] = res; }));
    function Harness() {
      const [companyId, setCompanyId] = useState("co-a");
      const list = useCallback(() => loader(companyId), [companyId]);
      return <>
        <button type="button" onClick={() => setCompanyId("co-b")}>switch</button>
        <RateSchedules key={companyId} list={list} revise={vi.fn()} publish={vi.fn()} setPin={vi.fn()} approverLabel="me" />
      </>;
    }
    const view = render(<Harness />);
    pending["co-a"]([schedule("a1", 1, "published", rules, "company-a-rates")]);
    await settle();
    expect(view.textContent).toContain("company-a-rates");

    click(button(view, "switch")!);
    expect(loader).toHaveBeenLastCalledWith("co-b");
    expect(view.textContent).not.toContain("company-a-rates");
    expect(view.querySelector("[role=status]")?.textContent).toBe("Loading rate schedules…");

    pending["co-a"]([schedule("a2", 2, "published", rules, "company-a-late")]);
    pending["co-b"]([schedule("b1", 1, "published", rules, "company-b-rates")]);
    await settle();
    expect(view.textContent).toContain("company-b-rates");
    expect(view.textContent).not.toContain("company-a");
  });
});

describe("RateSchedules one-rule revision", () => {
  async function openEditor(rows = [v1], ruleIndex = 0, overrides = {}) {
    const ctx = setup(rows, overrides);
    await settle();
    click(view(ctx).querySelectorAll(".rules-table tbody tr")[ruleIndex].querySelector("button")!);
    return ctx;
  }
  const view = (ctx: { view: HTMLElement }) => ctx.view;

  it("offers price changes only on the latest published version, for flat and per-unit rules", async () => {
    const { view: v } = setup([v2draft, v1]);
    await settle();
    const live = [...v.querySelectorAll(".rules-table tbody tr")].map(row => row.querySelector("button")?.textContent ?? null);
    expect(live).toEqual(["Change price", "Change price", null]);
    click(v.querySelectorAll(".version-row")[0]);
    expect(v.querySelector(".rules-table tbody button")).toBeNull();
  });

  it("sends only the changed field, as a decimal string, with effective date and reason", async () => {
    const ctx = await openEditor();
    const v = ctx.view;
    change(byLabel<HTMLInputElement>(v, "New amount"), "135.00");
    change(byLabel<HTMLInputElement>(v, "Takes effect"), "2026-12-01T00:00");
    change(byLabel<HTMLInputElement>(v, "Reason"), " Fuel costs ");
    click(button(v, "Create draft")!);
    await settle();
    expect(ctx.revise).toHaveBeenCalledTimes(1);
    const body = ctx.revise.mock.calls[0][0];
    expect(body).toEqual({
      schedule_key: "big-jays-standard", rule_id: "tow_hookup", reason: "Fuel costs",
      effective_from: new Date("2026-12-01T00:00").toISOString(), amount: "135.00"
    });
    expect(typeof body.amount).toBe("string");
    expect(v.querySelector(".success-note")?.textContent).toBe("Draft v9 created. Review it below, then publish it with your PIN.");
    expect(ctx.list).toHaveBeenCalledTimes(2);
  });

  it("for a per-unit-with-included rule, sends only included_qty when only that changes", async () => {
    const ctx = await openEditor([v1], 1);
    change(byLabel<HTMLInputElement>(ctx.view, "Included quantity"), "10");
    change(byLabel<HTMLInputElement>(ctx.view, "Takes effect"), "2026-12-01T00:00");
    change(byLabel<HTMLInputElement>(ctx.view, "Reason"), "More included miles");
    click(button(ctx.view, "Create draft")!);
    await settle();
    const body = ctx.revise.mock.calls[0][0];
    expect(body.included_qty).toBe("10");
    expect("rate" in body).toBe(false);
    expect("amount" in body).toBe(false);
  });

  it.each([
    [{ amount: "1e2" }, "amount: Use digits only"],
    [{ amount: "-5" }, "amount: Use digits only"],
    [{ amount: "125.0" }, "Change at least one value first."],
    [{ amount: "130", effective: "" }, "Choose when the new price takes effect."],
    [{ amount: "130", reason: " " }, "Give a reason for the change"]
  ])("blocks %j before calling the server", async (input, message) => {
    const ctx = await openEditor();
    change(byLabel<HTMLInputElement>(ctx.view, "New amount"), input.amount);
    change(byLabel<HTMLInputElement>(ctx.view, "Takes effect"), "effective" in input ? input.effective! : "2026-12-01T00:00");
    change(byLabel<HTMLInputElement>(ctx.view, "Reason"), "reason" in input ? input.reason! : "Because");
    click(button(ctx.view, "Create draft")!);
    expect(alertText(ctx.view)).toContain(message);
    expect(ctx.revise).not.toHaveBeenCalled();
  });

  it.each([
    [new ApiError("Missing permission pricing.schedule.edit_draft.", 403), "Missing permission pricing.schedule.edit_draft.", 1],
    [new ApiError("Those are already the current values.", 422), "Those are already the current values.", 1],
    [new ApiError("Someone else just drafted this schedule version; retry.", 409), "Someone else just drafted this schedule version; retry. The list has been reloaded.", 2],
    [new TypeError("Failed to fetch"), "Couldn't draft this change. Check your connection and try again.", 1]
  ])("shows a server failure clearly (%s)", async (error, message, listCalls) => {
    const ctx = await openEditor([v1], 0, { revise: async () => { throw error; } });
    change(byLabel<HTMLInputElement>(ctx.view, "New amount"), "130");
    change(byLabel<HTMLInputElement>(ctx.view, "Takes effect"), "2026-12-01T00:00");
    change(byLabel<HTMLInputElement>(ctx.view, "Reason"), "Because");
    click(button(ctx.view, "Create draft")!);
    await settle();
    expect(alertText(ctx.view)).toBe(message);
    expect(ctx.list).toHaveBeenCalledTimes(listCalls);
  });
});

describe("RateSchedules publishing with PIN", () => {
  async function openDraft(rows = [v2draft, v1], overrides = {}) {
    const ctx = setup(rows, overrides);
    await settle();
    click([...ctx.view.querySelectorAll(".version-row")].find(item => item.textContent?.includes("v2"))!);
    return ctx;
  }

  it("shows what the draft changes and publishes with the signed-in approver's PIN", async () => {
    const ctx = await openDraft();
    expect(ctx.view.querySelector(".draft-review li")?.textContent).toBe("tow_hookup amount: 125.00 → 135.00");
    expect(ctx.view.textContent).toContain("Approving as owner@example.com");
    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "123");
    click(button(ctx.view, "Publish v2")!);
    expect(alertText(ctx.view)).toBe("Enter your 6-digit approval PIN.");
    expect(ctx.publish).not.toHaveBeenCalled();

    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "482913");
    click(button(ctx.view, "Publish v2")!);
    await settle();
    expect(ctx.publish).toHaveBeenCalledWith("v2", "482913");
    expect(ctx.view.querySelector(".success-note")?.textContent).toBe("big-jays-standard v2 is published.");
    expect(ctx.list).toHaveBeenCalledTimes(2);
  });

  it("clears the PIN and shows the server's message when approval fails", async () => {
    const ctx = await openDraft(undefined, { publish: async () => { throw new ApiError("Price approval failed. Check the approver and PIN, or try later.", 403); } });
    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "482913");
    click(button(ctx.view, "Publish v2")!);
    await settle();
    expect(alertText(ctx.view)).toBe("Price approval failed. Check the approver and PIN, or try later.");
    expect(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN").value).toBe("");
  });

  it("reloads on a conflict (already published)", async () => {
    const ctx = await openDraft(undefined, { publish: async () => { throw new ApiError("big-jays-standard v2 is already published.", 409); } });
    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "482913");
    click(button(ctx.view, "Publish v2")!);
    await settle();
    expect(alertText(ctx.view)).toBe("big-jays-standard v2 is already published. The list has been reloaded.");
    expect(ctx.list).toHaveBeenCalledTimes(2);
  });

  it("requires confirmation to publish a draft older than the latest published version", async () => {
    const v3 = schedule("v3", 3, "published", [{ ...rules[0], amount: "140.00" }, rules[1], rules[2]]);
    const ctx = await openDraft([v3, v2draft, v1]);
    expect(ctx.view.textContent).toContain("This draft is older than the latest published v3.");
    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "482913");
    click(button(ctx.view, "Publish v2")!);
    expect(alertText(ctx.view)).toBe("Confirm that you want to publish an older draft.");
    expect(ctx.publish).not.toHaveBeenCalled();
    click(ctx.view.querySelector(".publish-form input[type=checkbox]")!);
    change(byLabel<HTMLInputElement>(ctx.view, "Your approval PIN"), "482913");
    click(button(ctx.view, "Publish v2")!);
    await settle();
    expect(ctx.publish).toHaveBeenCalledTimes(1);
  });
});

describe("RateSchedules approval PIN setup", () => {
  async function openPin(overrides = {}) {
    const ctx = setup([v1], overrides);
    await settle();
    click(button(ctx.view, "Set my approval PIN")!);
    return ctx;
  }
  const fill = (v: HTMLElement, pin: string, repeat: string, password: string) => {
    change(byLabel<HTMLInputElement>(v, "New 6-digit PIN"), pin);
    change(byLabel<HTMLInputElement>(v, "Repeat PIN"), repeat);
    change(byLabel<HTMLInputElement>(v, "Account password"), password);
    click(button(v, "Save PIN")!);
  };

  it.each([
    ["12345", "12345", "pw", "Your approval PIN must be exactly 6 digits."],
    ["482913", "482914", "pw", "The two PINs don't match."],
    ["482913", "482913", "", "Enter your account password to set a PIN."]
  ])("validates %s / %s before sending", async (pin, repeat, password, message) => {
    const ctx = await openPin();
    fill(ctx.view, pin, repeat, password);
    expect(alertText(ctx.view)).toBe(message);
    expect(ctx.setPin).not.toHaveBeenCalled();
  });

  it("saves the PIN with the account password and clears the fields", async () => {
    const ctx = await openPin();
    fill(ctx.view, "482913", "482913", "correct horse");
    await settle();
    expect(ctx.setPin).toHaveBeenCalledWith("482913", "correct horse");
    expect(ctx.view.querySelector(".success-note")?.textContent).toBe("Your approval PIN is saved.");
    expect(ctx.view.querySelector(".pin-form")).toBeNull();
  });

  it("shows the server's reason when the PIN is refused", async () => {
    const ctx = await openPin({ setPin: async () => { throw new ApiError("Choose a less guessable PIN (no repeated or sequential digits).", 422); } });
    fill(ctx.view, "123456", "123456", "pw");
    await settle();
    expect(alertText(ctx.view)).toBe("Choose a less guessable PIN (no repeated or sequential digits).");
    expect(byLabel<HTMLInputElement>(ctx.view, "Account password").value).toBe("");
  });

  it("asks for no email code when the server doesn't need one", async () => {
    const ctx = await openPin({ pinCode: { required: async () => false, send: vi.fn() } });
    await settle();
    expect(button(ctx.view, "Email me a code")).toBeUndefined();
  });

  it("emails a code and sends it with the PIN when the server needs one", async () => {
    const send = vi.fn(async () => "We've emailed you a code. It works once, for 10 minutes.");
    const ctx = await openPin({ pinCode: { required: async () => true, send } });
    await settle();
    fill(ctx.view, "482913", "482913", "correct horse");
    expect(alertText(ctx.view)).toBe("Enter the 8-digit code from your email.");
    expect(ctx.setPin).not.toHaveBeenCalled();
    click(button(ctx.view, "Email me a code")!);
    await settle();
    expect(send).toHaveBeenCalledTimes(1);
    expect(ctx.view.querySelector(".success-note")?.textContent).toContain("emailed you a code");
    change(byLabel<HTMLInputElement>(ctx.view, "Code from your email"), "1234 5678");
    fill(ctx.view, "482913", "482913", "correct horse");
    await settle();
    expect(ctx.setPin).toHaveBeenCalledWith("482913", "correct horse", "12345678");
  });
});

describe("rate schedule API client", () => {
  it("uses company-scoped URLs and the existing request shapes", async () => {
    const ok = (body: unknown, status = 200) => new Response(body === null ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(ok([]))
      .mockResolvedValueOnce(ok(v2draft, 201))
      .mockResolvedValueOnce(ok(v1))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    await api.rateSchedules("co-1");
    await api.reviseSchedule("co-1", "csrf-1", { schedule_key: "k", rule_id: "r", effective_from: "2026-12-01T05:00:00.000Z", reason: "why", rate: "4.75" });
    await api.publishSchedule("co-1", "csrf-1", "v2", { approver_user_id: "user-1", pin: "482913" });
    await api.setApprovalPin("co-1", "csrf-1", "482913", "pw");
    const calls = fetchMock.mock.calls.map(([url, init]) => [url, init.method, init.body ?? null]);
    expect(calls).toEqual([
      ["/api/v1/companies/co-1/rate-schedules", "GET", null],
      ["/api/v1/companies/co-1/rate-schedules/revisions", "POST", '{"schedule_key":"k","rule_id":"r","effective_from":"2026-12-01T05:00:00.000Z","reason":"why","rate":"4.75"}'],
      ["/api/v1/companies/co-1/rate-schedules/v2/publish", "POST", '{"approval":{"approver_user_id":"user-1","pin":"482913"}}'],
      ["/api/v1/companies/co-1/me/approval-pin", "PUT", '{"pin":"482913","current_password":"pw"}']
    ]);
    for (const [, init] of fetchMock.mock.calls.slice(1)) expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("csrf-1");
  });
});

describe("first schedule from a sample sheet", () => {
  const sheet = { name: "sample_starter", title: "Sample starter rate sheet", schedule_key: "sample-starter", service_types: ["tow", "jump_start"], notes: "Example prices." };

  it("offers public sheets when the company has no schedule, then shows the new draft", async () => {
    let rows: RateSchedule[] = [];
    const list = vi.fn(async () => rows);
    const sheets = vi.fn(async () => [sheet]);
    const draftFromSheet = vi.fn(async (name: string, _effectiveFrom: string) => {
      const draft = schedule("s1", 1, "draft", rules, "sample-starter");
      rows = [draft];
      expect(name).toBe("sample_starter");
      return draft;
    });
    const view = render(<RateSchedules list={list} revise={vi.fn()} publish={vi.fn()} setPin={vi.fn()} approverLabel="o" sheets={sheets} draftFromSheet={draftFromSheet} />);
    await settle(); await settle();
    expect(view.textContent).toContain("Sample starter rate sheet");
    expect(view.textContent).toContain("jump start");
    click(button(view, "Create a draft from this sample")!);
    await settle(); await settle();
    expect(draftFromSheet).toHaveBeenCalledTimes(1);
    expect(draftFromSheet.mock.calls[0][1]).toMatch(/^\d{4}-\d{2}-\d{2}T/);
    expect(view.textContent).toContain("sample-starter");
    expect(view.querySelector("[role=status]")?.textContent).toContain("Draft created");
  });

  it("falls back to the administrator note without sheets", async () => {
    const view = render(<RateSchedules list={vi.fn(async () => [])} revise={vi.fn()} publish={vi.fn()} setPin={vi.fn()} approverLabel="o" />);
    await settle();
    expect(view.textContent).toContain("Ask the platform administrator");
    expect(button(view, "Create a draft from this sample")).toBeUndefined();
  });
});
