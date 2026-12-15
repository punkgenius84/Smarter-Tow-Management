import { describe, expect, it } from "vitest";
import { needsTowAuthority, TOW_AUTHORITIES, towAuthorityField } from "./towAuthority";

describe("tow authority", () => {
  it("matches the server's four values", () => {
    expect(TOW_AUTHORITIES.map(([value]) => value)).toEqual(["consent", "private_property_nonconsent", "law_enforcement", "rotation"]);
  });
  it("is needed only for services that move a vehicle", () => {
    expect(needsTowAuthority("tow")).toBe(true);
    expect(needsTowAuthority("transport")).toBe(true);
    expect(needsTowAuthority("accident_recovery")).toBe(true);
    expect(needsTowAuthority("jump_start")).toBe(false);
    expect(needsTowAuthority("lockout")).toBe(false);
  });
  it("sends the field for a tow and drops it otherwise", () => {
    expect(towAuthorityField("tow", "consent")).toEqual({ tow_authority: "consent" });
    expect(towAuthorityField("tow", "")).toEqual({});
    expect(towAuthorityField("tow", "made_up")).toEqual({});
    expect(towAuthorityField("lockout", "consent")).toEqual({});
  });
});
