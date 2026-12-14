import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError, type InvoiceRequest, type Job, type PricingDocument } from "./api";
import { InvoicePanel, percentProblem } from "./InvoicePanel";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => vi.unstubAllGlobals());

const job = (overrides: Partial<Job> = {}): Job => ({
  id: "job-1", number: 7, version: 4, source: "phone", service_type: "tow", status: "completed",
  urgency: null, pickup_address: "1 Main St", pickup_notes: null, destination_address: "2 Main St",
  destination_notes: null, created_at: "2026-11-30T12:00:00Z", ...overrides
});
const doc = (id: string, document_type: string, total_minor: number, extra: Partial<PricingDocument> = {}): PricingDocument => ({
  id, job_id: "job-1", document_type, total_minor, currency: "USD", source_snapshot_id: null,
  created_at: "2026-11-30T12:00:00Z", payload: { lines: [{ code: "hook_fee", amount_minor: 9500 }, { code: "loaded_miles", amount_minor: total_minor - 9500 }] },
  ...extra
});
const quoted = [doc("e1", "estimate_sent", 18750), doc("q1", "quote_accepted", 18750)];
const issueButton = (view: HTMLElement) => [...view.querySelectorAll("button")].find(item => /Issue|Issuing/.test(item.textContent ?? "")) as HTMLButtonElement | undefined;

describe("InvoicePanel history", () => {
  it("shows loading, then each document by its type with exact totals", async () => {
    let resolve!: (rows: PricingDocument[]) => void;
    const view = render(<InvoicePanel job={job({ status: "quoted" })} load={() => new Promise(res => { resolve = res; })} issue={vi.fn()} onJobStale={vi.fn()} />);
    expect(view.querySelector("[role=status]")?.textContent).toBe("Loading pricing history…");
    resolve([...quoted, doc("i1", "invoice_issued", 20105)]);
    await settle();
    const rows = [...view.querySelectorAll(".pricing-doc-row")].map(row => [row.querySelector(".doc-type")?.textContent, row.querySelector("strong")?.textContent]);
    expect(rows).toEqual([["Estimate", "$187.50"], ["Accepted quote", "$187.50"], ["Invoice", "$201.05"]]);
  });

  it("expands a document to show its lines", async () => {
    const view = render(<InvoicePanel job={job()} load={async () => quoted} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    click(view.querySelectorAll(".pricing-doc-row")[1]);
    const lines = [...view.querySelectorAll(".pricing-lines li")].map(item => item.textContent);
    expect(lines).toEqual(["hook fee$95.00", "loaded miles$92.50"]);
  });

  it("shows an empty state", async () => {
    const view = render(<InvoicePanel job={job({ status: "new" })} load={async () => []} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(view.textContent).toContain("No estimates, quotes or invoices for this job yet.");
    expect(issueButton(view)).toBeUndefined();
  });

  it("shows permission-denied and lets a general failure be retried", async () => {
    const denied = render(<InvoicePanel job={job()} load={async () => { throw new ApiError("Forbidden", 403); }} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(denied.querySelector("[role=alert]")?.textContent).toBe("Your role can't view pricing for this job.");
    expect(issueButton(denied)).toBeUndefined();

    const load = vi.fn().mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(quoted);
    const view = render(<InvoicePanel job={job()} load={load} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Pricing history could not be loaded. Try again.");
    click([...view.querySelectorAll("button")].find(item => item.textContent === "Try again")!);
    await settle();
    expect(load).toHaveBeenCalledTimes(2);
    expect(view.querySelectorAll(".pricing-doc-row")).toHaveLength(2);
  });
});

describe("InvoicePanel issuing", () => {
  it("only offers issuing for a completed job without an invoice", async () => {
    const notDone = render(<InvoicePanel job={job({ status: "at_dest" })} load={async () => quoted} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(issueButton(notDone)).toBeUndefined();
    expect(notDone.textContent).toContain("once the job is completed (it is at dest)");

    const done = render(<InvoicePanel job={job()} load={async () => [...quoted, doc("i1", "invoice_issued", 18750)]} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(issueButton(done)).toBeUndefined();
    expect(done.textContent).toContain("This job is invoiced.");
  });

  it("requires a miles source for a tow and offers no discount without an approver list", async () => {
    const view = render(<InvoicePanel job={job()} load={async () => quoted} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    expect(issueButton(view)?.disabled).toBe(true);
    change(byLabel<HTMLSelectElement>(view, "Bill loaded miles from"), "odometer");
    expect(issueButton(view)?.disabled).toBe(false);
    expect(view.querySelector("input")).toBeNull();
    expect(view.textContent?.toLowerCase()).not.toMatch(/discount (%|percent)|apply discount/);
  });

  it("issues with the job version and refreshes history", async () => {
    const load = vi.fn().mockResolvedValueOnce(quoted).mockResolvedValueOnce([...quoted, doc("i1", "invoice_issued", 20105)]);
    const issue = vi.fn(async (_: InvoiceRequest) => doc("i1", "invoice_issued", 20105));
    const view = render(<InvoicePanel job={job()} load={load} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    change(byLabel<HTMLSelectElement>(view, "Bill loaded miles from"), "routing_estimate");
    click(issueButton(view)!);
    await settle();
    expect(issue).toHaveBeenCalledTimes(1);
    const body = issue.mock.calls[0][0];
    expect(body).toMatchObject({ expected_version: 4, miles_source: "routing_estimate" });
    expect(body.idempotency_key).toMatch(/^[A-Za-z0-9._:-]{8,80}$/);
    expect(Object.keys(body)).not.toContain("discount");
    expect(load).toHaveBeenCalledTimes(2);
    expect(view.querySelector(".success-note")?.textContent).toBe("Invoice issued: $201.05.");
    expect(issueButton(view)).toBeUndefined();
  });

  it.each(["tow", "transport", "accident_recovery"])("requires and sends a miles source for %s (backend TOWING_SERVICES)", async service_type => {
    const issue = vi.fn(async (_: InvoiceRequest) => doc("i1", "invoice_issued", 20105));
    const view = render(<InvoicePanel job={job({ service_type })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    expect(issueButton(view)?.disabled).toBe(true);
    change(byLabel<HTMLSelectElement>(view, "Bill loaded miles from"), "odometer");
    click(issueButton(view)!);
    await settle();
    expect(issue.mock.calls[0][0]).toMatchObject({ miles_source: "odometer" });
  });

  it.each(["jump_start", "lockout", "tire_change", "fuel_delivery", "winch_out"])("sends no miles source for roadside %s", async service_type => {
    const issue = vi.fn(async (_: InvoiceRequest) => doc("i1", "invoice_issued", 7500));
    const view = render(<InvoicePanel job={job({ service_type })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    expect(view.querySelector("select")).toBeNull();
    click(issueButton(view)!);
    await settle();
    expect(Object.keys(issue.mock.calls[0][0])).toEqual(["expected_version", "idempotency_key"]);
  });

  it("sends no miles source for roadside work", async () => {
    const issue = vi.fn(async (_: InvoiceRequest) => doc("i1", "invoice_issued", 7500));
    const view = render(<InvoicePanel job={job({ service_type: "jump_start" })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    expect(view.querySelector("select")).toBeNull();
    click(issueButton(view)!);
    await settle();
    expect(Object.keys(issue.mock.calls[0][0])).toEqual(["expected_version", "idempotency_key"]);
  });

  it("ignores a double click while a request is in flight", async () => {
    let finish!: (value: PricingDocument) => void;
    const issue = vi.fn(() => new Promise<PricingDocument>(res => { finish = res; }));
    const view = render(<InvoicePanel job={job({ service_type: "lockout" })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    const button = issueButton(view)!;
    click(button); click(button);
    expect(issue).toHaveBeenCalledTimes(1);
    expect(issueButton(view)?.textContent).toBe("Issuing…");
    finish(doc("i1", "invoice_issued", 7500));
    await settle();
  });

  it("reuses the idempotency key when retrying after a failure", async () => {
    const issue = vi.fn()
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(doc("i1", "invoice_issued", 7500));
    const view = render(<InvoicePanel job={job({ service_type: "lockout" })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    click(issueButton(view)!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Retrying is safe");
    click(issueButton(view)!);
    await settle();
    expect(issue).toHaveBeenCalledTimes(2);
    expect(issue.mock.calls[1][0].idempotency_key).toBe(issue.mock.calls[0][0].idempotency_key);
  });

  it("uses a new key when the request itself changes", async () => {
    const issue = vi.fn().mockRejectedValue(new ApiError("No odometer readings.", 422));
    const view = render(<InvoicePanel job={job()} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    change(byLabel<HTMLSelectElement>(view, "Bill loaded miles from"), "odometer");
    click(issueButton(view)!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("No odometer readings.");
    change(byLabel<HTMLSelectElement>(view, "Bill loaded miles from"), "routing_estimate");
    click(issueButton(view)!);
    await settle();
    expect(issue.mock.calls[1][0].idempotency_key).not.toBe(issue.mock.calls[0][0].idempotency_key);
  });

  it("explains a stale version and reloads the job and history", async () => {
    const load = vi.fn(async () => quoted);
    const onJobStale = vi.fn(async () => {});
    const issue = vi.fn().mockRejectedValue(new ApiError("The job changed since you loaded it (version 5, you had 4).", 409));
    const view = render(<InvoicePanel job={job({ service_type: "lockout" })} load={load} issue={issue} onJobStale={onJobStale} />);
    await settle();
    click(issueButton(view)!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Reload the job, review it, then issue again.");
    click([...view.querySelectorAll("button")].find(item => item.textContent === "Reload job")!);
    await settle();
    expect(onJobStale).toHaveBeenCalledTimes(1);
    expect(load).toHaveBeenCalledTimes(2);
    expect(view.querySelector("[role=alert]")).toBeNull();
  });

  it("shows permission-denied from the server even though the button rendered", async () => {
    const issue = vi.fn().mockRejectedValue(new ApiError("Forbidden", 403));
    const view = render(<InvoicePanel job={job({ service_type: "lockout" })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} />);
    await settle();
    click(issueButton(view)!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Your role can't issue invoices. Ask a manager or billing user.");
  });
});

const APPROVERS = [
  { user_id: "u-owner", display_name: "Olivia Owner", has_pin: true },
  { user_id: "u-mgr", display_name: "Manny Manager", has_pin: false }
];
const discountBox = (view: HTMLElement) => byLabel<HTMLInputElement>(view, "Give a discount");

async function openDiscount(issue = vi.fn(async (_: InvoiceRequest) => doc("i1", "invoice_issued", 16875)), loadApprovers = vi.fn(async () => APPROVERS)) {
  const view = render(<InvoicePanel job={job({ service_type: "lockout" })} load={async () => quoted} issue={issue} onJobStale={vi.fn()} loadApprovers={loadApprovers} />);
  await settle();
  expect(loadApprovers).not.toHaveBeenCalled();
  click(discountBox(view));
  await settle();
  return { view, issue, loadApprovers };
}

function fillDiscount(view: HTMLElement, values: { percent?: string; reason?: string; approver?: string; pin?: string } = {}) {
  change(byLabel<HTMLInputElement>(view, "Discount percent"), values.percent ?? "10");
  change(byLabel<HTMLInputElement>(view, "Reason for the discount"), values.reason ?? "Repeat customer");
  change(byLabel<HTMLSelectElement>(view, "Approved by"), values.approver ?? "u-owner");
  change(byLabel<HTMLInputElement>(view, "Approver's PIN"), values.pin ?? "4821");
}

describe("InvoicePanel discount", () => {
  it("checks the percent the way the server does", () => {
    expect(percentProblem("10")).toBe("");
    expect(percentProblem("12.5")).toBe("");
    expect(percentProblem("99.99")).toBe("");
    expect(percentProblem("")).toMatch(/Enter/);
    expect(percentProblem("0")).toMatch(/more than 0/);
    expect(percentProblem("100")).toMatch(/at most two decimals|more than 0/);
    expect(percentProblem("10.555")).toMatch(/two decimals/);
    expect(percentProblem("-5")).toMatch(/two decimals/);
    expect(percentProblem("1e1")).toMatch(/two decimals/);
  });

  it("loads approvers only when a discount is opened and marks who has no PIN", async () => {
    const { view, loadApprovers } = await openDiscount();
    expect(loadApprovers).toHaveBeenCalledTimes(1);
    const options = [...byLabel<HTMLSelectElement>(view, "Approved by").options].map(option => [option.textContent, option.disabled]);
    expect(options).toEqual([["Choose an approver", false], ["Olivia Owner", false], ["Manny Manager (no PIN set)", true]]);
    expect(byLabel<HTMLInputElement>(view, "Approver's PIN").type).toBe("password");
  });

  it("blocks issuing until every discount field is filled", async () => {
    const { view, issue } = await openDiscount();
    expect(issueButton(view)?.textContent).toBe("Issue invoice with discount");
    expect(issueButton(view)?.disabled).toBe(true);
    fillDiscount(view, { pin: "" });
    expect(issueButton(view)?.disabled).toBe(true);
    expect(view.textContent).toContain("The approver enters their PIN.");
    change(byLabel<HTMLInputElement>(view, "Approver's PIN"), "4821");
    change(byLabel<HTMLInputElement>(view, "Discount percent"), "100");
    expect(issueButton(view)?.disabled).toBe(true);
    change(byLabel<HTMLInputElement>(view, "Discount percent"), "12.5");
    expect(issueButton(view)?.disabled).toBe(false);
    click(issueButton(view)!);
    await settle();
    expect(issue).toHaveBeenCalledTimes(1);
  });

  it("sends the discount with the approval and clears the PIN after", async () => {
    const { view, issue } = await openDiscount();
    fillDiscount(view, { percent: " 15 ", reason: "  Repeat customer " });
    click(issueButton(view)!);
    await settle();
    expect(issue.mock.calls[0][0]).toMatchObject({
      expected_version: 4,
      discount: { percent: "15", reason: "Repeat customer", approval: { approver_user_id: "u-owner", pin: "4821" } }
    });
    expect(issue.mock.calls[0][0].idempotency_key).not.toContain("4821");
    expect(view.querySelector(".success-note")?.textContent).toBe("Invoice issued: $168.75.");
  });

  it("explains a rejected PIN, clears it and keeps the same key for a corrected retry", async () => {
    const issue = vi.fn()
      .mockRejectedValueOnce(new ApiError("Price approval failed. Check the approver and PIN, or try later.", 403))
      .mockResolvedValueOnce(doc("i1", "invoice_issued", 16875));
    const { view } = await openDiscount(issue);
    fillDiscount(view, { pin: "0000" });
    click(issueButton(view)!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("The approver or PIN wasn't accepted.");
    expect(byLabel<HTMLInputElement>(view, "Approver's PIN").value).toBe("");
    expect(issueButton(view)?.disabled).toBe(true);
    change(byLabel<HTMLInputElement>(view, "Approver's PIN"), "4821");
    click(issueButton(view)!);
    await settle();
    expect(issue.mock.calls[1][0].discount.approval.pin).toBe("4821");
    expect(issue.mock.calls[1][0].idempotency_key).toBe(issue.mock.calls[0][0].idempotency_key);
  });

  it("uses a new key when the discount terms change", async () => {
    const issue = vi.fn().mockRejectedValue(new TypeError("Failed to fetch"));
    const { view } = await openDiscount(issue);
    fillDiscount(view);
    click(issueButton(view)!);
    await settle();
    fillDiscount(view, { percent: "20" });
    click(issueButton(view)!);
    await settle();
    expect(issue.mock.calls[1][0].idempotency_key).not.toBe(issue.mock.calls[0][0].idempotency_key);
  });

  it("closing the discount clears it and sends none", async () => {
    const { view, issue } = await openDiscount();
    fillDiscount(view);
    click(discountBox(view));
    await settle();
    expect(view.querySelector(".discount-fields")).toBeNull();
    click(issueButton(view)!);
    await settle();
    expect(Object.keys(issue.mock.calls[0][0])).toEqual(["expected_version", "idempotency_key"]);
  });

  it("says when no one can approve, or the list can't be read", async () => {
    const { view } = await openDiscount(undefined, vi.fn(async () => []));
    expect(view.textContent).toContain("No one in this company can approve discounts yet.");
    expect(issueButton(view)?.disabled).toBe(true);

    const denied = await openDiscount(undefined, vi.fn(async () => { throw new ApiError("Forbidden", 403); }));
    expect(denied.view.querySelector("[role=alert]")?.textContent).toBe("Your role can't see who approves discounts.");
  });
});

describe("invoice API client", () => {
  it("reads pricing history and issues invoices under the company and job", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } }))
      .mockResolvedValueOnce(new Response(JSON.stringify(doc("i1", "invoice_issued", 100)), { status: 201, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api.pricingHistory("co-1", "job-1");
    await api.issueInvoice("co-1", "csrf-1", "job-1", { expected_version: 4, idempotency_key: "invoice-abc123", miles_source: "odometer" });
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/companies/co-1/jobs/job-1/pricing");
    const [url, init] = fetchMock.mock.calls[1];
    expect(url).toBe("/api/v1/companies/co-1/jobs/job-1/invoice");
    expect(init.method).toBe("POST");
    expect(new Headers(init.headers).get("X-CSRF-Token")).toBe("csrf-1");
    expect(JSON.parse(init.body)).toEqual({ expected_version: 4, idempotency_key: "invoice-abc123", miles_source: "odometer" });
  });
});
