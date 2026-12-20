import { describe, expect, it } from "vitest";
import type { Job } from "./api";

// Every API call the test doesn't answer stays pending (that panel just shows its loading
// state). Only what the role check needs is answered.
const answers: Record<string, (...args: unknown[]) => unknown> = {};
import { vi } from "vitest";
vi.mock("./api", async importOriginal => {
  const actual = await importOriginal<typeof import("./api")>();
  const api = new Proxy({}, { get: (_target, name: string) => answers[name] ?? (() => new Promise(() => undefined)) });
  return { ...actual, api };
});

import App from "./App";
import { click, render, settle } from "./testDom";

const job: Job = {
  id: "j1", number: 42, version: 3, source: "phone", service_type: "lockout", status: "quoted", urgency: "standard",
  pickup_address: "1 Main St", pickup_notes: null, destination_address: null, destination_notes: null, created_at: "2026-12-20T14:00:00Z"
};
const BILLING = ["jobs.view", "jobs.view_all", "customers.view", "pricing.schedule.view", "pricing.quote.adjust", "pricing.invoice.issue",
  "pricing.invoice.credit", "audit.view", "impound.view", "payments.view", "payments.record", "receivables.view", "notices.view"];
const DISPATCHER = ["jobs.view", "jobs.view_all", "jobs.create", "jobs.dispatch", "jobs.update_status", "jobs.edit", "customers.view",
  "customers.manage", "fleet.view", "pricing.schedule.view", "pricing.quote.create", "payments.view"];

async function openJobAs(permissions: string[]) {
  Object.assign(answers, {
    me: async () => ({ user_id: "u1", email: "someone@example.com", csrf_token: "csrf" }),
    companies: async () => [{ company_id: "c1", membership_id: "m0", name: "Demo Towing", timezone: "America/New_York" }],
    myPermissions: async () => ({ permissions }),
    jobs: async () => [job],
    drivers: async () => [],
    trucks: async () => []
  });
  const view = render(<App />);
  await settle(); await settle(); await settle();
  click(view.querySelector("button[aria-label='Open call 42']")!);
  await settle();
  return view;
}
const buttons = (view: HTMLElement) => [...view.querySelectorAll("button")].map(b => b.textContent ?? "");
const headings = (view: HTMLElement) => [...view.querySelectorAll("h3")].map(h => h.textContent ?? "");

describe("App: the job panel follows the member's permissions", () => {
  it("is read-only for billing, but keeps the invoice and payment panels", async () => {
    const view = await openJobAs(BILLING);
    expect(buttons(view)).not.toContain("+ New call");
    expect(buttons(view)).not.toContain("Edit call");
    expect(buttons(view)).not.toContain("Add note");
    expect(headings(view).some(h => h.includes("Assign a qualified driver"))).toBe(false);
    expect(view.textContent).not.toContain("Dispatch note");
    expect(headings(view)).toContain("Pricing & invoice");
    expect(headings(view)).toContain("Payments");
  });

  it("offers Re-quote only to someone who can make quotes", async () => {
    const dispatchOnly = await openJobAs(DISPATCHER.filter(p => p !== "pricing.quote.create"));
    expect(headings(dispatchOnly).some(h => h.includes("Assign a qualified driver"))).toBe(true);
    expect(buttons(dispatchOnly)).not.toContain("Re-quote");
  });

  it("still shows dispatch controls to a dispatcher", async () => {
    const view = await openJobAs(DISPATCHER);
    expect(buttons(view)).toContain("+ New call");
    expect(buttons(view)).toContain("Edit call");
    expect(headings(view).some(h => h.includes("Assign a qualified driver"))).toBe(true);
    expect(buttons(view)).toContain("Re-quote");
    expect(view.textContent).toContain("Dispatch note");
  });
});
