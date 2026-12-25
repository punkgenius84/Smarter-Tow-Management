import { describe, expect, it, vi } from "vitest";
import { ApiError, type CompanyReport, type DownloadedFile } from "./api";
import { QuickBooksExport } from "./QuickBooksExport";
import { ReportsPage } from "./Reports";
import { click, render, settle } from "./testDom";

const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent === text) as HTMLButtonElement | undefined;
const file = (): DownloadedFile => ({ filename: "smarter-tow-quickbooks-2026-12-01-to-2026-12-16.zip", blob: new Blob(["zip"]) });
const report: CompanyReport = {
  start: "2026-12-16", end: "2026-12-16",
  calls: { total: 0, completed: 0, cancelled: 0, unable_to_service: 0, open: 0, by_service: {} },
  money: { invoiced_minor: 0, invoice_count: 0, paid_minor: 0, refunded_minor: 0, collected_minor: 0, outstanding_now_minor: 0 },
  drivers: [], days: []
};

describe("QuickBooksExport", () => {
  it("downloads the zip for the dates shown and says where the steps are", async () => {
    const download = vi.fn(async () => file());
    const save = vi.fn<(saved: DownloadedFile) => void>();
    const root = render(<QuickBooksExport download={download} start="2026-12-01" end="2026-12-16" save={save} />);
    click(button(root, "Download for QuickBooks")!);
    await settle();
    expect(download).toHaveBeenCalledWith("2026-12-01", "2026-12-16");
    expect(save).toHaveBeenCalledTimes(1);
    expect(save.mock.calls[0][0].filename).toBe("smarter-tow-quickbooks-2026-12-01-to-2026-12-16.zip");
    expect(root.textContent).toContain("Downloaded smarter-tow-quickbooks-2026-12-01-to-2026-12-16.zip");
    expect(root.textContent).toContain("READ-ME-FIRST.txt");
  });

  it("explains a refusal and saves nothing", async () => {
    const save = vi.fn();
    const root = render(<QuickBooksExport download={async () => { throw new ApiError("Forbidden", 403); }} start="2026-12-01" end="2026-12-16" save={save} />);
    click(button(root, "Download for QuickBooks")!);
    await settle();
    expect(save).not.toHaveBeenCalled();
    expect(root.querySelector("[role=alert]")?.textContent).toContain("owner and billing roles");
  });

  it("shows the server's message for a bad range", async () => {
    const root = render(<QuickBooksExport download={async () => { throw new ApiError("Pick a range of 366 days or fewer.", 422); }} start="2025-01-01" end="2026-12-16" save={vi.fn()} />);
    click(button(root, "Download for QuickBooks")!);
    await settle();
    expect(root.querySelector("[role=alert]")?.textContent).toBe("Pick a range of 366 days or fewer.");
  });
});

describe("ReportsPage QuickBooks button", () => {
  const today = new Date(2026, 11, 16, 9, 0);

  it("appears once the report loads when the export is available", async () => {
    const quickbooks = vi.fn(async () => file());
    const root = render(<ReportsPage api={{ summary: async () => report, quickbooks }} today={today} />);
    await settle();
    expect(button(root, "Download for QuickBooks")).toBeDefined();
  });

  it("stays hidden without the export or when the report is refused", async () => {
    const plain = render(<ReportsPage api={{ summary: async () => report }} today={today} />);
    await settle();
    expect(button(plain, "Download for QuickBooks")).toBeUndefined();
    const refused = render(<ReportsPage api={{ summary: async () => { throw new ApiError("Forbidden", 403); }, quickbooks: async () => file() }} today={today} />);
    await settle();
    expect(button(refused, "Download for QuickBooks")).toBeUndefined();
  });
});
