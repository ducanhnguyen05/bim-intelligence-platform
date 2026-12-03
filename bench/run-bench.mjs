// Viewer benchmark: engines x corpus files, measured in Chromium (Playwright).
//
// Usage: node bench/run-bench.mjs [--engines thatopen-default,thatopen-all] [--files a,b] [--runs 3]
//        BASE_URL defaults to http://127.0.0.1:5174 (run `npm run build && npm run preview` for final numbers)
//
// Output: bench/results/raw/<engine>__<file>.json (per-element details, gitignored)
//         bench/results/summary.json (aggregate numbers only, committed)
import { chromium } from "../apps/viewer/node_modules/@playwright/test/index.mjs";
import { readFileSync, writeFileSync, mkdirSync, readdirSync, existsSync } from "node:fs";
import { execSync } from "node:child_process";
import { compareElement, summarize } from "./compare.mjs";

const arg = (k, d) => {
  const i = process.argv.indexOf(`--${k}`);
  return i > 0 ? process.argv[i + 1] : d;
};
const BASE = process.env.BASE_URL ?? "http://127.0.0.1:5174";
const ENGINES = {
  "thatopen-default": "engine=thatopen&props=default",
  "thatopen-all": "engine=thatopen&props=all",
  ifclite: "engine=ifclite",
};
const engines = arg("engines", "thatopen-default,thatopen-all").split(",");
const files = arg("files", readdirSync("corpus/files").filter((f) => f.endsWith(".ifc")).map((f) => f.replace(/\.ifc$/, "")).join(",")).split(",");
const runs = Number(arg("runs", "3"));
const TIMEOUT = Number(arg("timeout", "600000"));
mkdirSync("bench/results/raw", { recursive: true });

/** Resident memory (MB) of Chromium renderer + GPU processes (approximate). */
function chromeRssMb(browserPid) {
  try {
    const out = execSync(`ps -eo pid,ppid,rss,args --no-headers`, { encoding: "utf8" });
    const procs = out.trim().split("\n").map((l) => {
      const m = l.trim().match(/^(\d+)\s+(\d+)\s+(\d+)\s+(.*)$/);
      return m && { pid: +m[1], ppid: +m[2], rss: +m[3], args: m[4] };
    }).filter(Boolean);
    const kids = new Set([browserPid]);
    let grew = true;
    while (grew) {
      grew = false;
      for (const p of procs) if (kids.has(p.ppid) && !kids.has(p.pid)) { kids.add(p.pid); grew = true; }
    }
    const pick = (type) => procs.filter((p) => kids.has(p.pid) && p.args.includes(`--type=${type}`)).reduce((s, p) => s + p.rss, 0) / 1024;
    return { renderer: Math.round(pick("renderer")), gpu: Math.round(pick("gpu-process")) };
  } catch {
    return null;
  }
}

const median = (xs) => {
  const s = xs.filter((x) => typeof x === "number").sort((a, b) => a - b);
  return s.length ? s[Math.floor((s.length - 1) / 2)] : null;
};

const summary = existsSync("bench/results/summary.json") ? JSON.parse(readFileSync("bench/results/summary.json", "utf8")) : { results: {} };
const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--js-flags=--expose-gc"] });
// Playwright's Browser has no process handle; walk the process tree from this Node process.
const browserPid = process.pid;
summary.environment = {
  date: new Date().toISOString(),
  chromium: browser.version(),
  node: process.version,
  baseUrl: BASE,
  note: "Headless Chromium on a Linux VM (128 cores; WebGL in software via SwiftShader). Memory = approximate.",
};

for (const engine of engines) {
  for (const file of files) {
    const refPath = `tools/reference/out/${file}.json`;
    const ref = existsSync(refPath) ? JSON.parse(readFileSync(refPath, "utf8")) : null;
    const loads = [];
    let detail = null;
    let coverage = null;
    for (let run = 0; run < runs; run++) {
      const ctx = await browser.newContext({ viewport: { width: 1280, height: 800 } });
      const page = await ctx.newPage();
      const foreign = [];
      page.on("request", (r) => {
        const u = r.url();
        if (!u.startsWith(BASE) && !u.startsWith("blob:") && !u.startsWith("data:")) foreign.push(u);
      });
      const errors = [];
      page.on("pageerror", (e) => errors.push(e.message.slice(0, 200)));
      const cdp = await ctx.newCDPSession(page);
      await cdp.send("Performance.enable");
      try {
        await page.goto(`${BASE}/?${ENGINES[engine]}`);
        await page.waitForFunction(() => window.__bim1?.ready, null, { timeout: 60000 });
        await page.setInputFiles("#file-input", `corpus/files/${file}.ifc`);
        await page.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError, null, { timeout: TIMEOUT });
        const r = await page.evaluate(() => ({ load: window.__bim1.lastLoad ?? null, error: window.__bim1.lastError ?? null }));
        const metrics = Object.fromEntries((await cdp.send("Performance.getMetrics")).metrics.map((m) => [m.name, m.value]));
        const rss = chromeRssMb(browserPid);
        loads.push({ ...r.load, error: r.error, jsHeapMb: Math.round((metrics.JSHeapUsedSize ?? 0) / 1e6), rss, foreign: foreign.length, pageErrors: errors.length });

        // Correctness is deterministic: measure once (first successful run).
        if (run === 0 && r.load && ref) {
          // Coverage: which reference elements (IfcElement with Representation) the engine draws.
          const drawn = new Set(await page.evaluate(() => window.__bim1.engine.listGlobalIds()));
          const refIds = ref.element_globalids_with_body ?? ref.element_globalids ?? [];
          const hit = refIds.filter((g) => drawn.has(g)).length;
          coverage = {
            reference: refIds.length,
            drawnOfReference: hit,
            pct: refIds.length ? +((100 * hit) / refIds.length).toFixed(1) : null,
            drawnNotInReference: drawn.size - hit, // spaces, site, annotations ... (not an error by itself)
          };
          detail = await page.evaluate(async (sample) => {
            const out = [];
            for (const e of sample) {
              const t0 = performance.now();
              let info = null, highlightOk = false, err = null;
              try {
                info = await window.__bim1.engine.getElementInfo(e.globalId);
                await window.__bim1.engine.select([e.globalId]);
                highlightOk = true;
              } catch (x) {
                err = String(x?.message ?? x).slice(0, 200);
              }
              out.push({ globalId: e.globalId, info, highlightOk, ms: performance.now() - t0, err });
            }
            return out;
          }, ref.sample);
        }
      } catch (e) {
        loads.push({ error: `harness: ${String(e.message).slice(0, 200)}`, foreign: foreign.length });
      } finally {
        await ctx.close();
      }
      if (loads.at(-1)?.error) break; // don't repeat a failing file
    }

    const ok = loads.filter((l) => !l.error);
    let correctness = null, rows = [];
    if (detail && ref) {
      rows = ref.sample.map((e, i) => ({ ...compareElement(e, detail[i].info), highlightOk: detail[i].highlightOk }));
      correctness = {
        ...summarize(rows),
        highlightOk: +((100 * rows.filter((r) => r.highlightOk).length) / rows.length).toFixed(1),
        infoMsMedian: Math.round(median(detail.map((d) => d.ms))),
      };
    }
    const result = {
      engine,
      file,
      schema: ref?.schema_header ?? null,
      sizeMb: ref ? +(ref.size_bytes / 1e6).toFixed(1) : null,
      referenceElements: ref?.elements_with_geometry ?? null,
      loaded: ok.length > 0,
      error: loads.find((l) => l.error)?.error ?? null,
      runs: loads.length,
      loadMsMedian: Math.round(median(ok.map((l) => l.loadMs))),
      elementCount: ok[0]?.elementCount ?? null,
      jsHeapMbMedian: median(ok.map((l) => l.jsHeapMb)),
      rendererRssMbMedian: median(ok.map((l) => l.rss?.renderer)),
      gpuRssMbMedian: median(ok.map((l) => l.rss?.gpu)),
      foreignRequests: Math.max(0, ...loads.map((l) => l.foreign ?? 0)),
      pageErrors: Math.max(0, ...loads.map((l) => l.pageErrors ?? 0)),
      coverage,
      correctness,
    };
    summary.results[`${engine}__${file}`] = result;
    writeFileSync(`bench/results/raw/${engine}__${file}.json`, JSON.stringify({ result, loads, rows, detail, coverage }, null, 1));
    writeFileSync("bench/results/summary.json", JSON.stringify(summary, null, 1));
    console.log(
      `${engine.padEnd(17)} ${file.padEnd(27)} ${result.loaded ? "OK " : "ERR"} ${String(result.loadMsMedian).padStart(7)} ms  els=${result.elementCount} cov=${coverage?.pct}%  heap=${result.jsHeapMbMedian}MB rss=${result.rendererRssMbMedian}MB` +
        (correctness ? `  class=${correctness.ifcClass}% name=${correctness.name}% cont=${correctness.container}% mat=${correctness.materials}% psetI=${correctness.psetsInstance.pct}% psetT=${correctness.psetsType.pct}% qto=${correctness.qtosInstance.pct}%` : "") +
        (result.error ? `  ${result.error}` : ""),
    );
  }
}
await browser.close();
