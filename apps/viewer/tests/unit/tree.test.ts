import { describe, expect, it } from "vitest";
import { convertThatOpenTree, type RawSpatialItem } from "../../src/engine/thatopen-normalize";
import { countElements, descendantElements, groupByClass, indexSpatial } from "../../src/ui/tree-model";

// Captured from That Open's getSpatialStructure() on tests/fixtures/demo-house.ifc (class groups alternate with items).
const raw: RawSpatialItem = {
  category: "IFCPROJECT", localId: null, children: [{ category: null, localId: 1, children: [
    { category: "IFCSITE", localId: null, children: [{ category: null, localId: 12, children: [
      { category: "IFCBUILDING", localId: null, children: [{ category: null, localId: 13, children: [
        { category: "IFCBUILDINGSTOREY", localId: null, children: [
          { category: null, localId: 14, children: [
            { category: "IFCWALL", localId: null, children: [
              { category: null, localId: 50, children: [{ category: "IFCBUILDINGELEMENTPART", localId: null, children: [{ category: null, localId: 51 }] }] },
              { category: null, localId: 80 },
            ] },
            { category: "IFCSLAB", localId: null, children: [{ category: null, localId: 188 }] },
          ] },
          { category: null, localId: 15, children: [{ category: "IFCCOLUMN", localId: null, children: [{ category: null, localId: 257 }] }] },
        ] },
      ] }] },
    ] }] },
  ] }],
};
const names: Record<number, string> = { 1: "Project", 12: "Site", 13: "Building", 14: "Ground", 15: "First" };
const info = (id: number) => ({ globalId: `g${id}`, name: names[id] ?? null });

describe("convertThatOpenTree", () => {
  const tree = convertThatOpenTree(raw, info)!;
  it("keeps the spatial hierarchy with classes, names and GlobalIds", () => {
    expect(tree).toMatchObject({ ifcClass: "IFCPROJECT", name: "Project", globalId: "g1" });
    const building = tree.children[0].children[0];
    expect(building.ifcClass).toBe("IFCBUILDING");
    expect(building.children.map((s) => [s.ifcClass, s.name])).toEqual([["IFCBUILDINGSTOREY", "Ground"], ["IFCBUILDINGSTOREY", "First"]]);
  });
  it("puts elements (and their decomposed parts) under their storey", () => {
    const [ground, first] = tree.children[0].children[0].children;
    expect(ground.elements).toEqual([
      { globalId: "g50", ifcClass: "IFCWALL" },
      { globalId: "g51", ifcClass: "IFCBUILDINGELEMENTPART" },
      { globalId: "g80", ifcClass: "IFCWALL" },
      { globalId: "g188", ifcClass: "IFCSLAB" },
    ]);
    expect(first.elements).toEqual([{ globalId: "g257", ifcClass: "IFCCOLUMN" }]);
  });
  it("returns null for an empty structure", () => {
    expect(convertThatOpenTree({ category: "IFCPROJECT", localId: null, children: [] }, info)).toBeNull();
  });
});

describe("tree-model helpers", () => {
  const tree = convertThatOpenTree(raw, info)!;
  it("indexes spatial nodes by GlobalId", () => {
    const idx = indexSpatial(tree);
    expect([...idx.keys()]).toEqual(["g1", "g12", "g13", "g14", "g15"]);
  });
  it("collects all descendant elements of a node", () => {
    const idx = indexSpatial(tree);
    expect(descendantElements(idx.get("g13")!)).toEqual(["g50", "g51", "g80", "g188", "g257"]);
    expect(descendantElements(idx.get("g15")!)).toEqual(["g257"]);
    expect(countElements(idx.get("g1")!)).toBe(5);
  });
  it("groups elements by class, sorted", () => {
    const g = groupByClass(tree.children[0].children[0].children[0].elements);
    expect(g.map(([c, items]) => [c, items.length])).toEqual([["IFCBUILDINGELEMENTPART", 1], ["IFCSLAB", 1], ["IFCWALL", 2]]);
  });
});
