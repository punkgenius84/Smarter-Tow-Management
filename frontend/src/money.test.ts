import { describe, expect, it } from "vitest";
import { formatMoney } from "./money";

describe("formatMoney", () => {
  it.each([
    [0, "$0.00"],
    [5, "$0.05"],
    [99, "$0.99"],
    [100, "$1.00"],
    [12345, "$123.45"],
    [123456789, "$1,234,567.89"],
    [-2550, "-$25.50"]
  ])("formats %i minor units as %s", (minor, expected) => {
    expect(formatMoney(minor, "USD")).toBe(expected);
  });

  it("is exact where binary floating point is not", () => {
    // Built from integer digits, so values beyond float-safe cents stay exact.
    expect(formatMoney(1005, "USD")).toBe("$10.05");
    expect(formatMoney(Number.MAX_SAFE_INTEGER, "USD")).toBe("$90,071,992,547,409.91");
  });

  it("respects currencies with other minor-unit sizes", () => {
    expect(formatMoney(1234, "JPY")).toBe("¥1,234");
    expect(formatMoney(12345, "KWD").replace(/\s/g, " ")).toBe("KWD 12.345");
  });

  it("refuses non-integer or unsafe amounts", () => {
    expect(() => formatMoney(10.5, "USD")).toThrow(RangeError);
    expect(() => formatMoney(Number.MAX_SAFE_INTEGER + 2, "USD")).toThrow(RangeError);
  });
});
