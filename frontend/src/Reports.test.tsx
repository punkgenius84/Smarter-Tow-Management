import { describe, expect, it, vi } from "vitest";
import { ApiError, type CompanyReport } from "./api";
import { presetRange, ReportsPage } from "./Reports";
import { byLabel, change, click, render, settle } from "./testDom";

const report = (over: Partial<CompanyReport> = {}): CompanyReport => ({
  start: "2026-12-16", end: "2026-12-16",
  calls: { total: 3, completed: 2, cancelled: 1, unable_to_service: 0, open: 0, by_service: { tow: 2, jump_start: 1 } },
  money: { invoiced_minor: 28220, invoice_count: 2, paid_minor: 10000, refunded_minor: 1000, collected_minor: 9000, outstanding_now_minor: 19220 },
  drivers: [{ driver_id: "d1", name: "Dee Driver", completed_calls: 2, invoiced_minor: 28220, uninvoiced_calls: 0 }],
  days: [{ date: "2026-12-16", calls: 3, invoiced_minor: 28220, collected_minor: 9000 }],
  ...over
});
const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

describe("presetRange", () => {
  const wed = new Date(2026, 11, 16, 15, 30); // Wednesday, Dec 16 2026
  it("covers today, this week from Monday, this month and last month", () => {
    expect(presetRange("today", wed)).toEqual({ start: "2026-12-16", end: "2026-12-16" });
    expect(presetRange("week", wed)).toEqual({ start: "2026-12-14", end: "2026-12-16" });
    expect(presetRange("month", wed)).toEqual({ start: "2026-12-01", end: "2026-12-16" });
    expect(presetRange("last_month", wed)).toEqual({ start: "2026-11-01", end: "2026-11-30" });
  });
  it("handles a Sunday and January", () => {
    expect(presetRange("week", new Date(2026, 11, 20))).toEqual({ start: "2026-12-14", end: "2026-12-20" });
    expect(presetRange("last_month", new Date(2027, 0, 5))).toEqual({ start: "2026-12-01", end: "2026-12-31" });
  });
});

describe("ReportsPage", () => {
  const today = new Date(2026, 11, 16, 9, 0);

  it("loads today's report and shows the totals, services and drivers", async () => {
    const summary = vi.fn(async () => report());
    const root = render(<ReportsPage api={{ summary }} today={today} />);
    await settle();
    expect(summary).toHaveBeenCalledWith("2026-12-16", "2026-12-16");
    const totals = root.querySelector(".report-totals")?.textContent ?? "";
    expect(totals).toContain("Calls received3");
    expect(totals).toContain("$282.20");
    expect(totals).toContain("$90.00");
    expect(totals).toContain("$192.20");
    expect(root.textContent).toContain("1 cancelled");
    expect(root.textContent).toContain("less $10.00 in refunds");
    expect(root.textContent).toContain("Jump start");
    expect(root.textContent).toContain("Dee Driver");
  });

  it("switches ranges with the buttons and the date fields", async () => {
    const summary = vi.fn(async () => report());
    const root = render(<ReportsPage api={{ summary }} today={today} />);
    await settle();
    click(button(root, "This month"));
    await settle();
    expect(summary).toHaveBeenLastCalledWith("2026-12-01", "2026-12-16");
    expect(button(root, "This month").getAttribute("aria-pressed")).toBe("true");
    change(byLabel<HTMLInputElement>(root, "From"), "2026-12-10");
    await settle();
    expect(summary).toHaveBeenLastCalledWith("2026-12-10", "2026-12-16");
    expect(button(root, "This month").getAttribute("aria-pressed")).toBe("false");
  });

  it("says so when nothing happened, and explains a refusal", async () => {
    const empty = report({
      calls: { total: 0, completed: 0, cancelled: 0, unable_to_service: 0, open: 0, by_service: {} },
      drivers: [], days: [{ date: "2026-12-16", calls: 0, invoiced_minor: 0, collected_minor: 0 }]
    });
    const root = render(<ReportsPage api={{ summary: vi.fn(async () => empty) }} today={today} />);
    await settle();
    expect(root.textContent).toContain("No calls in these dates.");
    expect(root.textContent).toContain("No driver completed a call");
    expect(root.textContent).toContain("Nothing happened in these dates.");

    const denied = render(<ReportsPage api={{ summary: vi.fn(async () => { throw new ApiError("Missing permission receivables.view.", 403); }) }} today={today} />);
    await settle();
    expect(denied.querySelector("[role=alert]")?.textContent).toBe("Reports show money, so they're for the owner and billing roles.");
  });
});
