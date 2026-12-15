import { describe, expect, it, vi } from "vitest";
import { ApiError, type Job, type JobNotices, type JobParty, type NoticeRow } from "./api";
import { JobNoticesPanel, nextEvents, type NoticesApi } from "./Notices";
import { byLabel, change, click, render, settle } from "./testDom";

const job: Job = {
  id: "j1", number: 42, version: 3, source: "phone", service_type: "tow", status: "completed", urgency: "standard",
  pickup_address: "1 Main St", pickup_notes: null, destination_address: "Lot", destination_notes: null, created_at: "2026-12-14T14:00:00Z"
};

const OWNER: JobParty = {
  id: "p1", role: "owner", name: "Pat Rivera", address_line1: "12 Palm Ave", address_line2: null, city: "Tampa", state: "FL",
  postal_code: "33601", phone: null, email: null, source: "Registration", has_mailing_address: true, recorded_by: "Dana",
  recorded_at: "2026-12-14T15:00:00Z", changed: false
};
const NO_ADDRESS: JobParty = { ...OWNER, id: "p2", role: "lienholder", name: "Gulf Credit Union", address_line1: null, city: null, state: null, postal_code: null, has_mailing_address: false };

const PREPARED: NoticeRow = {
  id: "n1", kind: "letter", method: "certified_mail", subject: "Vehicle at our lot", reference: null, status: "prepared",
  recipient: { party_id: "p1", role: "owner", name: "Pat Rivera", address_line1: "12 Palm Ave", address_line2: null, city: "Tampa", state: "FL", postal_code: "33601" },
  mailed_on: null, tracking_number: null, prepared_by: "Dana", prepared_at: "2026-12-14T16:00:00Z", events: []
};

function notices(over: Partial<JobNotices> = {}): JobNotices {
  return { job_id: "j1", notices: [], can_manage: true, ...over };
}

function noticesApi(over: Partial<NoticesApi> = {}): NoticesApi {
  return {
    load: vi.fn(async () => notices()),
    parties: vi.fn(async () => [OWNER, NO_ADDRESS]),
    prepare: vi.fn(async () => notices({ notices: [PREPARED] })),
    record: vi.fn(async () => notices({ notices: [{ ...PREPARED, status: "mailed", mailed_on: "2026-12-15" }] })),
    ...over
  };
}

const button = (view: Element, text: string) => [...view.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement;

describe("nextEvents", () => {
  it("offers only what can happen next", () => {
    expect(nextEvents("prepared")).toEqual(["mailed", "cancelled", "note"]);
    expect(nextEvents("mailed")).toEqual(["delivered", "returned", "note"]);
    for (const ended of ["delivered", "returned", "cancelled"] as const) expect(nextEvents(ended)).toEqual(["note"]);
  });
});

describe("JobNoticesPanel", () => {
  it("records a notice to a party with an address only", async () => {
    const api = noticesApi();
    const view = render(<JobNoticesPanel job={job} api={api} />);
    await settle();
    const options = [...byLabel<HTMLSelectElement>(view, "Send to").options].map(o => o.textContent);
    expect(options).toEqual(["Choose a party", "Pat Rivera (owner) · Tampa, FL"]);
    const save = button(view, "Record notice");
    expect(save.disabled).toBe(true);
    change(byLabel(view, "Send to"), "p1");
    change(byLabel(view, "Type"), "letter");
    change(byLabel(view, "Subject"), "Vehicle at our lot");
    click(save);
    await settle();
    expect(api.prepare).toHaveBeenCalledWith("j1", expect.objectContaining({
      party_id: "p1", kind: "letter", method: "certified_mail", subject: "Vehicle at our lot", reference: null,
      idempotency_key: expect.stringMatching(/^notice-[a-z]{24}$/)
    }));
    expect(view.textContent).toContain("Letter recorded.");
    expect(view.textContent).toContain("Prepared, not mailed");
    expect(view.textContent).toContain("12 Palm Ave, Tampa, FL 33601");
  });

  it("marks a notice mailed with a date and tracking number", async () => {
    const api = noticesApi({ load: vi.fn(async () => notices({ notices: [PREPARED] })) });
    const view = render(<JobNoticesPanel job={job} api={api} />);
    await settle();
    const item = view.querySelector(".notice-item") as HTMLElement;
    const save = button(item, "Save");
    expect(save.disabled).toBe(true); // mailed needs a date
    change(byLabel(item, "Date"), "2026-12-15");
    change(byLabel(item, "Tracking number"), "9400 1000 0000 0000 0000 00");
    click(save);
    await settle();
    expect(api.record).toHaveBeenCalledWith("n1", expect.objectContaining({
      kind: "mailed", happened_on: "2026-12-15", tracking_number: "9400 1000 0000 0000 0000 00", note: null
    }));
    expect(view.textContent).toContain("Mailed");
  });

  it("needs a reason to cancel", async () => {
    const api = noticesApi({ load: vi.fn(async () => notices({ notices: [PREPARED] })) });
    const view = render(<JobNoticesPanel job={job} api={api} />);
    await settle();
    const item = view.querySelector(".notice-item") as HTMLElement;
    change(byLabel(item, "What happened"), "cancelled");
    expect(button(item, "Save").disabled).toBe(true);
    change(byLabel(item, "Why it was cancelled"), "Owner picked it up");
    expect(button(item, "Save").disabled).toBe(false);
  });

  it("reuses the same key when a failed save is retried", async () => {
    const prepare = vi.fn()
      .mockRejectedValueOnce(new TypeError("network"))
      .mockResolvedValueOnce(notices({ notices: [PREPARED] }));
    const view = render(<JobNoticesPanel job={job} api={noticesApi({ prepare })} />);
    await settle();
    change(byLabel(view, "Send to"), "p1");
    change(byLabel(view, "Subject"), "Vehicle at our lot");
    click(button(view, "Record notice"));
    await settle();
    expect(view.textContent).toContain("it won't be recorded twice");
    click(button(view, "Record notice"));
    await settle();
    expect(prepare.mock.calls[0][1].idempotency_key).toBe(prepare.mock.calls[1][1].idempotency_key);
  });

  it("shows the server's reason when it refuses", async () => {
    const prepare = vi.fn(async () => { throw new ApiError("That party entry was changed or removed; reload and pick again.", 409); });
    const view = render(<JobNoticesPanel job={job} api={noticesApi({ prepare })} />);
    await settle();
    change(byLabel(view, "Send to"), "p1");
    change(byLabel(view, "Subject"), "x");
    click(button(view, "Record notice"));
    await settle();
    expect(view.textContent).toContain("changed or removed");
  });

  it("is read only without manage and says what to do with no addressed party", async () => {
    const readOnly = noticesApi({ load: vi.fn(async () => notices({ notices: [PREPARED], can_manage: false })) });
    const view = render(<JobNoticesPanel job={job} api={readOnly} />);
    await settle();
    expect(view.textContent).toContain("Vehicle at our lot");
    expect(view.querySelector("form")).toBeNull();
    expect(readOnly.parties).not.toHaveBeenCalled();

    const noParty = noticesApi({ parties: vi.fn(async () => [NO_ADDRESS]) });
    const other = render(<JobNoticesPanel job={job} api={noParty} />);
    await settle();
    expect(other.textContent).toContain("first add the owner, lienholder or insurer with a mailing address");
  });

  it("hides itself from roles that can't see notices", async () => {
    const api = noticesApi({ load: vi.fn(async () => { throw new ApiError("Forbidden", 403); }) });
    const view = render(<JobNoticesPanel job={job} api={api} />);
    await settle();
    expect(view.textContent).toBe("");
  });
});
