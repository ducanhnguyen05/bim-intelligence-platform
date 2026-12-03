// Prints Markdown result tables from bench/results/summary.json (paste into docs/viewer-comparison.md).
// Usage: node bench/report-table.mjs
import { readFileSync } from "node:fs";

const { results, environment } = JSON.parse(readFileSync("bench/results/summary.json", "utf8"));
const manifest = JSON.parse(readFileSync("corpus/manifest.json", "utf8"));
const order = [...manifest.files].sort((a, b) => a.sizeBytes - b.sizeBytes).map((f) => f.id);
const engines = ["thatopen-default", "ifclite"];
const label = { "thatopen-default": "That Open", ifclite: "ifc-lite" };
const r = (e, f) => results[`${e}__${f}`];
const s = (ms) => (ms == null ? "–" : (ms / 1000).toFixed(1));
const pct = (x) => (x == null ? "n/a" : `${x}%`);

console.log(`Environment: ${environment.chromium} (headless, software WebGL), Node ${environment.node}, ${environment.date.slice(0, 10)}. Median of ${Math.max(...Object.values(results).map((x) => x.runs))} runs.\n`);

console.log("### Load, coverage, memory\n");
console.log("| File | Schema | MB | Load s (TO / IL) | Coverage (TO / IL) | Drawn objects (TO / IL) | JS heap MB (TO / IL) | Renderer RSS MB (TO / IL) | Egress |");
console.log("|---|---|---:|---:|---:|---:|---:|---:|---:|");
for (const f of order) {
  const [a, b] = engines.map((e) => r(e, f));
  if (!a || !b) continue;
  const m = manifest.files.find((x) => x.id === f);
  const cov = (x) => (x.coverage ? `${x.coverage.pct}%` : "n/a");
  const load = (x) => (x.loaded ? s(x.loadMsMedian) : `FAIL: ${x.error}`);
  console.log(
    `| ${f} | ${m.schema} | ${(m.sizeBytes / 1e6).toFixed(1)} | ${load(a)} / ${load(b)} | ${cov(a)} / ${cov(b)} | ${a.elementCount} / ${b.elementCount} | ${a.jsHeapMbMedian} / ${b.jsHeapMbMedian} | ${a.rendererRssMbMedian} / ${b.rendererRssMbMedian} | ${a.foreignRequests + b.foreignRequests} |`,
  );
}

console.log("\n### Property agreement with IfcOpenShell (50 sampled elements per file)\n");
const fields = [
  ["GlobalId lookup", (c) => c.globalIdLookup],
  ["Highlight", (c) => c.highlightOk],
  ["Class", (c) => c.ifcClass],
  ["Name", (c) => c.name],
  ["Description", (c) => c.description],
  ["Container", (c) => c.container],
  ["Materials", (c) => c.materials],
];
const sets = [
  ["Instance psets", "psetsInstance"],
  ["Type psets", "psetsType"],
  ["Instance qtos", "qtosInstance"],
  ["Type qtos", "qtosType"],
];
for (const e of engines) {
  const files = order.filter((f) => r(e, f)?.correctness);
  console.log(`**${label[e]}**\n`);
  console.log(`| Field | ${files.join(" | ")} |`);
  console.log(`|---|${files.map(() => "---:").join("|")}|`);
  for (const [name, get] of fields) console.log(`| ${name} | ${files.map((f) => pct(get(r(e, f).correctness))).join(" | ")} |`);
  for (const [name, k] of sets) {
    console.log(
      `| ${name} | ${files
        .map((f) => {
          const c = r(e, f).correctness[k];
          return c.expected ? `${c.pct}% (${c.found}/${c.expected})` : "none in sample";
        })
        .join(" | ")} |`,
    );
  }
  console.log("");
}

const lat = JSON.parse(readFileSync("bench/results/lookup-latency.json", "utf8")).results;
console.log("### Click path: GlobalId → panel data, and highlight (ms, median of 50; render loop paused)\n");
console.log("| File | Panel data TO / IL (max) | Highlight TO / IL |");
console.log("|---|---:|---:|");
for (const f of order) {
  const [a, b] = ["thatopen", "ifclite"].map((e) => lat.find((x) => x.file === f && x.engine === e));
  if (a && b) console.log(`| ${f} | ${a.infoMsMedian} / ${b.infoMsMedian} (${a.infoMsMax} / ${b.infoMsMax}) | ${a.selectMsMedian} / ${b.selectMsMedian} |`);
}

const dc = JSON.parse(readFileSync("bench/results/drawcalls.json", "utf8")).results;
console.log("\n### Rendering cost per frame after load (three.js renderer.info)\n");
console.log("| File | Draw calls TO / IL | Triangles TO / IL | Main-thread ms/frame TO / IL |");
console.log("|---|---:|---:|---:|");
for (const f of order) {
  const [a, b] = ["thatopen", "ifclite"].map((e) => dc.find((x) => x.file === f && x.engine === e));
  if (a && b) console.log(`| ${f} | ${a.calls} / ${b.calls} | ${a.triangles.toLocaleString("en")} / ${b.triangles.toLocaleString("en")} | ${a.mainThreadMsPerFrame} / ${b.mainThreadMsPerFrame} |`);
}
