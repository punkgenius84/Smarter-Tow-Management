import { describe, expect, it, vi } from "vitest";
import { ApiError, type Contact, type Customer, type CustomerHistory } from "./api";
import { CustomerDirectory } from "./CustomerDirectory";
import { byLabel, change, click, render, settle } from "./testDom";

const customer = (id: string, display_name: string, customer_type = "individual"): Customer => ({
  id, customer_type, display_name, created_at: "2026-11-30T00:00:00Z"
});
const phone = (customer_id: string, value: string, sms_consent = false): Contact => ({
  id: `${customer_id}-p`, customer_id, kind: "phone", value, label: "Primary", sms_consent, created_at: "2026-11-30T00:00:00Z"
});

function deferred<T>() {
  let resolve!: (value: T) => void; let reject!: (err: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe("CustomerDirectory", () => {
  it("shows loading, then the company's customers", async () => {
    const pending = deferred<Customer[]>();
    const search = vi.fn(() => pending.promise);
    const view = render(<CustomerDirectory search={search} contacts={vi.fn()} />);
    expect(view.querySelector("[role=status]")?.textContent).toBe("Loading customers…");
    expect(search).toHaveBeenCalledWith("");
    pending.resolve([customer("a", "Jane Doe"), customer("b", "Acme Fleet", "commercial")]);
    await settle();
    const rows = [...view.querySelectorAll(".customer-row")].map(item => item.textContent);
    expect(rows).toEqual(["Jane Doeindividual", "Acme Fleetcommercial"]);
    expect(view.querySelector(".count-pill")?.textContent).toBe("2 shown");
  });

  it("shows an empty state for a new company and for a search with no match", async () => {
    const search = vi.fn(async () => [] as Customer[]);
    const view = render(<CustomerDirectory search={search} contacts={vi.fn()} />);
    await settle();
    expect(view.textContent).toContain("No customers yet.");
    change(byLabel<HTMLInputElement>(view, "Search by name"), "  Zed  ");
    click(view.querySelector("button.secondary")!);
    await settle();
    expect(search).toHaveBeenLastCalledWith("Zed");
    expect(view.textContent).toContain('No customers match "Zed".');
  });

  it("explains a permission error instead of showing an empty list", async () => {
    const search = vi.fn(async () => { throw new ApiError("Forbidden", 403); });
    const view = render(<CustomerDirectory search={search} contacts={vi.fn()} />);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Your role can't view customers in this company.");
    expect(view.textContent).not.toContain("No customers");
  });

  it("shows a retryable error for other failures, and search retries", async () => {
    const search = vi.fn()
      .mockRejectedValueOnce(new Error("network down"))
      .mockResolvedValueOnce([customer("a", "Jane Doe")]);
    const view = render(<CustomerDirectory search={search} contacts={vi.fn()} />);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toBe("Customers could not be loaded. Try again.");
    click(view.querySelector("button.secondary")!);
    await settle();
    expect(search).toHaveBeenCalledTimes(2);
    expect(view.querySelector("[role=alert]")).toBeNull();
    expect(view.textContent).toContain("Jane Doe");
  });

  it("opens a customer's contacts and closes them again", async () => {
    const contacts = vi.fn(async () => [phone("a", "+13525550100", true)]);
    const view = render(<CustomerDirectory search={async () => [customer("a", "Jane Doe")]} contacts={contacts} />);
    await settle();
    click(view.querySelector(".customer-row")!);
    await settle();
    expect(contacts).toHaveBeenCalledWith("a");
    expect(view.querySelector(".customer-detail")?.textContent).toContain("Phone: +13525550100 (Primary) · texts OK");
    click(view.querySelector(".customer-row")!);
    expect(view.querySelector(".customer-detail")).toBeNull();
  });

  it("reports a contact load failure inside the detail panel", async () => {
    const view = render(<CustomerDirectory search={async () => [customer("a", "Jane Doe")]} contacts={async () => { throw new ApiError("Forbidden", 403); }} />);
    await settle();
    click(view.querySelector(".customer-row")!);
    await settle();
    expect(view.querySelector(".customer-detail [role=alert]")?.textContent).toBe("Your role can't view contacts in this company.");
  });

  it("lists a customer's calls and invoices and opens a call", async () => {
    const calls: CustomerHistory = {
      customer_id: "a", display_name: "Jane Doe", shows_money: true, owed_minor: 4110,
      jobs: [
        { job_id: "j2", job_number: 42, received_at: "2026-12-14T15:00:00Z", service_type: "lockout", status: "new", tow_authority: null, pickup_address: "1 Main St", roles: ["customer"], invoiced_on: null, total_minor: null, paid_minor: null, balance_minor: null, payment_status: "not_invoiced" },
        { job_id: "j1", job_number: 40, received_at: "2026-12-01T15:00:00Z", service_type: "tow", status: "completed", tow_authority: "law_enforcement", pickup_address: "I-75", roles: ["billing"], invoiced_on: "2026-12-01", total_minor: 14110, paid_minor: 10000, balance_minor: 4110, payment_status: "partial" }
      ]
    };
    const history = vi.fn().mockResolvedValue(calls);
    const openJob = vi.fn();
    const view = render(<CustomerDirectory search={vi.fn().mockResolvedValue([customer("a", "Jane Doe")])} contacts={vi.fn().mockResolvedValue([])} history={history} openJob={openJob} />);
    await settle();
    click(view.querySelector(".customer-row")!);
    await settle();
    expect(history).toHaveBeenCalledWith("a");
    const text = view.querySelector(".customer-history")!.textContent!;
    expect(text).toContain("Owes $41.10 in total.");
    expect(text).toContain("Law enforcement");
    expect(text).toContain("(billed)");
    expect(text).toContain("$141.10");
    expect(text).toContain("Not invoiced");
    const rows = [...view.querySelectorAll(".customer-history tbody tr")].map(row => row.querySelector("button")!.textContent);
    expect(rows).toEqual(["#42", "#40"]);
    click(view.querySelectorAll(".customer-history tbody button")[1]);
    expect(openJob).toHaveBeenCalledWith("j1");
  });

  it("offers the printable statement only to roles that can see accounts", async () => {
    const calls: CustomerHistory = { customer_id: "a", display_name: "Jane Doe", shows_money: true, owed_minor: 4110, jobs: [
      { job_id: "j1", job_number: 40, received_at: "2026-12-01T15:00:00Z", service_type: "tow", status: "completed", tow_authority: null, pickup_address: "I-75", roles: ["billing"], invoiced_on: "2026-12-01", total_minor: 14110, paid_minor: 10000, balance_minor: 4110, payment_status: "partial" }
    ] };
    const statements = { branding: { company_id: "c1", name: "Demo", phone: null, email: null, address: null, website: null, logo_sha256: null }, load: vi.fn() };
    for (const [allowed, shown] of [[false, false], [true, true]] as const) {
      const view = render(<CustomerDirectory search={vi.fn().mockResolvedValue([customer("a", "Jane Doe")])} contacts={vi.fn().mockResolvedValue([])}
        history={vi.fn().mockResolvedValue({ ...calls, can_print_statement: allowed })} statements={statements} />);
      await settle();
      click(view.querySelector(".customer-row")!);
      await settle();
      expect([...view.querySelectorAll("button")].some(b => b.textContent === "Print statement")).toBe(shown);
    }
  });

  it("hides money columns when the role can't see payments", async () => {
    const history = vi.fn().mockResolvedValue({ customer_id: "a", display_name: "Jane Doe", shows_money: false, owed_minor: null, jobs: [
      { job_id: "j1", job_number: 40, received_at: "2026-12-01T15:00:00Z", service_type: "tow", status: "completed", tow_authority: "consent", pickup_address: "I-75", roles: ["customer"], invoiced_on: null, total_minor: null, paid_minor: null, balance_minor: null, payment_status: null }
    ] });
    const view = render(<CustomerDirectory search={vi.fn().mockResolvedValue([customer("a", "Jane Doe")])} contacts={vi.fn().mockResolvedValue([])} history={history} />);
    await settle();
    click(view.querySelector(".customer-row")!);
    await settle();
    const headers = [...view.querySelectorAll(".customer-history th")].map(item => item.textContent);
    expect(headers).toEqual(["Date", "Call", "Service", "Status", "Authorized by"]);
    expect(view.querySelector(".customer-history")!.textContent).not.toContain("Owes");
  });

  it("shows calls imported from the old system apart from this company's calls", async () => {
    const history = vi.fn().mockResolvedValue({ customer_id: "a", display_name: "Jane Doe", shows_money: true, owed_minor: 0, jobs: [], imported_calls: [
      { id: "i1", source_system: "TowBook", call_ref: "1001", call_date: "2026-11-02", service: "Accident", pickup: "1 Main St", destination: null, vehicle: "2014 Mazda 6", plate: "ABC123", truck: "T1", driver: "Dee", reason: null, status: "Completed", total_minor: 18500, paid_minor: 18500 }
    ] });
    const view = render(<CustomerDirectory search={vi.fn().mockResolvedValue([customer("a", "Jane Doe")])} contacts={vi.fn().mockResolvedValue([])} history={history} />);
    await settle();
    click(view.querySelector(".customer-row")!);
    await settle();
    const text = view.querySelector(".imported-calls")!.textContent!;
    expect(text).toContain("From your old system");
    expect(text).toContain("TowBook 1001");
    expect(text).toContain("2014 Mazda 6 · ABC123");
    expect(text).toContain("$185.00");
    expect(view.querySelector(".customer-history")!.textContent).not.toContain("No calls for this customer yet");
  });
});
