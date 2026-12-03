// Unit tests for the comparison helpers. Run from the repo root: node --test bench/compare.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { compareSets, sameValue, compareElement } from "./compare.mjs";

test("sameValue: numeric tolerance, numeric strings, booleans, nulls", () => {
  assert.ok(sameValue(15, 15.0));
  assert.ok(sameValue(0.1 + 0.2, 0.3));
  assert.ok(sameValue("2.5", 2.5));
  assert.ok(sameValue(true, "TRUE"));
  assert.ok(sameValue(null, undefined));
  assert.ok(!sameValue(null, 0));
  assert.ok(!sameValue("Level 1", "Level 2"));
});

test("compareSets merges viewer sets that share a name (as IfcOpenShell get_psets does)", () => {
  const ref = { Constraints: { Level: "Level: Ground Floor", Offset: 0 } };
  const viewer = [
    { name: "Constraints", source: "instance", properties: [{ name: "Level", value: "Level: Ground Floor" }] },
    { name: "Constraints", source: "instance", properties: [{ name: "Offset", value: 0 }] },
  ];
  assert.deepEqual(compareSets(ref, viewer), { expected: 2, found: 2 });
});

test("compareSets counts missing sets and wrong values as not found", () => {
  const ref = { A: { x: 1, y: "a" }, B: { z: 2 } };
  const viewer = [{ name: "A", source: "instance", properties: [{ name: "x", value: 1 }, { name: "y", value: "b" }] }];
  assert.deepEqual(compareSets(ref, viewer), { expected: 3, found: 1 });
});

test("compareElement treats absent fields as null, never as a match for a present value", () => {
  const ref = {
    globalId: "g1", ifcClass: "IFCWALL", name: "W", description: "d",
    container_direct: { ifcClass: "IFCBUILDINGSTOREY", name: "L1" },
    materials_instance: ["Brick"], materials_type: [],
    psets_instance: {}, psets_type: {}, qtos_instance: {}, qtos_type: {},
  };
  const info = {
    globalId: { status: "present", value: "g1" },
    ifcClass: { status: "present", value: "IfcWall" },
    name: { status: "present", value: "W" },
    description: { status: "absent" },
    container: { status: "absent" },
    materials: ["Brick"], psets: [], qtos: [],
  };
  const r = compareElement(ref, info);
  assert.equal(r.ifcClass, true);
  assert.equal(r.description, false);
  assert.equal(r.container, false);
  assert.equal(r.materials, true);
  assert.equal(compareElement(ref, null).found, false);
});
