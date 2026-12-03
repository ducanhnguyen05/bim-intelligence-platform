import { describe, expect, it } from "vitest";
import { formatValue } from "../../src/ui/propertyPanel";

describe("formatValue", () => {
  it("shows values as stored, without inventing anything", () => {
    expect(formatValue(null)).toBe("—");
    expect(formatValue(true)).toBe("True");
    expect(formatValue(false)).toBe("False");
    expect(formatValue(3)).toBe("3");
    expect(formatValue(0.1 + 0.2)).toBe("0.3");
    expect(formatValue("REI 60")).toBe("REI 60");
  });
});
