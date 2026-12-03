import { describe, expect, it } from "vitest";
import { isRenderable } from "../../src/engine/renderable";

describe("isRenderable", () => {
  it("draws physical elements, spaces and sites", () => {
    for (const t of ["IFCWALL", "IfcWallStandardCase", "IFCDOOR", "IFCSPACE", "IFCSITE", "IFCMEMBER"]) expect(isRenderable(t)).toBe(true);
  });
  it("skips openings and type templates", () => {
    for (const t of ["IFCOPENINGELEMENT", "IfcOpeningStandardCase", "IFCWALLTYPE", "IfcDoorStyle", "IFCSPACETYPE"]) expect(isRenderable(t)).toBe(false);
  });
  it("draws when the type is unknown (never silently drops geometry)", () => {
    expect(isRenderable(undefined)).toBe(true);
  });
});
