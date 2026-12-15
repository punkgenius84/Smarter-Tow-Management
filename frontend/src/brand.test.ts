import { describe, expect, it } from "vitest";
import { brandParts, PRODUCT_NAME } from "./brand";

describe("brandParts", () => {
  it("shows the company's own name", () => {
    expect(brandParts("Big Jay's Towing and Auto")).toEqual({ mark: "BJ", lead: "BIG JAY'S", rest: "TOWING AND AUTO", label: "Big Jay's Towing and Auto" });
    expect(brandParts("Demo Towing")).toEqual({ mark: "DE", lead: "DEMO", rest: "TOWING", label: "Demo Towing" });
    expect(brandParts("  Acme   Recovery ")).toMatchObject({ lead: "ACME", rest: "RECOVERY", label: "Acme Recovery" });
    expect(brandParts("Smith Brothers")).toMatchObject({ mark: "SM", lead: "SMITH", rest: "BROTHERS" });
    expect(brandParts("Zed")).toMatchObject({ mark: "ZE", lead: "ZED", rest: "" });
  });
  it("falls back to the product name before sign-in", () => {
    expect(brandParts(null).label).toBe(PRODUCT_NAME);
    expect(brandParts("").mark).toBe("SM");
  });
});
