import { describe, expect, it } from "vitest";
import { inCallTab } from "./callTabs";

describe("call list tabs", () => {
  it("keeps finished calls off the current tab and current calls off the finished tab", () => {
    for (const status of ["completed", "cancelled", "unable_to_service"]) {
      expect(inCallTab({ status }, "active")).toBe(false);
      expect(inCallTab({ status }, "completed")).toBe(true);
    }
    for (const status of ["new", "quoted", "dispatched", "en_route", "on_scene", "on_hold"]) {
      expect(inCallTab({ status }, "active")).toBe(true);
      expect(inCallTab({ status }, "completed")).toBe(false);
    }
    expect(inCallTab({ status: "completed" }, "all")).toBe(true);
  });
});
