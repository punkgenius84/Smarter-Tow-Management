import { act } from "react";
import { describe, expect, it, vi } from "vitest";
import { ApiError, type ImportPreview, type ImportRead } from "./api";
import { CustomerImport, type ImportApi } from "./CustomerImport";
import { byLabel, change, click, render, settle } from "./testDom";

const read: ImportRead = {
  file_kind: "csv", headers: ["Customer Name", "Account Type", "Phone"], row_count: 3, sample: [],
  suggested: { name: 0, company: null, customer_type: 1, phone: 2, phone_2: null, email: null },
  fields: [
    { field: "name", label: "Name" }, { field: "company", label: "Company" }, { field: "customer_type", label: "Customer type" },
    { field: "phone", label: "Phone" }, { field: "phone_2", label: "Second phone" }, { field: "email", label: "Email" }
  ]
};
const preview: ImportPreview = {
  file_sha256: "a".repeat(64), plan_sha256: "b".repeat(64), counts: { create: 2, exists: 1, repeat: 0, skip: 0 }, shown: 3, total: 3,
  rows: [
    { row: 2, name: "Pat Lee", customer_type: "individual", phones: ["+13525550142"], email: null, action: "create", problems: [] },
    { row: 3, name: "Marion County Sheriff", customer_type: "agency", phones: [], email: null, action: "create", problems: [] },
    { row: 4, name: "Sam Ortiz", customer_type: "individual", phones: [], email: null, action: "exists", problems: [] }
  ]
};

function makeApi(overrides: Partial<ImportApi> = {}): ImportApi {
  return {
    read: vi.fn(async () => read),
    preview: vi.fn(async () => preview),
    run: vi.fn(async () => ({ created: 2, counts: preview.counts })),
    ...overrides
  };
}

async function pick(view: HTMLElement, file = new File(["Customer Name\nPat Lee\n"], "towbook.csv", { type: "text/csv" })) {
  const input = byLabel<HTMLInputElement>(view, "Customer file");
  Object.defineProperty(input, "files", { value: [file], configurable: true });
  act(() => { input.dispatchEvent(new Event("change", { bubbles: true })); });
  for (let i = 0; i < 5; i++) await settle();
}

const button = (view: HTMLElement, text: string) =>
  [...view.querySelectorAll("button")].find(item => item.textContent?.startsWith(text)) as HTMLButtonElement;

describe("CustomerImport", () => {
  it("reads a file, previews with the chosen columns, then imports", async () => {
    const api = makeApi();
    const onImported = vi.fn();
    const view = render(<CustomerImport api={api} onImported={onImported} />);
    await pick(view);
    expect(api.read).toHaveBeenCalledWith({ filename: "towbook.csv", content_base64: expect.any(String) });
    expect(byLabel<HTMLSelectElement>(view, "Name").value).toBe("0");
    expect(byLabel<HTMLSelectElement>(view, "Company").value).toBe("");
    change(byLabel<HTMLSelectElement>(view, "Customer type"), "");
    click(button(view, "Preview import"));
    await settle();
    expect(api.preview).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ name: 0, customer_type: null, phone: 2 }));
    expect(view.textContent).toContain("2 new");
    expect(view.textContent).toContain("Already here");
    click(button(view, "Import 2 new customers"));
    await settle();
    expect(api.run).toHaveBeenCalledWith(expect.anything(), expect.anything(), "a".repeat(64), "b".repeat(64));
    expect(onImported).toHaveBeenCalled();
    expect(view.textContent).toContain("Imported 2 new customers");
  });

  it("pages through every row of a long file and filters by result", async () => {
    const rows = Array.from({ length: 450 }, (_, i) => ({
      row: i + 2, name: `Customer ${i + 1}`, customer_type: "individual", phones: [], email: null,
      action: (i === 449 ? "skip" : "create") as "skip" | "create", problems: i === 449 ? ["No name or company in this row."] : []
    }));
    const long: ImportPreview = { ...preview, counts: { create: 449, exists: 0, repeat: 0, skip: 1 }, rows, shown: 450, total: 450 };
    const view = render(<CustomerImport api={makeApi({ preview: vi.fn(async () => long) })} />);
    await pick(view);
    click(button(view, "Preview import"));
    await settle();
    expect(view.textContent).toContain("Rows 1 to 200 of 450");
    expect(view.textContent).not.toContain("Customer 450");
    click(button(view, "Next rows"));
    click(button(view, "Next rows"));
    expect(view.textContent).toContain("Rows 401 to 450 of 450");
    expect(view.textContent).toContain("Customer 450");
    expect(button(view, "Next rows").disabled).toBe(true);
    change(byLabel<HTMLSelectElement>(view, "Show"), "skip");
    expect(view.textContent).toContain("Rows 1 to 1 of 1");
    expect(view.querySelectorAll("tbody tr")).toHaveLength(1);
    expect(button(view, "Next rows")).toBeUndefined();
  });

  it("changing a column clears the old preview", async () => {
    const view = render(<CustomerImport api={makeApi()} />);
    await pick(view);
    click(button(view, "Preview import"));
    await settle();
    expect(button(view, "Import 2")).toBeTruthy();
    change(byLabel<HTMLSelectElement>(view, "Phone"), "");
    expect(button(view, "Import 2")).toBeUndefined();
  });

  it("needs a name or company column before previewing", async () => {
    const view = render(<CustomerImport api={makeApi()} />);
    await pick(view);
    change(byLabel<HTMLSelectElement>(view, "Name"), "");
    expect(button(view, "Preview import").disabled).toBe(true);
    expect(view.textContent).toContain("Pick the column");
  });

  it("shows the server's reason for an unusable file", async () => {
    const api = makeApi({ read: vi.fn(async () => { throw new ApiError("Old Excel .xls files can't be read. Save it as .xlsx or CSV.", 422); }) });
    const view = render(<CustomerImport api={api} />);
    await pick(view, new File(["x"], "old.xls"));
    expect(view.querySelector("[role=alert]")?.textContent).toContain(".xls");
  });

  it("refuses a file over 3 MB without sending it", async () => {
    const api = makeApi();
    const view = render(<CustomerImport api={api} />);
    await pick(view, new File([new Uint8Array(3 * 1024 * 1024 + 1)], "big.csv"));
    expect(api.read).not.toHaveBeenCalled();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("over 3 MB");
  });
});
