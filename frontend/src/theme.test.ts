import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

// Colors live only in theme.css, so the owner's scheme is a one-file change.
const css = (name: string) => readFileSync(`${__dirname}/${name}`, "utf8");
const COLOR = /#[0-9a-f]{3,8}\b|rgba?\(|hsla?\(|(?<![-\w])(?:white|black)(?![-\w])/gi;

describe("theme", () => {
  it("keeps every color out of styles.css", () => {
    expect(css("styles.css").match(COLOR)).toBeNull();
  });

  it("defines every color name that styles.css uses", () => {
    const defined = new Set([...css("theme.css").matchAll(/(--[a-z-]+)\s*:/g)].map(m => m[1]));
    const used = new Set([...css("styles.css").matchAll(/var\((--[a-z-]+)\)/g)].map(m => m[1]));
    expect([...used].filter(name => !defined.has(name))).toEqual([]);
  });
});
