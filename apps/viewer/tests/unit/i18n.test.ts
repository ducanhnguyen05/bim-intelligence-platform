import { describe, expect, it } from "vitest";
import { en } from "../../src/i18n/en";
import { fi } from "../../src/i18n/fi";
import { lang, onLangChange, setLang, t, tv } from "../../src/i18n";

describe("i18n", () => {
  it("has a Finnish text for every English key, and no extra ones", () => {
    expect(Object.keys(fi).sort()).toEqual(Object.keys(en).sort());
    for (const [k, v] of Object.entries(fi)) expect(v.trim(), k).not.toBe("");
  });

  it("keeps the same placeholders in both languages", () => {
    const names = (s: string) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
    for (const k of Object.keys(en) as (keyof typeof en)[]) expect(names(fi[k]), k).toEqual(names(en[k]));
  });

  it("defaults to English, switches, notifies and fills placeholders", () => {
    expect(lang()).toBe("en");
    expect(t("va.legend", { n: 3 })).toBe("AI highlight · 3 elements");
    const seen: string[] = [];
    const off = onLangChange((l) => seen.push(l));
    setLang("fi");
    expect(t("va.legend", { n: 3 })).toBe("Tekoälyn korostus · 3 elementtiä");
    expect(t("tab.model")).toBe("3D-malli");
    setLang("en");
    off();
    expect(seen).toEqual(["fi", "en"]);
  });

  it("translates known values and leaves unknown ones as they are", () => {
    expect(tv("status.", "blocked")).toBe("Blocked");
    expect(tv("status.", "IFCDOOR")).toBe("IFCDOOR"); // identifiers are never translated
    expect(tv("status.", null)).toBe("—");
  });
});
