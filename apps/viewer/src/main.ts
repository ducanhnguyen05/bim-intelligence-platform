import type { LoadResult, SpatialNode, ViewerEngine } from "./engine/ViewerEngine";
import { looksLikeIfcStep, looksLikeZip } from "./ifc/header";
import { markTreeSelection, renderElementInfo, renderTree } from "./ui/propertyPanel";
import { descendantElements, indexSpatial } from "./ui/tree-model";

const $ = <T extends HTMLElement = HTMLElement>(id: string) => document.getElementById(id) as T;

/** That Open is the product engine; ifc-lite stays available for the benchmark (?engine=ifclite). */
async function createEngine(): Promise<ViewerEngine> {
  const params = new URLSearchParams(location.search);
  const engine = params.get("engine") ?? "thatopen";
  switch (engine) {
    case "thatopen": {
      const { ThatOpenEngine } = await import("./engine/thatopen");
      return new ThatOpenEngine({ propsMode: params.get("props") === "all" ? "all" : "default" });
    }
    case "ifclite": {
      const { IfcLiteEngine } = await import("./engine/ifclite");
      return new IfcLiteEngine();
    }
    default:
      throw new Error(`Unknown engine "${engine}"`);
  }
}

const viewport = $("viewport");
const statusEl = $("status");
const propsEl = $("props");
const treeEl = $("tree");
const emptyState = $("empty-state");
const loadingState = $("loading-state");
const loadingTitle = $("loading-title");
const loadingStage = $("loading-stage");
const loadingProgress = $<HTMLProgressElement>("loading-progress");
const errorState = $("error-state");
const errorText = $("error-text");
const dropHint = $("drop-hint");
const fileInput = $<HTMLInputElement>("file-input");
const btn = {
  fit: $<HTMLButtonElement>("btn-fit"),
  hide: $<HTMLButtonElement>("btn-hide"),
  isolate: $<HTMLButtonElement>("btn-isolate"),
  showAll: $<HTMLButtonElement>("btn-showall"),
  demo: $<HTMLButtonElement>("btn-demo"),
};

type ViewState = "starting" | "empty" | "loading" | "ready";
let state: ViewState = "starting";
let engine: ViewerEngine | null = null;
let spatialIndex = new Map<string, SpatialNode>();
let selected: string | null = null;
let selectionToken = 0;

/** Elements an action applies to: the selected element, or everything inside a selected storey/space. */
const selectionTargets = (): string[] => {
  if (!selected) return [];
  const node = spatialIndex.get(selected);
  return node ? descendantElements(node) : [selected];
};

function setStatus(text: string, error = false) {
  statusEl.textContent = text;
  statusEl.classList.toggle("error", error);
}

function showError(message: string | null) {
  errorState.hidden = message === null;
  errorText.textContent = message ?? "";
  window.__bim1.lastError = message ?? undefined;
}

function setState(next: ViewState) {
  state = next;
  emptyState.hidden = next !== "empty";
  loadingState.hidden = next !== "loading";
  const ready = next === "ready";
  btn.fit.disabled = !ready;
  btn.showAll.disabled = !ready;
  btn.hide.disabled = btn.isolate.disabled = !ready || !selected;
  btn.demo.disabled = next !== "empty";
  fileInput.disabled = next === "loading" || next === "starting";
}

function showHint(text: string) {
  const p = document.createElement("p");
  p.className = "muted";
  p.textContent = text;
  propsEl.replaceChildren(p);
}

async function selectElement(globalId: string | null) {
  if (!engine || state !== "ready") return;
  const token = ++selectionToken;
  selected = globalId;
  setState(state); // refresh button state
  markTreeSelection(treeEl, globalId);
  await engine.select(selectionTargets());
  if (!globalId) return showHint("Click an element in the 3D view or the tree.");
  const info = await engine.getElementInfo(globalId);
  if (token !== selectionToken) return; // a newer selection won
  const node = spatialIndex.get(globalId);
  renderElementInfo(propsEl, info, node ? { containedElements: descendantElements(node).length } : {});
}

function errorMessage(err: unknown): string {
  const m = err instanceof Error ? err.message : String(err);
  return m.length > 300 ? `${m.slice(0, 300)}…` : m;
}

async function openBytes(bytes: Uint8Array, fileName: string) {
  if (!engine || state === "loading" || state === "starting") return;
  showError(null);
  window.__bim1.lastLoad = undefined;
  selected = null;
  spatialIndex = new Map();
  setState("loading");
  loadingTitle.textContent = `Opening ${fileName} (${(bytes.byteLength / 1e6).toFixed(1)} MB)…`;
  loadingStage.textContent = "Checking file";
  loadingProgress.removeAttribute("value");
  setStatus(`Opening ${fileName}…`);
  try {
    if (looksLikeZip(bytes)) throw new Error("This looks like a compressed file (.ifczip or .zip). Unzip it and open the .ifc file inside.");
    if (!looksLikeIfcStep(bytes)) throw new Error("This is not an IFC file (expected the ISO-10303-21 STEP format used by .ifc files).");
    const r = await engine.load(bytes, fileName, (fraction, stage) => {
      loadingStage.textContent = stage;
      if (fraction === null) loadingProgress.removeAttribute("value");
      else loadingProgress.value = Math.max(0, Math.min(1, fraction));
    });
    loadingStage.textContent = "Reading spatial structure";
    const tree = await engine.spatialTree();
    spatialIndex = indexSpatial(tree);
    renderTree(treeEl, tree, { onSelect: (gid) => void selectElement(gid), getNames: (ids) => engine!.getNames(ids) });
    setState("ready");
    if (r.elementCount === 0) {
      setStatus(`${fileName} · ${r.schema ?? "unknown schema"} · no elements with geometry`, true);
      showError("The file was read, but it contains no elements with 3D geometry. Its spatial structure is listed on the right.");
    } else {
      setStatus(`${fileName} · ${r.schema ?? "unknown schema"} · ${r.elementCount} elements · ${(r.loadMs / 1000).toFixed(1)} s`);
    }
    await selectElement(null);
    window.__bim1.lastLoad = r;
  } catch (err) {
    console.error(err);
    treeEl.replaceChildren();
    showHint("No model loaded.");
    setState("empty");
    setStatus("No model loaded");
    showError(`Could not open ${fileName}: ${errorMessage(err)}`);
  }
}

async function openFile(file: File) {
  // File API: the bytes are read into this tab's memory. Nothing is uploaded.
  await openBytes(new Uint8Array(await file.arrayBuffer()), file.name);
}

// ---- wiring -------------------------------------------------------------------------------

declare global {
  interface Window {
    /** Debug/test hook used by the Playwright tests and the benchmark. Holds no file data itself. */
    __bim1: {
      engine: ViewerEngine | null;
      ready: boolean;
      lastLoad?: LoadResult;
      lastError?: string;
      selectElement: typeof selectElement;
      state: () => ViewState;
      selected: () => string | null;
    };
  }
}
window.__bim1 = { engine: null, ready: false, selectElement, state: () => state, selected: () => selected };

fileInput.addEventListener("change", () => {
  const f = fileInput.files?.[0];
  fileInput.value = ""; // allow re-opening the same file
  if (f) void openFile(f);
});

btn.demo.addEventListener("click", async () => {
  try {
    const res = await fetch("/samples/demo-house.ifc"); // same-origin static file shipped with the app
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    await openBytes(new Uint8Array(await res.arrayBuffer()), "demo-house.ifc");
  } catch (err) {
    showError(`Could not load the demo model: ${errorMessage(err)}`);
  }
});

$("btn-error-close").addEventListener("click", () => showError(null));

let dragDepth = 0;
viewport.addEventListener("dragenter", (e) => {
  e.preventDefault();
  dragDepth++;
  dropHint.hidden = false;
});
viewport.addEventListener("dragover", (e) => e.preventDefault());
viewport.addEventListener("dragleave", () => {
  if (--dragDepth <= 0) dropHint.hidden = true;
});
viewport.addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  dropHint.hidden = true;
  const f = e.dataTransfer?.files?.[0];
  if (f) void openFile(f);
});

// Click = select; distinguish from a camera drag by pointer movement.
let down: { x: number; y: number } | null = null;
viewport.addEventListener("pointerdown", (e) => (down = { x: e.clientX, y: e.clientY }));
viewport.addEventListener("pointerup", async (e) => {
  if (!down || !engine || state !== "ready" || e.button !== 0) return;
  const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y) > 4;
  down = null;
  if (moved || (e.target as HTMLElement).closest(".banner")) return;
  try {
    await selectElement(await engine.pickAt(e.clientX, e.clientY));
  } catch (err) {
    console.error(err);
  }
});

async function hideSelection() {
  const ids = selectionTargets();
  if (!engine || !ids.length) return;
  await engine.hide(ids);
  await selectElement(null);
}
async function isolateSelection() {
  const ids = selectionTargets();
  if (engine && ids.length) await engine.isolate(ids);
}
function fit() {
  if (engine && state === "ready") void engine.fit(selectionTargets());
}
function showAll() {
  if (engine && state === "ready") void engine.showAll();
}

btn.fit.addEventListener("click", fit);
btn.hide.addEventListener("click", () => void hideSelection());
btn.isolate.addEventListener("click", () => void isolateSelection());
btn.showAll.addEventListener("click", showAll);

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || state !== "ready") return;
  if ((e.target as HTMLElement).closest("input, textarea, select")) return;
  const k = e.key.toLowerCase();
  if (k === "escape") void selectElement(null);
  else if (k === "f") fit();
  else if (k === "h") void hideSelection();
  else if (k === "i") void isolateSelection();
  else if (k === "s") showAll();
});

// ---- start --------------------------------------------------------------------------------
setState("starting");
setStatus("Starting 3D view…");
try {
  engine = await createEngine();
  await engine.init(viewport);
  window.__bim1.engine = engine;
  window.__bim1.ready = true;
  setState("empty");
  setStatus("No model loaded");
} catch (err) {
  console.error(err);
  setState("empty");
  btn.demo.disabled = true;
  fileInput.disabled = true;
  setStatus("3D view unavailable", true);
  showError(`The 3D view could not start (WebGL is required): ${errorMessage(err)}`);
}
