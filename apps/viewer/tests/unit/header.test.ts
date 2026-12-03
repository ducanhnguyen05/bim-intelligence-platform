import { describe, expect, it } from "vitest";
import { looksLikeIfcStep, looksLikeZip, readIfcSchema } from "../../src/ifc/header";

const enc = (s: string) => new TextEncoder().encode(s);
const header = (schema: string) => enc(`ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_SCHEMA(('${schema}'));\nENDSEC;\nDATA;\n`);

describe("IFC header helpers", () => {
  it("reads the schema identifier", () => {
    expect(readIfcSchema(header("IFC2X3"))).toBe("IFC2X3");
    expect(readIfcSchema(header("Ifc4x3_ADD2"))).toBe("IFC4X3_ADD2");
    expect(readIfcSchema(enc("ISO-10303-21;\nHEADER;\nENDSEC;"))).toBeNull();
  });
  it("recognises STEP files, tolerating leading whitespace", () => {
    expect(looksLikeIfcStep(header("IFC4"))).toBe(true);
    expect(looksLikeIfcStep(enc("\n  ISO-10303-21;"))).toBe(true);
    expect(looksLikeIfcStep(enc("<?xml version='1.0'?><ifcXML/>"))).toBe(false);
    expect(looksLikeIfcStep(new Uint8Array())).toBe(false);
  });
  it("recognises ZIP containers (.ifczip)", () => {
    expect(looksLikeZip(new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0x14]))).toBe(true);
    expect(looksLikeZip(header("IFC4"))).toBe(false);
  });
});
