import { describe, expect, it, vi } from "vitest";
import { ApiError, type Contact, type Customer } from "./api";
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
});
