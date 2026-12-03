import { describe, expect, it } from "vitest";
import { normalizeThatOpenItem } from "../../src/engine/thatopen-normalize";

// Minimal item in That Open's getItemsData() shape: attributes are { value, type }, relations are arrays.
const a = (value: unknown, type = "IFCLABEL") => ({ value, type });
const prop = (name: string, value: unknown, type?: string) => ({ _category: a("IFCPROPERTYSINGLEVALUE"), Name: a(name), NominalValue: a(value, type) });
const pset = (name: string, props: object[]) => ({ _category: a("IFCPROPERTYSET"), Name: a(name), HasProperties: props });

const door = {
  _category: a("IFCDOOR"),
  _guid: a("0nM3lBt$P2euNu7d1qtGuu"),
  Name: a("Door D1"),
  // Description deliberately missing
  IsDefinedBy: [
    pset("Pset_DoorCommon", [prop("Reference", "D-01"), prop("IsExternal", false, "IFCBOOLEAN")]),
    pset("Pset_DoorCommon", [prop("FireRating", "EI 30")]), // same-named second set (Revit does this)
    { _category: a("IFCELEMENTQUANTITY"), Name: a("Qto_DoorBaseQuantities"), Quantities: [{ _category: a("IFCQUANTITYAREA"), Name: a("Area"), AreaValue: a(1.89, "IFCAREAMEASURE") }] },
    // IFC2X3: the type object arrives inside IsDefinedBy (IfcRelDefinesByType)
    { _category: a("IFCDOORSTYLE"), Name: a("Single 90x210"), HasPropertySets: [pset("Pset_DoorCommon", [prop("Manufacturer", "ACME")])] },
  ],
  HasAssociations: [{ _category: a("IFCMATERIALLAYERSETUSAGE"), ForLayerSet: [{ _category: a("IFCMATERIALLAYERSET"), MaterialLayers: [
    { _category: a("IFCMATERIALLAYER"), Material: [{ _category: a("IFCMATERIAL"), Name: a("Oak") }] },
    { _category: a("IFCMATERIALLAYER"), Material: [{ _category: a("IFCMATERIAL"), Name: a("Steel") }] },
  ] }] }],
  ContainedInStructure: [{ _category: a("IFCBUILDINGSTOREY"), Name: a("Level 1") }],
};

describe("normalizeThatOpenItem", () => {
  const info = normalizeThatOpenItem(door as never);
  it("reads identity fields and marks a missing Description as absent", () => {
    expect(info.globalId).toEqual({ status: "present", value: "0nM3lBt$P2euNu7d1qtGuu" });
    expect(info.ifcClass).toEqual({ status: "present", value: "IFCDOOR" });
    expect(info.name).toEqual({ status: "present", value: "Door D1" });
    expect(info.description).toEqual({ status: "absent" });
  });
  it("keeps both same-named instance sets and tags type sets", () => {
    const inst = info.psets.filter((s) => s.source === "instance");
    expect(inst.map((s) => s.name)).toEqual(["Pset_DoorCommon", "Pset_DoorCommon"]);
    expect(inst[0].properties).toEqual([{ name: "Reference", value: "D-01", valueType: "IFCLABEL" }, { name: "IsExternal", value: false, valueType: "IFCBOOLEAN" }]);
    const type = info.psets.filter((s) => s.source === "type");
    expect(type).toHaveLength(1);
    expect(type[0].properties[0]).toMatchObject({ name: "Manufacturer", value: "ACME" });
  });
  it("reads quantities, materials through layer sets, and the container", () => {
    expect(info.qtos[0]).toMatchObject({ name: "Qto_DoorBaseQuantities", source: "instance", properties: [{ name: "Area", value: 1.89 }] });
    expect(info.materials).toEqual(["Oak", "Steel"]);
    expect(info.container).toEqual({ status: "present", value: { ifcClass: "IFCBUILDINGSTOREY", name: "Level 1" } });
  });
  it("returns empty lists and absent fields for a bare element", () => {
    const bare = normalizeThatOpenItem({ _category: a("IFCCOLUMN") } as never);
    expect(bare.psets).toEqual([]);
    expect(bare.qtos).toEqual([]);
    expect(bare.materials).toEqual([]);
    expect(bare.name).toEqual({ status: "absent" });
    expect(bare.container).toEqual({ status: "absent" });
  });
});
