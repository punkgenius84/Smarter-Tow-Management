import { describe, expect, it, vi } from "vitest";
import { ApiError, type Company } from "./api";
import { CompanyProfile } from "./CompanyProfile";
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
