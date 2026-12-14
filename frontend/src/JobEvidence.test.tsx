import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Attachment } from "./api";
import { directionsUrl, JobEvidence, type EvidenceApi } from "./JobEvidence";
import { byLabel, change, click, render, settle } from "./testDom";

afterEach(() => vi.restoreAllMocks());

const row = (id: string, extra: Partial<Attachment> = {}): Attachment => ({
  id, job_id: "j1", kind: "photo", content_type: "image/jpeg", byte_size: 10, sha256: "x".repeat(64), caption: null,
  job_status: "on_scene", signer_name: null, uploaded_by_user_id: "u1", created_at: "2026-12-08T12:00:00Z", ...extra
});

function setup(rows: Attachment[] = [], overrides: Partial<EvidenceApi> = {}, canAdd = true, prepare = vi.fn(async () => "BASE64JPEG")) {
  const evidence: EvidenceApi = {
    list: vi.fn(async () => rows),
    add: vi.fn(async body => row("new", { kind: body.kind, caption: body.caption ?? null, signer_name: body.signer_name ?? null })),
    contentUrl: id => `/content/${id}`,
    ...overrides
  };
  return { evidence, prepare, view: render(<JobEvidence evidence={evidence} canAdd={canAdd} prepare={prepare} />) };
}

function pickFile(view: HTMLElement) {
  const input = view.querySelector<HTMLInputElement>("input[type=file]")!;
  Object.defineProperty(input, "files", { value: [new File(["x"], "p.jpg", { type: "image/jpeg" })], configurable: true });
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

describe("directionsUrl", () => {
  it("encodes the address for the map app", () => {
    expect(directionsUrl(" 123 Main St, Ocala, FL ")).toBe("https://www.google.com/maps/dir/?api=1&destination=123%20Main%20St%2C%20Ocala%2C%20FL");
  });
});

describe("JobEvidence", () => {
  it("shows photos with captions and signatures", async () => {
    const { view } = setup([row("p1", { caption: "rear bumper" }), row("s1", { kind: "signature", content_type: "image/png", signer_name: "Jordan" })]);
    await settle();
    expect(view.querySelector("img")?.getAttribute("src")).toBe("/content/p1");
    expect(view.textContent).toContain("rear bumper");
    expect(view.textContent).toContain("Signed by Jordan");
  });

  it("re-encodes and uploads a photo with its note", async () => {
    const { view, evidence, prepare } = setup();
    await settle();
    change(byLabel<HTMLInputElement>(view, "Photo note"), " scratch ");
    pickFile(view);
    await settle(); await settle();
    expect(prepare).toHaveBeenCalled();
    expect(evidence.add).toHaveBeenCalledWith({ kind: "photo", content_type: "image/jpeg", data_base64: "BASE64JPEG", caption: "scratch" });
    expect(view.textContent).toContain("Photo saved.");
  });

  it("shows the server's refusal", async () => {
    const { view } = setup([], { add: vi.fn(async () => { throw new ApiError("The file isn't the image type it claims to be.", 422); }) });
    await settle();
    pickFile(view);
    await settle(); await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("isn't the image type");
  });

  it("requires a signer name and some ink before saving a signature", async () => {
    const { view, evidence } = setup();
    await settle();
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Customer signature")!);
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Save signature")!);
    expect(view.querySelector("[role=alert]")?.textContent).toContain("signer's name");
    change(byLabel<HTMLInputElement>(view, "Signer's name"), "Jordan");
    click([...view.querySelectorAll("button")].find(b => b.textContent === "Save signature")!);
    expect(view.querySelector("[role=alert]")?.textContent).toContain("sign in the box");
    expect(evidence.add).not.toHaveBeenCalled();
  });

  it("is read-only when adding isn't allowed", async () => {
    const { view } = setup([], {}, false);
    await settle();
    expect(view.querySelector("input[type=file]")).toBeNull();
    expect(view.textContent).toContain("No photos yet.");
  });
});
