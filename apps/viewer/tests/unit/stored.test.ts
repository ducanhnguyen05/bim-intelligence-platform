import { describe, expect, it } from "vitest";
import type { StoredElement } from "../../src/api/client";
import { compareWithLocal, sameValue, storedToElementInfo } from "../../src/api/stored";
import { describeReason } from "../../src/ui/storedPanel";
import { absent, present, type ElementInfo } from "../../src/engine/ViewerEngine";

const stored: StoredElement = {
  version: "v1",
  global_id: "2JQO_WuGUb7Ug_dee0UOl7",
  step_id: 42,
  ifc_class: "IFCWALL",
  predefined_type: null,
  name: "Wall South",
  description: null,
  type_class: "IFCWALLTYPE",
  type_name: "Concrete 200",
  container_class: "IFCBUILDINGSTOREY",
  container_name: "Ground Floor",
  storey_name: "Ground Floor",
  materials: { instance: [], type: ["Concrete C30/37"] },
  psets: { Pset_WallCommon: { Reference: "W-01", LoadBearing: true } },
  type_psets: { Pset_WallCommon: { IsExternal: true, ThermalTransmittance: 0.28 } },
  qtos: { Qto_WallBaseQuantities: { Length: 10, NetVolume: 6 } },
  type_qtos: {},
  duplicate_count: 1,
  bim_object: {
    id: "uuid",
    status: "active",
    first_version: 1,
    last_seen_version: 1,
    needs_review: false,
    review_reasons: [],
  },
};

/** What the viewer reads locally for the same wall (as That Open reports it). */
function local(overrides: Partial<ElementInfo> = {}): ElementInfo {
  return {
    globalId: present("2JQO_WuGUb7Ug_dee0UOl7"),
    ifcClass: present("IFCWALL"),
    name: present("Wall South"),
    description: absent(),
    materials: ["Concrete C30/37"],
    container: present({ ifcClass: "IFCBUILDINGSTOREY", name: "Ground Floor" }),
    psets: [
      { name: "Pset_WallCommon", source: "instance", properties: [{ name: "Reference", value: "W-01" }, { name: "LoadBearing", value: "TRUE" }] },
      { name: "Pset_WallCommon", source: "type", properties: [{ name: "IsExternal", value: true }, { name: "ThermalTransmittance", value: 0.2800000001 }] },
    ],
    qtos: [{ name: "Qto_WallBaseQuantities", source: "instance", properties: [{ name: "Length", value: 10 }, { name: "NetVolume", value: "6.0" }] }],
    ...overrides,
  };
}

describe("storedToElementInfo", () => {
  it("maps stored rows to the viewer's ElementInfo, keeping type sets apart", () => {
    const info = storedToElementInfo(stored);
    expect(info.name).toEqual(present("Wall South"));
    expect(info.description).toEqual(absent());
    expect(info.psets.map((s) => [s.name, s.source])).toEqual([
      ["Pset_WallCommon", "instance"],
      ["Pset_WallCommon", "type"],
    ]);
    expect(info.materials).toEqual(["Concrete C30/37"]);
    expect(info.container).toEqual(present({ ifcClass: "IFCBUILDINGSTOREY", name: "Ground Floor" }));
  });
});

describe("compareWithLocal", () => {
  it("agrees when both readers report the same values (tolerating number/boolean formatting)", () => {
    const r = compareWithLocal(storedToElementInfo(stored), local());
    expect(r.differences).toEqual([]);
    expect(r.checked).toBe(6 + 4 + 2); // fields + pset values + qto values
  });

  it("names every differing value", () => {
    const r = compareWithLocal(
      storedToElementInfo(stored),
      local({ name: present("Wall S"), materials: [], qtos: [] }),
    );
    expect(r.differences).toEqual([
      "Name",
      "Materials",
      "Quantity Qto_WallBaseQuantities.Length",
      "Quantity Qto_WallBaseQuantities.NetVolume",
    ]);
  });

  it("skips the container when the viewer reports none (the server resolves it through aggregates)", () => {
    expect(compareWithLocal(storedToElementInfo(stored), local({ container: absent() })).differences).toEqual([]);
  });

  it("merges same-named local sets before comparing", () => {
    const split = local({
      psets: [
        { name: "Pset_WallCommon", source: "instance", properties: [{ name: "Reference", value: "W-01" }] },
        { name: "Pset_WallCommon", source: "instance", properties: [{ name: "LoadBearing", value: true }] },
        { name: "Pset_WallCommon", source: "type", properties: [{ name: "IsExternal", value: true }, { name: "ThermalTransmittance", value: 0.28 }] },
      ],
    });
    expect(compareWithLocal(storedToElementInfo(stored), split).differences).toEqual([]);
  });
});

describe("sameValue", () => {
  it.each([
    [1, "1.0", true],
    [true, "TRUE", true],
    [0.28, 0.2800001, true], // within the benchmark tolerance (1e-6)
    [0.28, 0.281, false],
    [null, undefined, true],
    ["a ", "a", true],
    ["a", "b", false],
  ])("%s vs %s -> %s", (a, b, expected) => {
    expect(sameValue(a, b)).toBe(expected);
  });
});

describe("identity review reasons", () => {
  it("explains why a stored reference needs review", () => {
    expect(describeReason({ code: "duplicate_global_id", version: 2, elements: 3 })).toBe(
      "v2: 3 elements in the file share this GlobalId",
    );
    expect(describeReason({ code: "class_changed", version: 4, from: "IFCWALL", to: "IFCSLAB" })).toBe(
      "v4: IFC class changed from IFCWALL to IFCSLAB",
    );
    expect(describeReason({ code: "something_new", version: 5 })).toBe("v5: something_new");
  });
});
