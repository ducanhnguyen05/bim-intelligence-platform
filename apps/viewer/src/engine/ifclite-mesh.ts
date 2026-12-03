/*
 * This Source Code Form is subject to the terms of the Mozilla Public License, v. 2.0.
 * If a copy of the MPL was not distributed with this file, You can obtain one at
 * https://mozilla.org/MPL/2.0/.
 *
 * Adapted from the `create-ifc-lite` three.js template (MPL-2.0, LTplus AG / IFC-Lite).
 */
import * as THREE from "three";
import type { MeshData } from "@ifc-lite/geometry";

/** Converts one ifc-lite MeshData into a three.js Mesh (positions are relative to mesh.origin). */
export function meshDataToThree(mesh: MeshData): THREE.Mesh {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute("position", new THREE.BufferAttribute(mesh.positions, 3));
  geometry.setAttribute("normal", new THREE.BufferAttribute(mesh.normals, 3));
  geometry.setIndex(new THREE.BufferAttribute(mesh.indices, 1));
  const [r, g, b, a] = mesh.color;
  const material = new THREE.MeshStandardMaterial({
    color: new THREE.Color(r, g, b),
    transparent: a < 1,
    opacity: a,
    // IFC triangle winding is not reliably outward.
    side: THREE.DoubleSide,
    depthWrite: a >= 1,
  });
  const m = new THREE.Mesh(geometry, material);
  if (mesh.origin) m.position.fromArray(mesh.origin);
  m.userData.expressId = mesh.expressId;
  return m;
}
