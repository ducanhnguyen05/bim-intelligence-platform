import { describe, expect, it } from "vitest";
import { sizeText, snippetParts } from "../../src/api/documents";
import { documentsEn } from "../../src/i18n/documents.en";
import { documentsFi } from "../../src/i18n/documents.fi";

const M: [string, string] = ["\uE000", "\uE001"];

describe("snippetParts", () => {
  it("splits a headline into plain and highlighted parts", () => {
    expect(snippetParts("Change the \uE000filter\uE001 of \uE000AHU-01\uE001 yearly", M)).toEqual([
      { text: "Change the ", hit: false },
      { text: "filter", hit: true },
      { text: " of ", hit: false },
      { text: "AHU-01", hit: true },
      { text: " yearly", hit: false },
    ]);
  });
  it("treats an unclosed marker as a hit to the end and drops empty parts", () => {
    expect(snippetParts("\uE000start", M)).toEqual([{ text: "start", hit: true }]);
    expect(snippetParts("", M)).toEqual([]);
    expect(snippetParts("\uE000\uE001plain", M)).toEqual([{ text: "plain", hit: false }]);
  });
  it("never turns markup in the text into anything but text", () => {
    const parts = snippetParts("<img src=x onerror=alert(1)> \uE000<b>\uE001", M);
    expect(parts.map((p) => p.text).join("")).toBe("<img src=x onerror=alert(1)> <b>");
  });
});

describe("sizeText", () => {
  it("uses the largest sensible unit", () => {
    expect(sizeText(512)).toBe("512 B");
    expect(sizeText(2048)).toBe("2 kB");
    expect(sizeText(5 * 1024 * 1024 + 300_000)).toBe("5.3 MB");
    expect(sizeText(5 * 1024 ** 3)).toBe("5.00 GB");
  });
});

describe("document texts", () => {
  it("have the same placeholders in English and Finnish", () => {
    const holes = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
    for (const key of Object.keys(documentsEn) as (keyof typeof documentsEn)[]) {
      expect(holes(documentsFi[key]), key).toEqual(holes(documentsEn[key]));
    }
  });
});
