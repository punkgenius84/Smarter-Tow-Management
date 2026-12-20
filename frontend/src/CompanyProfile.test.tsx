import { describe, expect, it, vi } from "vitest";
import { ApiError, type Company } from "./api";
import { CompanyProfile, StorageRateSettings, type StorageRateApi } from "./CompanyProfile";
import { byLabel, change, click, render, settle } from "./testDom";

const company: Company = { company_id: "c1", membership_id: "m1", name: "Demo Towing", timezone: "America/New_York" };

describe("CompanyProfile", () => {
  it("renames the company and previews the top-left name", async () => {
    const rename = vi.fn(async (name: string) => name.trim());
    const view = render(<CompanyProfile company={company} rename={rename} />);
    change(byLabel<HTMLInputElement>(view, "Company name"), "Big Jay's Towing and Auto");
    expect(view.textContent).toContain("BIG JAY'S");
    click(view.querySelector("button.primary")!);
    await settle();
    expect(rename).toHaveBeenCalledWith("Big Jay's Towing and Auto");
    expect(view.querySelector("[role=status]")?.textContent).toContain("saved");
  });

  it("explains an owner-only refusal", async () => {
    const rename = vi.fn(async () => { throw new ApiError("Missing permission", 403); });
    const view = render(<CompanyProfile company={company} rename={rename} />);
    change(byLabel<HTMLInputElement>(view, "Company name"), "Other");
    click(view.querySelector("button.primary")!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Only the owner");
  });
});

describe("StorageRateSettings", () => {
  const rateApi = (over: Partial<StorageRateApi> = {}): StorageRateApi => ({
    load: vi.fn(async () => ({ daily_rate_minor: null })),
    save: vi.fn(async (rate: string | null) => ({ daily_rate_minor: rate === null ? null : Math.round(Number(rate) * 100) })),
    ...over
  });

  it("saves the owner's daily rate and can clear it", async () => {
    const api = rateApi();
    const view = render(<StorageRateSettings api={api} />);
    await settle();
    const input = byLabel<HTMLInputElement>(view, "Rate per day");
    const save = view.querySelector("button.primary") as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    change(input, "$35");
    click(save);
    await settle();
    expect(api.save).toHaveBeenCalledWith("35");
    expect(view.querySelector("[role=status]")?.textContent).toBe("Saved: $35.00 a day.");
    expect(input.value).toBe("35.00");
    change(input, "");
    click(save);
    await settle();
    expect(api.save).toHaveBeenLastCalledWith(null);
    expect(view.querySelector("[role=status]")?.textContent).toContain("cleared");
  });

  it("shows the saved rate and says the app doesn't check legal limits", async () => {
    const view = render(<StorageRateSettings api={rateApi({ load: vi.fn(async () => ({ daily_rate_minor: 4250 })) })} />);
    await settle();
    expect(byLabel<HTMLInputElement>(view, "Rate per day").value).toBe("42.50");
    expect(view.textContent).toContain("doesn't check it against county or state limits");
  });

  it("stays hidden for people who aren't the owner", async () => {
    const view = render(<StorageRateSettings api={rateApi({ load: vi.fn(async () => { throw new ApiError("Missing permission", 403); }) })} />);
    await settle();
    expect(view.textContent).toBe("");
  });

  it("shows the server's reason when a rate is refused", async () => {
    const api = rateApi({ save: vi.fn(async () => { throw new ApiError("Daily storage rate: amount must be a dollar amount such as 125.50.", 422); }) });
    const view = render(<StorageRateSettings api={api} />);
    await settle();
    change(byLabel<HTMLInputElement>(view, "Rate per day"), "abc");
    click(view.querySelector("button.primary")!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("dollar amount");
  });
});
