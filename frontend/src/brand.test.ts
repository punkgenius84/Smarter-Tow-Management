import { describe, expect, it } from "vitest";
import { BRAND } from "./brand";

describe("brand", () => {
  it("shows Big Jay's Towing and Auto", () => {
    expect(`${BRAND.lead} ${BRAND.rest}`).toBe("BIG JAY'S TOWING AND AUTO");
    expect(BRAND.label).toBe("Big Jay's Towing and Auto");
    expect(BRAND.mark).toHaveLength(2);
  });
});
