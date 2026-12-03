// Recomputes correctness in bench/results/summary.json from saved raw results
// (bench/results/raw/*.json + tools/reference/out/*.json) without re-running browsers.
// Usage: node bench/rescore.mjs
import { readFileSync, writeFileSync, readdirSync, existsSync } from "node:fs";
import { compareElement, summarize } from "./compare.mjs";

const median = (xs) => {
  const s = xs.filter((x) => typeof x === "number").sort((a, b) => a - b);
  return s.length ? s[Math.floor((s.length - 1) / 2)] : null;
};
const summary = JSON.parse(readFileSync("bench/results/summary.json", "utf8"));
for (const f of readdirSync("bench/results/raw").filter((f) => f.includes("__") && f.endsWith(".json"))) {
  const raw = JSON.parse(readFileSync(`bench/results/raw/${f}`, "utf8"));
  const { result, detail } = raw;
  const refPath = `tools/reference/out/${result.file}.json`;
  if (!detail || !existsSync(refPath)) continue;
  const ref = JSON.parse(readFileSync(refPath, "utf8"));
  const byGid = new Map(detail.map((d) => [d.globalId, d]));
  const rows = ref.sample.map((e) => {
    const d = byGid.get(e.globalId);
    return { ...compareElement(e, d?.info ?? null), highlightOk: !!d?.highlightOk };
  });
  result.correctness = {
    ...summarize(rows),
    highlightOk: +((100 * rows.filter((r) => r.highlightOk).length) / rows.length).toFixed(1),
    infoMsMedian: Math.round(median(detail.map((d) => d.ms))),
  };
  raw.rows = rows;
  writeFileSync(`bench/results/raw/${f}`, JSON.stringify(raw, null, 1));
  const key = `${result.engine}__${result.file}`;
  if (summary.results[key]) summary.results[key].correctness = result.correctness;
  const c = result.correctness;
  console.log(`${key.padEnd(45)} psetI=${c.psetsInstance.pct}% psetT=${c.psetsType.pct}% qtoI=${c.qtosInstance.pct}% qtoT=${c.qtosType.pct}% mat=${c.materials}% cont=${c.container}%`);
}
writeFileSync("bench/results/summary.json", JSON.stringify(summary, null, 1));
