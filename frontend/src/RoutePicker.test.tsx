import { describe, expect, it, vi } from "vitest";
import { ApiError, type RouteOptions, type RouteStatus } from "./api";
import { RoutePicker, type RoutesApi } from "./RoutePicker";
import { click, render, settle } from "./testDom";

const status = (extra: Partial<RouteStatus> = {}): RouteStatus => ({
  job_id: "j1", routing_available: true, provider_label: "OpenRouteService", quoted_miles: "12.0",
  routed_miles: null, routed_by: null, needs_approval: false, ...extra
});

const options: RouteOptions = {
  provider_label: "OpenRouteService", quoted_miles: "12.0",
  options: [
    { token: "t1", miles: "12.1", minutes: 22, summary: "SR-200", differs_from_quote: false },
    { token: "t2", miles: "15.4", minutes: 75, summary: "I-75", differs_from_quote: true }
  ]
};

function fakeApi(over: Partial<RoutesApi> = {}): RoutesApi {
  return {
    status: vi.fn().mockResolvedValue(status()),
    lookup: vi.fn().mockResolvedValue(options),
    choose: vi.fn().mockResolvedValue(status({ routed_miles: "15.4", routed_by: "OpenRouteService: I-75", needs_approval: true })),
    ...over
  };
}

const button = (root: HTMLElement, text: string) =>
  [...root.querySelectorAll("button")].find(item => item.textContent?.includes(text)) as HTMLButtonElement | undefined;
const useButtons = (root: HTMLElement) => [...root.querySelectorAll("button")].filter(item => item.textContent === "Use this route");

describe("RoutePicker", () => {
  it("stays hidden when routing is off and nothing is recorded", async () => {
    const root = render(<RoutePicker jobId="j1" mode="estimate" api={fakeApi({ status: vi.fn().mockResolvedValue(status({ routing_available: false })) })} />);
    await settle();
    expect(root.querySelector(".route-picker")).toBeNull();
  });

  it("fills the estimate from a picked route without recording anything", async () => {
    const api = fakeApi();
    const onPick = vi.fn();
    const root = render(<RoutePicker jobId="j1" mode="estimate" api={api} onPick={onPick} />);
    await settle();
    click(button(root, "Get route miles")!);
    await settle();
    expect(root.textContent).toContain("15.4 mi");
    expect(root.textContent).toContain("1 h 15 min");
    click(useButtons(root)[0]);
    await settle();
    expect(onPick).toHaveBeenCalledWith(options.options[0], "OpenRouteService");
    expect(api.choose).not.toHaveBeenCalled();
  });

  it("records a route only after confirming, then flags a difference for dispatch", async () => {
    const api = fakeApi();
    const root = render(<RoutePicker jobId="j1" mode="record" api={api} />);
    await settle();
    click(button(root, "Choose the route")!);
    await settle();
    click(useButtons(root)[1]);
    await settle();
    expect(api.choose).not.toHaveBeenCalled();
    expect(root.textContent).toContain("differs from the quote");
    click(button(root, "Yes, record this route")!);
    await settle();
    expect(api.choose).toHaveBeenCalledWith("j1", "t2");
    expect(root.textContent).toContain("Route recorded: 15.4 mi");
    expect(root.textContent).toContain("Routing estimate");
  });

  it("tells the driver that dispatch checks the difference", async () => {
    const api = fakeApi({ status: vi.fn().mockResolvedValue(status({ routed_miles: "15.4", needs_approval: true })) });
    const root = render(<RoutePicker jobId="j1" mode="record" api={api} forDriver />);
    await settle();
    expect(root.textContent).toContain("Dispatch will check the difference");
    expect(button(root, "Choose the route")).toBeUndefined();
  });

  it("explains a lookup limit in plain words", async () => {
    const api = fakeApi({ lookup: vi.fn().mockRejectedValue(new ApiError("rate limited", 429)) });
    const root = render(<RoutePicker jobId="j1" mode="estimate" api={api} />);
    await settle();
    click(button(root, "Get route miles")!);
    await settle();
    expect(root.textContent).toContain("Too many route lookups");
  });
});
