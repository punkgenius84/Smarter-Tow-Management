import { afterEach, describe, expect, it, vi } from "vitest";
import { api, nextDriverStatus, TOWING_SERVICES, type Job } from "./api";

afterEach(() => vi.unstubAllGlobals());

const job = (status: string, service_type = "tow"): Job => ({
  id: "job-1", number: 1, version: 1, source: "phone", service_type,
  status, urgency: null, pickup_address: "1 Main St", pickup_notes: null,
  destination_address: "2 Main St", destination_notes: null, created_at: "2026-01-01T00:00:00Z"
});

describe("nextDriverStatus", () => {
  it.each([
    ["dispatched", "accepted"],
    ["accepted", "en_route"],
    ["en_route", "on_scene"],
    ["on_scene", "loaded"],
    ["loaded", "en_route_to_dest"],
    ["en_route_to_dest", "at_dest"],
    ["at_dest", "completed"]
  ])("advances a tow from %s to %s", (from, to) => {
    expect(nextDriverStatus(job(from))).toBe(to);
  });

  it.each(["jump_start", "lockout", "tire_change", "fuel_delivery", "winch_out"])(
    "completes roadside work directly from on_scene for %s",
    service => expect(nextDriverStatus(job("on_scene", service))).toBe("completed")
  );

  it("does not invent a next action for terminal or unsupported states", () => {
    expect(nextDriverStatus(job("completed"))).toBeNull();
    expect(nextDriverStatus(job("cancelled"))).toBeNull();
    expect(nextDriverStatus(job("new"))).toBeNull();
  });
});


describe("API retry handling", () => {
  it("surfaces Retry-After and does not automatically retry a throttled request", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(
      JSON.stringify({ detail: "Too many requests." }),
      { status: 429, headers: { "Content-Type": "application/json", "Retry-After": "4" } }
    ));
    vi.stubGlobal("fetch", fetchMock);
    await expect(api.me()).rejects.toMatchObject({
      status: 429,
      retryAfterSeconds: 4
    });
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});

describe("TOWING_SERVICES", () => {
  it("matches the backend's TOWING_SERVICES set", async () => {
    const { readFileSync } = await import("node:fs");
    // vitest runs from frontend/ (locally and in CI); the backend enum is the source of truth.
    const source = readFileSync(`${process.cwd()}/../backend/app/job_models.py`, "utf8");
    const enumValues = Object.fromEntries([...source.matchAll(/^\s+([A-Z_]+) = "([a-z_]+)"$/gm)].map(m => [m[1], m[2]]));
    const towing = source.match(/^TOWING_SERVICES = frozenset\(\{([^}]*)\}\)/m)?.[1] ?? "";
    const backend = [...towing.matchAll(/ServiceType\.([A-Z_]+)/g)].map(m => enumValues[m[1]]).sort();
    expect(backend.length).toBeGreaterThan(0);
    expect([...TOWING_SERVICES].sort()).toEqual(backend);
  });
});
