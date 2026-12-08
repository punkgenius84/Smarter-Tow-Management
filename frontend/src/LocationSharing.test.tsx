import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { LocationSharing, type GeoLike } from "./LocationSharing";
import { ageLabel, LiveMap } from "./LiveMap";
import { click, render, settle } from "./testDom";

vi.mock("leaflet", () => {
  const chain = () => ({ addTo: () => chain(), setView: () => chain(), bindTooltip: () => chain(), clearLayers: () => undefined, fitBounds: () => undefined, remove: () => undefined });
  return { map: chain, tileLayer: chain, layerGroup: chain, circleMarker: chain, default: {} };
});

afterEach(() => vi.restoreAllMocks());

function fakeGeo() {
  let success: PositionCallback | null = null;
  let fail: PositionErrorCallback | null | undefined = null;
  const geo: GeoLike & { emit: (lat: number, lng: number) => void; deny: () => void; cleared: number[] } = {
    cleared: [],
    watchPosition: vi.fn((ok: PositionCallback, err?: PositionErrorCallback | null) => { success = ok; fail = err; return 7; }),
    clearWatch: vi.fn((id: number) => { geo.cleared.push(id); }),
    emit: (lat, lng) => success?.({ coords: { latitude: lat, longitude: lng, accuracy: 9 } as GeolocationCoordinates, timestamp: Date.now() } as GeolocationPosition),
    deny: () => fail?.({ code: 1, message: "denied" } as GeolocationPositionError)
  };
  return geo;
}
const box = (view: HTMLElement) => view.querySelector<HTMLInputElement>("input[type=checkbox]")!;

describe("LocationSharing", () => {
  it("is off by default and sends positions only after the driver turns it on", async () => {
    const geo = fakeGeo();
    const report = vi.fn(async (_body: unknown) => ({ stored: true }));
    const view = render(<LocationSharing report={report} geo={geo} hasActiveJob />);
    expect(box(view).checked).toBe(false);
    expect(geo.watchPosition).not.toHaveBeenCalled();
    click(box(view));
    geo.emit(29.18, -82.14);
    await settle();
    expect(report).toHaveBeenCalledTimes(1);
    expect(report.mock.calls[0][0]).toMatchObject({ latitude: 29.18, longitude: -82.14, accuracy_m: 9 });
    geo.emit(29.19, -82.15); // within 15 s: throttled
    await settle();
    expect(report).toHaveBeenCalledTimes(1);
    click(box(view));
    expect(geo.cleared).toEqual([7]);
  });

  it("can't be turned on without an active job", () => {
    const view = render(<LocationSharing report={vi.fn()} geo={fakeGeo()} hasActiveJob={false} />);
    expect(box(view).disabled).toBe(true);
  });

  it("stops and explains when permission is denied or the job is no longer active", async () => {
    const geo = fakeGeo();
    const report = vi.fn(async () => { throw new ApiError("Your location is shared only while you're working an active job.", 422); });
    const view = render(<LocationSharing report={report} geo={geo} hasActiveJob />);
    click(box(view));
    geo.emit(1, 1);
    await settle();
    expect(box(view).checked).toBe(false);
    expect(view.querySelector("[role=alert]")?.textContent).toContain("active job");
    click(box(view));
    geo.deny();
    await settle();
    expect(view.querySelector("[role=alert]")?.textContent).toContain("permission was denied");
  });
});

describe("LiveMap", () => {
  it("labels ages and lists sharing drivers", async () => {
    expect(ageLabel(new Date(Date.now() - 20_000).toISOString())).toBe("just now");
    expect(ageLabel(new Date(Date.now() - 5 * 60_000).toISOString())).toBe("5 min ago");
    const load = vi.fn(async () => [{ driver_id: "d1", display_name: "Dee", job_id: "j1", job_number: 12, job_status: "en_route", latitude: 29.1, longitude: -82.1, accuracy_m: 8, recorded_at: new Date().toISOString(), received_at: new Date().toISOString() }]);
    const view = render(<LiveMap load={load} />);
    await settle(); await settle();
    expect(view.textContent).toContain("Dee");
    expect(view.textContent).toContain("job #12");
  });

  it("shows an empty state and a role refusal", async () => {
    const view = render(<LiveMap load={vi.fn(async () => [])} />);
    await settle();
    expect(view.textContent).toContain("No driver is sharing");
    const denied = render(<LiveMap load={vi.fn(async () => { throw new ApiError("Forbidden", 403); })} />);
    await settle();
    expect(denied.querySelector("[role=alert]")?.textContent).toContain("can't see live driver locations");
  });
});
