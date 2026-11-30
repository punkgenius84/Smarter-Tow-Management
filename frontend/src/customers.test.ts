import { afterEach, describe, expect, it, vi } from "vitest";
import { api, type Contact, type Customer } from "./api";
import { findExistingCustomers, phoneDigits } from "./customers";

afterEach(() => vi.unstubAllGlobals());

const customer = (id: string, display_name: string): Customer => ({
  id, customer_type: "individual", display_name, created_at: "2026-11-30T00:00:00Z"
});
const contact = (customer_id: string, kind: "phone" | "email", value: string): Contact => ({
  id: `${customer_id}-${value}`, customer_id, kind, value, label: "Primary", sms_consent: false, created_at: "2026-11-30T00:00:00Z"
});

describe("phoneDigits", () => {
  it.each([
    ["(352) 555-0100", "13525550100"],
    ["352.555.0100", "13525550100"],
    ["+1 352 555 0100", "13525550100"],
    ["1-352-555-0100", "13525550100"],
    ["+13525550100", "13525550100"]
  ])("reads %s as NANP digits", (input, expected) => {
    expect(phoneDigits(input)).toBe(expected);
  });

  it("leaves non-NANP lengths alone", () => {
    expect(phoneDigits("+44 20 7946 0958")).toBe("442079460958");
    expect(phoneDigits("555-0100")).toBe("5550100");
  });
});

describe("findExistingCustomers", () => {
  const people = [customer("a", "Jane Doe"), customer("b", "jane doe "), customer("c", "Jane Doering")];
  const contacts: Record<string, Contact[]> = {
    a: [contact("a", "phone", "+13525550100")],
    b: [contact("b", "email", "jane@example.com"), contact("b", "phone", "+13525550199")],
    c: [contact("c", "phone", "+13525550100")]
  };
  const lookup = () => ({
    customers: vi.fn(async () => people),
    contacts: vi.fn(async (id: string) => contacts[id] ?? [])
  });

  it("matches the same name (case-insensitive) and the same phone in any format", async () => {
    const l = lookup();
    const found = await findExistingCustomers(l, "  JANE DOE ", "(352) 555-0100");
    expect(found.map(item => item.id)).toEqual(["a"]);
    expect(l.customers).toHaveBeenCalledWith("JANE DOE");
    // "Jane Doering" only partially matches the name, so its contacts are never fetched.
    expect(l.contacts).not.toHaveBeenCalledWith("c");
  });

  it("does not match on name alone or on an email contact", async () => {
    expect(await findExistingCustomers(lookup(), "Jane Doe", "352-555-0000")).toEqual([]);
  });

  it("returns every match so the caller can refuse to guess", async () => {
    contacts.b.push(contact("b", "phone", "352 555 0100"));
    const found = await findExistingCustomers(lookup(), "Jane Doe", "3525550100");
    expect(found.map(item => item.id)).toEqual(["a", "b"]);
    contacts.b.pop();
  });

  it("skips the lookup when name or phone is blank", async () => {
    const l = lookup();
    expect(await findExistingCustomers(l, " ", "3525550100")).toEqual([]);
    expect(await findExistingCustomers(l, "Jane Doe", "--")).toEqual([]);
    expect(l.customers).not.toHaveBeenCalled();
  });
});

describe("customer API client", () => {
  it("searches only inside the given company and encodes the search text", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api.customers("co-1", "O'Brien & Sons");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/v1/companies/co-1/customers?limit=200&search=O'Brien%20%26%20Sons");
  });

  it("links the new call to the chosen customer", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ id: "job-1" }), { status: 201, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    await api.createJob("co-1", "csrf", { source: "phone", service_type: "tow", pickup_address: "1 Main St", customer_id: "cust-1" }, "key-1");
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/v1/companies/co-1/jobs");
    expect(JSON.parse(init.body)).toMatchObject({ customer_id: "cust-1", idempotency_key: "key-1" });
  });
});
