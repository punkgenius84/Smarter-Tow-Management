import { describe, expect, it, vi } from "vitest";
import { ApiError, type Job, type JobPayments, type PaymentEntry } from "./api";
import { JobPaymentsPanel, newKey, ReceivablesPage, validAmount, type PaymentsApi } from "./Payments";
import { byLabel, change, click, render, settle } from "./testDom";

const job: Job = {
  id: "j1", number: 42, version: 3, source: "phone", service_type: "tow", status: "completed", urgency: "standard",
  pickup_address: "1 Main St", pickup_notes: null, destination_address: "Shop", destination_notes: null, created_at: "2026-12-14T14:00:00Z"
};

const PAYMENT: PaymentEntry = {
  id: "e1", kind: "payment", amount_minor: 5000, method: "check", reference: "Check 1042", payer_name: "Pat Rivera",
  received_on: "2026-12-14", note: null, voids_id: null, voided: false, voided_reason: null, recorded_by: "Dana", recorded_at: "2026-12-14T16:00:00Z"
};

function payments(over: Partial<JobPayments> = {}): JobPayments {
  return {
    job_id: "j1", invoice_id: "inv1", total_minor: 14110, paid_minor: 0, refunded_minor: 0, balance_minor: 14110,
    status: "unpaid", entries: [], can_record: true, can_adjust: false, ...over
  };
}

function paymentsApi(over: Partial<PaymentsApi> = {}): PaymentsApi {
  return {
    load: vi.fn(async () => payments()),
    pay: vi.fn(async () => payments({ paid_minor: 5000, balance_minor: 9110, status: "partial", entries: [PAYMENT] })),
    refund: vi.fn(async () => payments()),
    voidEntry: vi.fn(async () => payments()),
    receivables: vi.fn(async () => ({ as_of: "2026-12-14", rows: [], bucket_totals_minor: { "0_30": 0, "31_60": 0, "61_90": 0, over_90: 0 }, total_outstanding_minor: 0 })),
    ...over
  };
}

const button = (view: HTMLElement, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

describe("validAmount", () => {
  it("takes plain dollar amounts only", () => {
    expect(validAmount("50")).toBe(true);
    expect(validAmount("50.25")).toBe(true);
    for (const bad of ["", "0", "0.00", "-5", "5.123", "1e3", "$5", "abc"]) expect(validAmount(bad)).toBe(false);
  });
});

describe("newKey", () => {
  it("never contains digits, so it can't look like a card number", () => {
    for (let i = 0; i < 200; i++) expect(newKey("payment")).toMatch(/^payment-[a-z]{24}$/);
  });
});

describe("JobPaymentsPanel", () => {
  it("records a payment against the balance and shows the new balance", async () => {
    const api = paymentsApi();
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    expect(view.textContent).toContain("$141.10");
    expect(view.textContent).toContain("Unpaid");
    const save = button(view, "Record payment");
    expect(save.disabled).toBe(true);
    change(byLabel(view, "Amount"), "50");
    change(byLabel(view, "Method"), "check");
    change(byLabel(view, "Reference"), "Check 1042");
    click(save);
    await settle();
    expect(api.pay).toHaveBeenCalledWith("j1", expect.objectContaining({ amount: "50", method: "check", reference: "Check 1042", payer_name: null, received_on: null }));
    expect(view.textContent).toContain("Payment of $50.00 recorded. Balance: $91.10.");
    expect(view.textContent).toContain("Partly paid");
  });

  it("reuses the same key when a failed save is retried", async () => {
    const pay = vi.fn()
      .mockRejectedValueOnce(new TypeError("network"))
      .mockResolvedValueOnce(payments({ paid_minor: 5000, balance_minor: 9110, status: "partial", entries: [PAYMENT] }));
    const api = paymentsApi({ pay });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    change(byLabel(view, "Amount"), "50");
    click(button(view, "Record payment"));
    await settle();
    expect(view.textContent).toContain("it won't be recorded twice");
    click(button(view, "Record payment"));
    await settle();
    expect(pay).toHaveBeenCalledTimes(2);
    expect(pay.mock.calls[0][1].idempotency_key).toBe(pay.mock.calls[1][1].idempotency_key);
  });

  it("refuses card numbers in free text", async () => {
    const api = paymentsApi();
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    change(byLabel(view, "Amount"), "20");
    change(byLabel(view, "Reference"), "4111 1111 1111 1111");
    expect(view.textContent).toContain("Don't type card numbers");
    expect(button(view, "Record payment").disabled).toBe(true);
  });

  it("asks for the invoice first", async () => {
    const api = paymentsApi({ load: vi.fn(async () => payments({ invoice_id: null, status: "not_invoiced", total_minor: 0, balance_minor: 0 })) });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    expect(view.textContent).toContain("once this job's invoice is issued");
    expect(button(view, "Record payment")).toBeUndefined();
  });

  it("hides itself from roles that can't see payments", async () => {
    const api = paymentsApi({ load: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    expect(view.textContent).toBe("");
  });

  it("lets owners void an entry with a reason and record refunds with a note", async () => {
    const loaded = payments({ paid_minor: 5000, balance_minor: 9110, status: "partial", entries: [PAYMENT], can_adjust: true });
    const api = paymentsApi({ load: vi.fn(async () => loaded) });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    const voidButton = button(view, "Void");
    expect(voidButton.disabled).toBe(true);
    change(view.querySelector("input[placeholder='Reason to void']") as HTMLInputElement, "Check bounced");
    click(voidButton);
    await settle();
    expect(api.voidEntry).toHaveBeenCalledWith("e1", "Check bounced", expect.stringMatching(/^void-/));
    expect(view.textContent).toContain("Entry voided.");
  });

  it("needs a reason for a refund", async () => {
    const loaded = payments({ paid_minor: 5000, balance_minor: 9110, status: "partial", entries: [PAYMENT], can_adjust: true });
    const api = paymentsApi({ load: vi.fn(async () => loaded) });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    change(byLabel(view, "Record"), "refund");
    change(byLabel(view, "Amount"), "10");
    const save = button(view, "Record refund");
    expect(save.disabled).toBe(true);
    change(byLabel(view, "Why it was refunded"), "Customer overpaid");
    expect(save.disabled).toBe(false);
    click(save);
    await settle();
    expect(api.refund).toHaveBeenCalledWith("j1", expect.objectContaining({ amount: "10", note: "Customer overpaid" }));
  });

  it("shows history read-only to roles that can only look", async () => {
    const api = paymentsApi({ load: vi.fn(async () => payments({ entries: [PAYMENT], can_record: false, can_adjust: false })) });
    const view = render(<JobPaymentsPanel job={job} api={api} />);
    await settle();
    expect(view.textContent).toContain("Check 1042");
    expect(view.querySelector("form")).toBeNull();
    expect(button(view, "Void")).toBeUndefined();
  });
});

describe("ReceivablesPage", () => {
  it("lists what is owed with aging totals", async () => {
    const api = paymentsApi({
      receivables: vi.fn(async () => ({
        as_of: "2026-12-14", total_outstanding_minor: 9110, bucket_totals_minor: { "0_30": 0, "31_60": 9110, "61_90": 0, over_90: 0 },
        rows: [{ job_id: "j1", job_number: 42, invoice_id: "inv1", customer: "Pat Rivera", issued_on: "2026-11-01", days_outstanding: 43,
          bucket: "31_60" as const, total_minor: 14110, paid_minor: 5000, balance_minor: 9110, status: "partial" }]
      }))
    });
    const view = render(<ReceivablesPage api={api} />);
    await settle();
    expect(view.textContent).toContain("Total owed$91.10");
    expect(view.textContent).toContain("31–60 days$91.10");
    expect(view.textContent).toContain("Pat Rivera");
    expect(view.textContent).toContain("#42");
  });

  it("opens the job from its number, to record a payment there", async () => {
    const api = paymentsApi({
      receivables: vi.fn(async () => ({
        as_of: "2026-12-14", total_outstanding_minor: 9110, bucket_totals_minor: { "0_30": 9110, "31_60": 0, "61_90": 0, over_90: 0 },
        rows: [{ job_id: "j1", job_number: 42, invoice_id: "inv1", customer: "Pat Rivera", issued_on: "2026-12-10", days_outstanding: 4,
          bucket: "0_30" as const, total_minor: 14110, paid_minor: 5000, balance_minor: 9110, status: "partial" }]
      }))
    });
    const openJob = vi.fn();
    const view = render(<ReceivablesPage api={api} openJob={openJob} />);
    await settle();
    click([...view.querySelectorAll("button")].find(b => b.textContent === "#42")!);
    expect(openJob).toHaveBeenCalledWith("j1");
  });

  it("says when nothing is owed", async () => {
    const view = render(<ReceivablesPage api={paymentsApi()} />);
    await settle();
    expect(view.textContent).toContain("Nothing is owed right now.");
  });
});
