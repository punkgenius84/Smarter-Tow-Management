import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "./api";
import { LocationSharing, type GeoLike } from "./LocationSharing";
import { ageLabel, jobPins, LiveMap, tooltipContent } from "./LiveMap";
import { click, render, settle } from "./testDom";

const leaflet = vi.hoisted(() => ({ maps: [] as { container: HTMLElement; removed: boolean }[], tooltips: [] as unknown[] }));
vi.mock("leaflet", () => {
  const chain = (): Record<string, unknown> => ({ addTo: () => chain(), setView: () => chain(), bindTooltip: (content: unknown) => { leaflet.tooltips.push(content); return chain(); }, clearLayers: () => undefined, fitBounds: () => undefined, remove: () => undefined });
  const map = (container: HTMLElement) => {
    const record = { container, removed: false };
    leaflet.maps.push(record);
    const self: Record<string, unknown> = {
      setView: () => self, fitBounds: () => undefined, getContainer: () => container,
      remove: () => { record.removed = true; }
    };
    return self;
  };
  return { map, tileLayer: chain, layerGroup: chain, circleMarker: chain, default: {} };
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

describe("LiveMap after an empty spell", () => {
  it("rebuilds the map in the new container when drivers share again", async () => {
    vi.useFakeTimers({ toFake: ["setInterval", "clearInterval"] });
    leaflet.maps.length = 0;
    const point = { driver_id: "d1", display_name: "Dee", job_id: "j1", job_number: 12, job_status: "en_route", latitude: 29.1, longitude: -82.1, accuracy_m: 8, recorded_at: new Date().toISOString(), received_at: new Date().toISOString() };
    const results = [[point], [], [point]];
    const load = vi.fn(async () => results.shift() ?? [point]);
    const view = render(<LiveMap load={load} />);
    await settle(); await settle(); await settle();
    expect(leaflet.maps).toHaveLength(1);
    vi.advanceTimersByTime(20_000); await settle(); await settle();
    expect(view.textContent).toContain("No driver is sharing");
    expect(leaflet.maps[0].removed).toBe(true);
    vi.advanceTimersByTime(20_000); await settle(); await settle(); await settle();
    expect(leaflet.maps).toHaveLength(2);
    expect(leaflet.maps[1].container).toBe(view.querySelector(".live-map"));
    expect(leaflet.maps[1].container).not.toBe(leaflet.maps[0].container);
    vi.useRealTimers();
  });
});

describe("map labels", () => {
  it("puts names and addresses in as text, never as markup", async () => {
    const label = tooltipContent('<img src=x onerror="alert(1)">');
    expect(label.querySelector("img")).toBeNull();
    expect(label.textContent).toBe('<img src=x onerror="alert(1)">');

    leaflet.tooltips.length = 0;
    const name = "<b>Dee</b>";
    const point = { driver_id: "d1", display_name: name, job_id: "j1", job_number: 12, job_status: "en_route", latitude: 29.1, longitude: -82.1, accuracy_m: 8, recorded_at: new Date().toISOString(), received_at: new Date().toISOString() };
    const jobs = [{ number: 7, version: 1, source: "phone", service_type: "tow", urgency: null, pickup_notes: null, destination_notes: null, created_at: "", id: "a", status: "new", pickup_address: "<i>1 Main St</i>", pickup_lat: "29.1", pickup_lng: "-82.1", destination_address: null }];
    render(<LiveMap load={vi.fn(async () => [point])} jobs={jobs} />);
    await settle(); await settle(); await settle();
    expect(leaflet.tooltips.length).toBeGreaterThanOrEqual(2);
    for (const tip of leaflet.tooltips) {
      expect(tip).toBeInstanceOf(HTMLElement);
      expect((tip as HTMLElement).children).toHaveLength(0);
    }
    const texts = leaflet.tooltips.map(tip => (tip as HTMLElement).textContent ?? "");
    expect(texts.some(text => text.includes(name))).toBe(true);
    expect(texts.some(text => text.includes("<i>1 Main St</i>"))).toBe(true);
  });
});

describe("call pins", () => {
  const base = { number: 7, version: 1, source: "phone", service_type: "tow", urgency: null, pickup_notes: null, destination_notes: null, created_at: "" };
  it("pins open calls whose addresses were placed, and skips the rest", () => {
    const pins = jobPins([
      { ...base, id: "a", status: "dispatched", pickup_address: "1 Main St", pickup_lat: "29.187200", pickup_lng: "-82.140100", destination_address: "Yard", destination_lat: null, destination_lng: null },
      { ...base, id: "b", status: "completed", pickup_address: "2 Oak", pickup_lat: "29.1", pickup_lng: "-82.1", destination_address: null },
      { ...base, id: "c", status: "new", pickup_address: "3 Elm", destination_address: "4 Pine", destination_lat: "29.2", destination_lng: "-82.2" }
    ]);
    expect(pins.map(pin => [pin.key, pin.kind, pin.lat])).toEqual([["a:pickup", "pickup", 29.1872], ["c:destination", "destination", 29.2]]);
  });

  it("draws the map for call pins even when no driver is sharing", async () => {
    leaflet.maps.length = 0;
    const jobs = [{ ...base, id: "a", status: "new", pickup_address: "1 Main St", pickup_lat: "29.1", pickup_lng: "-82.1", destination_address: null }];
    const view = render(<LiveMap load={vi.fn(async () => [])} jobs={jobs} />);
    await settle(); await settle();
    expect(view.textContent).toContain("No driver is sharing");
    expect(view.querySelector(".live-map")).not.toBeNull();
    expect(view.textContent).toContain("Pickup");
    expect(leaflet.maps).toHaveLength(1);
  });
});
