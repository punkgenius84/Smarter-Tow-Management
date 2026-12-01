import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { api, ApiError } from "./api";
import { emptyPaperCall, paperBadge, paperCallFields, type PaperCallDraft } from "./paperCall";
import { PaperCallFields } from "./PaperCallFields";
import { byLabel, change, click, render } from "./testDom";

afterEach(() => vi.unstubAllGlobals());

const now = new Date("2026-12-01T15:00:00Z");
const local = (iso: string) => {
  // A datetime-local string for the instant, in the test machine's time zone.
  const d = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};
const draft = (over: Partial<PaperCallDraft> = {}): PaperCallDraft => ({ enabled: true, receivedLocal: local("2026-12-01T12:12:00Z"), ref: "2026-12-01 A-07", ...over });

describe("paperCallFields", () => {
  it("adds nothing for a live call", () => {
    expect(paperCallFields(emptyPaperCall, now)).toEqual({ fields: {} });
  });

  it("sends the received time as a UTC instant and a normalized reference", () => {
    expect(paperCallFields(draft({ ref: "  2026-12-01   A-07 " }), now)).toEqual({
      fields: { received_at: "2026-12-01T12:12:00.000Z", paper_ref: "2026-12-01 A-07" }
    });
  });

  it.each([
    [{ receivedLocal: "" }, "Enter the time the call was received"],
    [{ receivedLocal: "not a date" }, "isn't a valid date"],
    [{ receivedLocal: local("2026-12-01T15:10:00Z") }, "can't be in the future"],
    [{ receivedLocal: local("2026-11-24T14:00:00Z") }, "older than 7 days"],
    [{ ref: "" }, "run-sheet reference"],
    [{ ref: "A;07<script>" }, "run-sheet reference"],
    [{ ref: "x".repeat(41) }, "run-sheet reference"]
  ])("rejects %j", (over, message) => {
    const result = paperCallFields(draft(over), now);
    expect("error" in result && result.error).toContain(message);
  });

  it("accepts small clock skew and a six-day-old call", () => {
    expect("fields" in paperCallFields(draft({ receivedLocal: local("2026-12-01T15:01:00Z") }), now)).toBe(true);
    expect("fields" in paperCallFields(draft({ receivedLocal: local("2026-11-25T16:00:00Z") }), now)).toBe(true);
  });

  it("labels back-entered jobs only", () => {
    expect(paperBadge({ paper_ref: "A-07" })).toBe("Paper A-07");
    expect(paperBadge({ paper_ref: null })).toBeNull();
    expect(paperBadge({})).toBeNull();
  });
});

describe("PaperCallFields", () => {
  let latest: PaperCallDraft = emptyPaperCall;
  function Harness() {
    const [value, setValue] = useState(emptyPaperCall);
    latest = value;
    return <form><PaperCallFields draft={value} onChange={patch => setValue(current => ({ ...current, ...patch }))} /></form>;
  }

  it("shows the received time and reference only for a paper call, both required", () => {
    const view = render(<Harness />);
    expect(view.querySelectorAll("input")).toHaveLength(1);
    click(view.querySelector("input[type=checkbox]")!);
    const time = byLabel<HTMLInputElement>(view, "Time received");
    const ref = byLabel<HTMLInputElement>(view, "Run-sheet reference");
    expect(time.type).toBe("datetime-local");
    expect(time.required && ref.required).toBe(true);
    change(time, "2026-12-01T07:12");
    change(ref, "A-07");
    expect(latest).toEqual({ enabled: true, receivedLocal: "2026-12-01T07:12", ref: "A-07" });
  });
});

describe("API contract", () => {
  const json = (body: unknown, status: number, headers: Record<string, string> = {}) =>
    new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json", ...headers } });

  it("sends received_at and paper_ref with a back-entered job", async () => {
    const fetchMock = vi.fn().mockResolvedValue(json({ id: "job-1" }, 201));
    vi.stubGlobal("fetch", fetchMock);
    await api.createJob("co-1", "csrf", { source: "phone", service_type: "lockout", pickup_address: "1 Main", received_at: "2026-12-01T12:12:00.000Z", paper_ref: "A-07" }, "key-job-0001");
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({ received_at: "2026-12-01T12:12:00.000Z", paper_ref: "A-07", idempotency_key: "key-job-0001" });
  });

  it("shows the request reference on a server error, not on a client error", async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(json({ detail: "Internal server error.", request_id: "abc123def456" }, 500, { "X-Request-ID": "abc123def456" }))
      .mockResolvedValueOnce(json({ detail: "Paper call A-07 was already entered as job #4." }, 409, { "X-Request-ID": "fff000eee111" }));
    vi.stubGlobal("fetch", fetchMock);
    const server = await api.jobs("co-1").catch(err => err);
    expect(server).toBeInstanceOf(ApiError);
    expect(server.message).toBe("Internal server error. Reference: abc123def456.");
    expect(server.requestId).toBe("abc123def456");
    const conflict = await api.jobs("co-1").catch(err => err);
    expect(conflict.message).toBe("Paper call A-07 was already entered as job #4.");
    expect(conflict.requestId).toBe("fff000eee111");
  });
});
