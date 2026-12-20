import { describe, expect, it, vi } from "vitest";
import { ApiError, type Branding, type CustomerStatement, type Receivables } from "./api";
import { ReceivablesPage, type PaymentsApi } from "./Payments";
import { StatementSheet } from "./Statements";
import { click, render, settle } from "./testDom";

const branding: Branding = { company_id: "c1", name: "Big Jay's Towing and Auto", address: "1 Main St\nOcala, FL", phone: "+13525550100", email: null, website: null, logo_sha256: null };
const statement = (over: Partial<CustomerStatement> = {}): CustomerStatement => ({
  customer_id: "cust-1", display_name: "Sunshine Motor Club", customer_type: "motor_club",
  contacts: [{ kind: "email", value: "claims@sunshine.example" }, { kind: "phone", value: "+13525550199" }],
  as_of: "2026-12-22",
  rows: [
    { job_id: "j1", job_number: 101, invoice_id: "i1", issued_on: "2026-10-01", days_outstanding: 82, bucket: "61_90", vehicle: "2014 Mazda 6", total_minor: 14110, paid_minor: 4110, balance_minor: 10000 },
    { job_id: "j2", job_number: 117, invoice_id: "i2", issued_on: "2026-12-20", days_outstanding: 2, bucket: "0_30", vehicle: null, total_minor: 9500, paid_minor: 0, balance_minor: 9500 }
  ],
  bucket_totals_minor: { "0_30": 9500, "31_60": 0, "61_90": 10000, over_90: 0 },
  total_due_minor: 19500,
  ...over
});
const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

describe("StatementSheet", () => {
  it("prints the account, every open invoice, the aging and the total due", async () => {
    const load = vi.fn(async () => statement());
    const root = render(<StatementSheet customerId="cust-1" branding={branding} load={load} onClose={vi.fn()} />);
    await settle();
    expect(load).toHaveBeenCalledWith("cust-1");
    const text = document.body.textContent ?? "";
    expect(text).toContain("Big Jay's Towing and Auto");
    expect(text).toContain("Sunshine Motor Club");
    expect(text).toContain("(352) 555-0199");
    expect(text).toContain("#101");
    expect(text).toContain("2014 Mazda 6");
    expect(text).toContain("$195.00");
    expect(text).toContain("61–90 days");
    expect(root.querySelectorAll("tbody tr")).toHaveLength(2);
    expect(document.body.classList.contains("printing-sheet")).toBe(true);
  });

  it("thanks an account that owes nothing, and explains a refusal", async () => {
    const root = render(<StatementSheet customerId="cust-1" branding={branding} load={vi.fn(async () => statement({ rows: [], total_due_minor: 0 }))} onClose={vi.fn()} />);
    await settle();
    expect(root.textContent).toContain("Nothing is owed on this account.");
    const denied = render(<StatementSheet customerId="cust-1" branding={branding} load={vi.fn(async () => { throw new ApiError("Missing permission receivables.view.", 403); })} onClose={vi.fn()} />);
    await settle();
    expect(denied.querySelector("[role=alert]")?.textContent).toContain("owner and billing roles");
  });
});

describe("ReceivablesPage statements", () => {
  it("opens the billed customer's statement from the aging list", async () => {
    const aging: Receivables = {
      as_of: "2026-12-22", total_outstanding_minor: 9500, bucket_totals_minor: { "0_30": 9500 },
      rows: [{ job_id: "j2", job_number: 117, invoice_id: "i2", customer_id: "cust-1", customer: "Sunshine Motor Club", issued_on: "2026-12-20", days_outstanding: 2, bucket: "0_30", total_minor: 9500, paid_minor: 0, balance_minor: 9500, status: "unpaid" }]
    };
    const api = { receivables: vi.fn(async () => aging) } as unknown as PaymentsApi;
    const load = vi.fn(async () => statement());
    const root = render(<ReceivablesPage api={api} statements={{ branding, load }} />);
    await settle();
    click(button(root, "Statement"));
    await settle();
    expect(load).toHaveBeenCalledWith("cust-1");
    expect(document.body.textContent).toContain("Total due");
  });

  it("offers no statement without the letterhead", async () => {
    const api = { receivables: vi.fn(async () => ({ as_of: "2026-12-22", total_outstanding_minor: 0, bucket_totals_minor: {}, rows: [{ job_id: "j", job_number: 1, invoice_id: "i", customer_id: "c", customer: "X", issued_on: "2026-12-20", days_outstanding: 2, bucket: "0_30", total_minor: 1, paid_minor: 0, balance_minor: 1, status: "unpaid" }] })) } as unknown as PaymentsApi;
    const root = render(<ReceivablesPage api={api} />);
    await settle();
    expect(button(root, "Statement")).toBeUndefined();
  });
});
