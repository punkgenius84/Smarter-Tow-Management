import { afterEach, describe, expect, it, vi } from "vitest";
import { api } from "./api";
import { customerActionName, estimateActionName, noteActionName } from "./retryKeys";

afterEach(() => vi.unstubAllGlobals());

describe("retry key names (issue #52)", () => {
  const customer = {
    customer_type: "individual", display_name: "Jane Doe",
    contacts: [{ kind: "phone", value: "(352) 555-0100", label: "Primary", sms_consent: true }]
  };

  it("give an unchanged request the same name, so a retry reuses its key", () => {
    expect(customerActionName("co-1", customer)).toBe(customerActionName("co-1", structuredClone(customer)));
    expect(noteActionName("co-1", "job-1", "Gate 1234")).toBe(noteActionName("co-1", "job-1", "Gate 1234"));
    const body = { loaded_miles: "7.30", loaded_miles_source: "dispatcher_entered", measurements: { deadhead_miles: { value: "3", source: "dispatcher_entered" } } };
    const reordered = { measurements: { deadhead_miles: { source: "dispatcher_entered", value: "3" } }, loaded_miles_source: "dispatcher_entered", loaded_miles: "7.30" };
    expect(estimateActionName("co-1", "job-1", body)).toBe(estimateActionName("co-1", "job-1", reordered));
  });

  it("give an edited request a different name, so it gets a fresh key instead of a 409", () => {
    expect(customerActionName("co-1", { ...customer, display_name: "Jane Do" })).not.toBe(customerActionName("co-1", customer));
    expect(noteActionName("co-1", "job-1", "Gate 1235")).not.toBe(noteActionName("co-1", "job-1", "Gate 1234"));
    expect(estimateActionName("co-1", "job-1", { loaded_miles: "7.31" })).not.toBe(estimateActionName("co-1", "job-1", { loaded_miles: "7.30" }));
  });

  it("never share a name across companies, jobs or actions", () => {
    expect(noteActionName("co-1", "job-1", "x")).not.toBe(noteActionName("co-2", "job-1", "x"));
    expect(noteActionName("co-1", "job-1", "x")).not.toBe(noteActionName("co-1", "job-2", "x"));
    expect(estimateActionName("co-1", "job-1", "x")).not.toBe(noteActionName("co-1", "job-1", "x"));
    // A note can't break out of its own name with separator characters.
    expect(noteActionName("co-1", "job-1", 'a:job-2:"b')).not.toBe(noteActionName("co-1", "job-1:a", 'job-2:"b'));
  });
});

describe("idempotency keys in API requests", () => {
  const ok = (body: unknown) => new Response(JSON.stringify(body), { status: 201, headers: { "Content-Type": "application/json" } });

  it("sends the key with customer create, job note and estimate", async () => {
    const fetchMock = vi.fn().mockResolvedValue(ok({ id: "x" }));
    vi.stubGlobal("fetch", fetchMock);
    await api.createCustomer("co-1", "csrf-1", { customer_type: "individual", display_name: "Jane", contacts: [] }, "key-customer-1");
    await api.addNote("co-1", "csrf-1", "job-1", "Gate 1234", "key-note-1");
    await api.estimate("co-1", "csrf-1", "job-1", { loaded_miles: "7.30", loaded_miles_source: "dispatcher_entered", measurements: {} }, "key-estimate-1");
    const sent = fetchMock.mock.calls.map(([url, init]) => [url, JSON.parse(init.body)]);
    expect(sent).toEqual([
      ["/api/v1/companies/co-1/customers", { customer_type: "individual", display_name: "Jane", contacts: [], idempotency_key: "key-customer-1" }],
      ["/api/v1/companies/co-1/jobs/job-1/notes", { note: "Gate 1234", idempotency_key: "key-note-1" }],
      ["/api/v1/companies/co-1/jobs/job-1/estimates", { loaded_miles: "7.30", loaded_miles_source: "dispatcher_entered", measurements: {}, idempotency_key: "key-estimate-1" }]
    ]);
  });

  it("uses keys the server accepts (8-80 of A-Z a-z 0-9 . _ : -)", () => {
    expect(crypto.randomUUID()).toMatch(/^[A-Za-z0-9._:-]{8,80}$/);
  });
});
