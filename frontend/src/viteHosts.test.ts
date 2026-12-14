import { describe, expect, it } from "vitest";
import { allowedHostsFromEnv } from "../viteHosts";

describe("allowedHostsFromEnv", () => {
  it("keeps Vite's default when unset or blank", () => {
    expect(allowedHostsFromEnv(undefined)).toBeUndefined();
    expect(allowedHostsFromEnv("  ,  ")).toBeUndefined();
  });

  it("parses a comma-separated list", () => {
    expect(allowedHostsFromEnv(".app.github.dev, example.test")).toEqual([".app.github.dev", "example.test"]);
  });

  it("refuses allow-everything values", () => {
    expect(() => allowedHostsFromEnv("true")).toThrow(/wildcard/);
    expect(() => allowedHostsFromEnv("*")).toThrow(/wildcard/);
    expect(() => allowedHostsFromEnv(".")).toThrow(/wildcard/);
  });
});
