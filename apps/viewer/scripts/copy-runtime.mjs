// Copies the runtime binaries the viewer needs (web-ifc WASM + Fragments worker)
// from node_modules into public/, so the app never fetches them from a CDN.
// Also copies the synthetic demo model (tests/fixtures/demo-house.ifc) to public/samples/.
// That Open's IfcLoader would otherwise download WASM from unpkg.com at runtime
// (IfcLoader.autoSetWasm), which breaks offline use and leaks usage to a third party.
import { copyFileSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const nm = join(root, "node_modules");

const files = [
  // Single-threaded build only: the page is not cross-origin isolated (see vite.config.ts).
  ["web-ifc/web-ifc.wasm", "public/wasm/web-ifc.wasm"],
  ["@thatopen/fragments/dist/Worker/worker.mjs", "public/worker/fragments-worker.mjs"],
];
const local = [["tests/fixtures/demo-house.ifc", "public/samples/demo-house.ifc"]];

for (const [from, to] of files) {
  const dest = join(root, to);
  mkdirSync(dirname(dest), { recursive: true });
  copyFileSync(join(nm, from), dest);
  console.log(`copied ${from} -> ${to}`);
}
for (const [from, to] of local) {
  const dest = join(root, to);
  mkdirSync(dirname(dest), { recursive: true });
  copyFileSync(join(root, from), dest);
  console.log(`copied ${from} -> ${to}`);
}
