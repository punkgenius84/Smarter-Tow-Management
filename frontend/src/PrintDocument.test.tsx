import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Branding, type Job, type PricingDocument } from "./api";
import { BrandingSettings, type BrandingApi } from "./CompanyProfile";
import { InvoicePanel } from "./InvoicePanel";
import { displayPhone } from "./PrintDocument";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => { vi.restoreAllMocks(); document.body.classList.remove("printing-sheet"); });

const branding = (extra: Partial<Branding> = {}): Branding => ({
  company_id: "c1", name: "Big Jay's Towing and Auto", phone: "+13525550142", email: "dispatch@bigjays.example",
  address: "9 Depot Rd\nOcala, FL 34470", website: "bigjays.example", logo_sha256: null, ...extra
});
const job: Job = {
  id: "job-1", number: 7, version: 4, source: "phone", service_type: "tow", status: "completed", urgency: null,
  pickup_address: "1 Main St", pickup_notes: null, destination_address: "2 Main St", destination_notes: null, created_at: "2026-11-30T12:00:00Z"
};
const invoice: PricingDocument = {
  id: "i1", job_id: "job-1", document_type: "invoice_issued", total_minor: 18750, currency: "USD", source_snapshot_id: null,
  created_at: "2026-11-30T12:00:00Z", payload: { lines: [{ code: "hook_fee", amount_minor: 9500 }, { code: "loaded_miles", amount_minor: 9250 }] }
};
const button = (root: ParentNode, text: string) => [...root.querySelectorAll("button")].find(item => item.textContent?.includes(text)) as HTMLButtonElement | undefined;

describe("printed documents", () => {
  it("formats US phone numbers for paper", () => {
    expect(displayPhone("+13525550142")).toBe("(352) 555-0142");
    expect(displayPhone("+442071234567")).toBe("+442071234567");
    expect(displayPhone(null)).toBe("");
  });

  it("prints an invoice under the company's own header", async () => {
    const print = vi.spyOn(window, "print").mockImplementation(() => undefined);
    const view = render(<InvoicePanel job={job} load={async () => [invoice]} issue={vi.fn()} onJobStale={vi.fn()} branding={branding({ logo_sha256: "a".repeat(64) })} customerName="Pat Lee" />);
    await settle();
    click(view.querySelector(".pricing-doc-row")!);
    await settle();
    click(button(view, "Print invoice")!);
    await settle();
    const sheet = view.querySelector(".print-sheet")!;
    expect(sheet.textContent).toContain("Big Jay's Towing and Auto");
    expect(sheet.textContent).toContain("(352) 555-0142 · dispatch@bigjays.example · bigjays.example");
    expect(sheet.textContent).toContain("Ocala, FL 34470");
    expect(sheet.textContent).toContain("Pat Lee");
    expect(sheet.textContent).toContain("$187.50");
    expect(sheet.querySelector("img")?.getAttribute("src")).toBe(`/api/v1/companies/c1/branding/logo?v=${"a".repeat(64)}`);
    expect(document.body.classList.contains("printing-sheet")).toBe(true);
    click(button(view, "Print or save as PDF")!);
    expect(print).toHaveBeenCalledOnce();
    click(button(view, "Close")!);
    await settle();
    expect(view.querySelector(".print-sheet")).toBeNull();
    expect(document.body.classList.contains("printing-sheet")).toBe(false);
  });

  it("offers no print without the company's branding", async () => {
    const view = render(<InvoicePanel job={job} load={async () => [invoice]} issue={vi.fn()} onJobStale={vi.fn()} />);
    await settle();
    click(view.querySelector(".pricing-doc-row")!);
    await settle();
    expect(button(view, "Print invoice")).toBeUndefined();
  });

  it("shows the name alone when no logo or contact lines are set", async () => {
    const view = render(<InvoicePanel job={job} load={async () => [invoice]} issue={vi.fn()} onJobStale={vi.fn()} branding={branding({ phone: null, email: null, address: null, website: null })} />);
    await settle();
    click(view.querySelector(".pricing-doc-row")!);
    await settle();
    click(button(view, "Print invoice")!);
    await settle();
    expect(view.querySelector(".print-sheet img")).toBeNull();
    expect(view.querySelector(".print-contact")).toBeNull();
    expect(view.querySelector(".print-company")?.textContent).toBe("Big Jay's Towing and Auto");
  });
});

describe("BrandingSettings", () => {
  const fakeApi = (over: Partial<BrandingApi> = {}): BrandingApi => ({
    update: vi.fn(async changes => branding({ ...changes, phone: "+13525550199" } as Partial<Branding>)),
    setLogo: vi.fn(async () => branding({ logo_sha256: "b".repeat(64) })),
    removeLogo: vi.fn(async () => branding()),
    ...over
  });

  it("sends only the lines that changed and shows the saved values", async () => {
    const api = fakeApi();
    const onChange = vi.fn();
    const view = render(<BrandingSettings branding={branding()} api={api} onChange={onChange} />);
    change(byLabel<HTMLInputElement>(view, "Phone"), "352 555 0199");
    change(byLabel<HTMLInputElement>(view, "Website"), "");
    click(button(view, "Save printed details")!);
    await settle();
    expect(api.update).toHaveBeenCalledWith({ phone: "352 555 0199", website: null });
    expect(onChange).toHaveBeenCalled();
    expect(byLabel<HTMLInputElement>(view, "Phone").value).toBe("(352) 555-0199");
    expect(view.textContent).toContain("Saved.");
  });

  it("refuses a logo that isn't an image before uploading, and explains an owner-only refusal", async () => {
    const api = fakeApi({ update: vi.fn().mockRejectedValue(new ApiError("Forbidden", 403)) });
    const view = render(<BrandingSettings branding={branding()} api={api} onChange={vi.fn()} />);
    const input = view.querySelector<HTMLInputElement>("input[type=file]")!;
    Object.defineProperty(input, "files", { value: [new File(["<svg/>"], "logo.svg", { type: "image/svg+xml" })] });
    input.dispatchEvent(new Event("change", { bubbles: true }));
    await settle();
    expect(api.setLogo).not.toHaveBeenCalled();
    expect(view.textContent).toContain("PNG, JPEG or WebP");
    change(byLabel<HTMLInputElement>(view, "Email"), "new@bigjays.example");
    click(button(view, "Save printed details")!);
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("Only the owner");
  });

  it("previews the printed header", () => {
    const view = render(<BrandingSettings branding={branding()} api={fakeApi()} onChange={vi.fn()} />);
    expect(view.querySelector(".branding-preview .print-company")?.textContent).toBe("Big Jay's Towing and Auto");
  });
});
