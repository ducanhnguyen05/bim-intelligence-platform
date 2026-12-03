// Draw calls + triangles per frame after load (three.js renderer.info): a GPU-independent proxy for
// interaction cost on large models. Reads private engine fields, so benchmark use only.
// Usage: node bench/drawcalls.mjs <corpus-id> [...]   (BASE_URL defaults to the preview server, :5175)
import { chromium } from "../apps/viewer/node_modules/@playwright/test/index.mjs";
import { writeFileSync } from "node:fs";

const BASE = process.env.BASE_URL ?? "http://127.0.0.1:5175";
const out = [];
const b = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
for (const file of process.argv.slice(2)) {
  for (const engine of ["thatopen", "ifclite"]) {
    const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
    await p.goto(`${BASE}/?engine=${engine}`);
    await p.waitForFunction(() => window.__bim1?.ready);
    await p.setInputFiles("#file-input", `corpus/files/${file}.ifc`);
    await p.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError, null, { timeout: 300000 });
    await p.waitForTimeout(3000); // let That Open's LOD/culling settle
    const info = await p.evaluate(() => {
      const e = window.__bim1.engine;
      const r = e.world ? e.world.renderer.three : e.renderer;
      const scene = e.world ? e.world.scene.three : e.scene;
      const cam = e.world ? e.world.camera.three : e.camera;
      r.info.autoReset = false;
      r.info.reset();
      const t0 = performance.now();
      for (let i = 0; i < 5; i++) r.render(scene, cam);
      // CPU (main-thread) time to submit a frame; GPU work is asynchronous and not included.
      const mainThreadMsPerFrame = Math.round((performance.now() - t0) / 5);
      return { calls: r.info.render.calls / 5, triangles: r.info.render.triangles / 5, mainThreadMsPerFrame };
    });
    out.push({ file, engine, ...info });
    console.log(file, engine, JSON.stringify(info));
    await p.close();
  }
}
writeFileSync("bench/results/drawcalls.json", JSON.stringify({ date: new Date().toISOString(), results: out }, null, 1));
await b.close();
