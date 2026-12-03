// Click-path latency per engine: GlobalId -> property-panel data (getElementInfo) and highlight (select),
// measured with the render loop paused.
//
// Why paused: on a VM with software WebGL (SwiftShader) one frame takes ~250 ms on large models, and every
// asynchronous worker round trip (That Open) waits for a frame. Measured on schependomlaan: getElementInfo
// 900 ms with rendering on vs 3 ms paused. Pausing isolates the engine's own cost; on a real GPU, add up to
// one frame (~16 ms) per worker round trip for That Open.
//
// Usage: node bench/lookup-latency.mjs [--files a,b]  -> bench/results/lookup-latency.json
import { chromium } from "../apps/viewer/node_modules/@playwright/test/index.mjs";
import { readFileSync, readdirSync, writeFileSync, existsSync } from "node:fs";

const BASE = process.env.BASE_URL ?? "http://127.0.0.1:5175";
const i = process.argv.indexOf("--files");
const files = i > 0 ? process.argv[i + 1].split(",") : readdirSync("tools/reference/out").map((f) => f.replace(/\.json$/, ""));
const median = (xs) => [...xs].sort((a, b) => a - b)[Math.floor((xs.length - 1) / 2)];
const out = [];
const b = await chromium.launch({ args: ["--enable-unsafe-swiftshader"] });
for (const file of files) {
  const refPath = `tools/reference/out/${file}.json`;
  if (!existsSync(refPath)) continue;
  const gids = JSON.parse(readFileSync(refPath, "utf8")).sample.map((x) => x.globalId);
  for (const engine of ["thatopen", "ifclite"]) {
    const p = await b.newPage({ viewport: { width: 1280, height: 800 } });
    await p.goto(`${BASE}/?engine=${engine}`);
    await p.waitForFunction(() => window.__bim1?.ready);
    await p.setInputFiles("#file-input", `corpus/files/${file}.ifc`);
    await p.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError, null, { timeout: 600000 });
    const t = await p.evaluate(async (gids) => {
      const e = window.__bim1.engine;
      // That Open: stop its render loop. ifc-lite: its calls are synchronous, so frames cannot delay them.
      if (e.world) e.world.renderer.enabled = false;
      await new Promise((r) => setTimeout(r, 500));
      const info = [], sel = [];
      for (const g of gids) {
        let t0 = performance.now();
        await e.getElementInfo(g);
        info.push(performance.now() - t0);
        t0 = performance.now();
        await e.select([g]);
        sel.push(performance.now() - t0);
      }
      return { info, sel };
    }, gids);
    const row = { file, engine, n: gids.length, infoMsMedian: +median(t.info).toFixed(1), infoMsMax: +Math.max(...t.info).toFixed(1), selectMsMedian: +median(t.sel).toFixed(1) };
    out.push(row);
    console.log(JSON.stringify(row));
    await p.close();
  }
}
writeFileSync("bench/results/lookup-latency.json", JSON.stringify({ date: new Date().toISOString(), note: "render loop paused; see header comment", results: out }, null, 1));
await b.close();
