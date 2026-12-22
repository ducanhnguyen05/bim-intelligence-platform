import { api, USABLE, type Me, type StoredElement, type Task, type Version } from "./api/client";
import { compareWithLocal, storedToElementInfo } from "./api/stored";
import type { LoadResult, SpatialNode, ViewerEngine } from "./engine/ViewerEngine";
import { looksLikeIfcStep, looksLikeZip } from "./ifc/header";
import { header, parseRoute, projectHeader, renderLogin, renderProject, renderProjects, type PageContext } from "./ui/accountPages";
import { TaskLayer } from "./tasks/taskPanel";
import { Workspace } from "./tasks/workspace";
import { button, el, link } from "./ui/dom";
import { renderMembers, renderTasks, roleLabel, workspaceTabs, type WorkspaceContext } from "./ui/workspacePages";
import { renderLogistics } from "./logistics/pages";
import { elementMaterials } from "./logistics/elementMaterials";
import { elementService } from "./service/elementSection";
import { renderService } from "./service/pages";
import { initialTab, propertyTabs, type PropTab, renderPropertyTabs } from "./ui/propertyTabs";
import { markTreeSelection, renderElementInfo, renderTree } from "./ui/propertyPanel";
import { storedSection } from "./ui/storedPanel";
import { descendantElements, indexSpatial } from "./ui/tree-model";
import { lang, onLangChange, setLang, t, translateStatic, type Lang } from "./i18n";
import { AssistantPanel } from "./assistant/panel";
import { AiView } from "./assistant/viewerActions";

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
  account: $<HTMLButtonElement>("btn-account"),
  save: $<HTMLButtonElement>("btn-save"),
  assistant: $<HTMLButtonElement>("btn-assistant"),
  props: $<HTMLButtonElement>("btn-props"),
  propsHide: $<HTMLButtonElement>("btn-props-hide"),
};
const langSwitch = $<HTMLSelectElement>("lang-switch");
const aiLegend = $("ai-legend");
const overlay = $("app-overlay");
const overlayBody = $("app-overlay-body");
const privacyBadge = $("privacy-badge");
const workspaceNav = $("workspace-nav");

type ViewState = "starting" | "empty" | "loading" | "ready";
let state: ViewState = "starting";
let engine: ViewerEngine | null = null;
let spatialIndex = new Map<string, SpatialNode>();
let selected: string | null = null;
/** The Name of the selected element, for the assistant's context line (null: unknown or none). */
let selectedName: string | null = null;
let selectionToken = 0;
/** The property tab the user chose last (kept while the page is open), and what the open tabs keep refreshing. */
let chosenTab: PropTab | null = null;
let stopSections: () => void = () => {};
/** Incremented by every open and by closeModel(): work started for an older value is discarded. */
let openSeq = 0;
/** Engine model changes (load, unload) run one at a time: a closed load may still be finishing. */
let engineWork: Promise<unknown> = Promise.resolve();
function engineTask<T>(fn: () => Promise<T>): Promise<T> {
  const run = engineWork.then(fn, fn);
  engineWork = run.catch(() => undefined);
  return run;
}

/** Where the open model came from. A local file is never sent anywhere unless the user clicks "Save to project". */
type Source = { kind: "none" } | { kind: "local"; bytes: Uint8Array; name: string } | { kind: "saved"; version: Version };
let source: Source = { kind: "none" };
/** null = no backend reachable (static deployment): account features stay hidden. */
let me: Me | null = null;
const pageCtx: PageContext = {
  me: { authenticated: false, signup_enabled: false },
  setMe: (m) => setMe(m),
  navigate: (hash) => (location.hash = hash),
  openFile: null,
  signOut: () => signOut(),
};

/** The project being worked in (role, polling) and the task colours and panels of its open model. */
const ws = new Workspace();
const taskLayer = new TaskLayer($("tasks-panel"), ws, () => engine, () => undefined);
/** The project the open saved model belongs to (null for local files), and the model's name. */
let openProjectId: string | null = null;
let openModelName: string | null = null;

// ---- the assistant (v0.5.0): panel, AI highlight layer ----------------------------------------------------------
const openVersionId = (): string | null => (source.kind === "saved" && state === "ready" ? source.version.id : null);
const aiView = new AiView({ engine: () => engine, openVersion: openVersionId });
const panel = new AssistantPanel($("assistant-panel"), {
  ws,
  aiView,
  viewer: () => ({
    projectId: openVersionId() ? openProjectId : null,
    versionId: openVersionId(),
    versionNumber: source.kind === "saved" ? source.version.number : null,
    historical: source.kind === "saved" && !source.version.is_current,
    modelName: openModelName,
    selected: selected && openVersionId() && !spatialIndex.get(selected) ? { globalId: selected, name: selectedName } : null,
  }),
  showModel: async (projectId, modelId) => {
    pendingFocus = { modelId, globalId: null };
    const hash = `#/projects/${projectId}/model`;
    if (location.hash !== hash) history.pushState(null, "", hash); // no hashchange: the route runs here, awaited
    await route();
    return openVersionId();
  },
  onToggle: (open) => {
    document.body.classList.toggle("assistant-open", open);
    btn.assistant.setAttribute("aria-expanded", String(open));
    // CP3: opening the assistant collapses the properties column (the 3D view keeps its room); closing it brings
    // the column back only if the assistant was what collapsed it and the user did not toggle it meanwhile.
    if (open && sideOpen) {
      setSideOpen(false);
      sideAutoCollapsed = true;
    } else if (!open && sideAutoCollapsed) setSideOpen(true);
    if (!open) sideAutoCollapsed = false;
    window.dispatchEvent(new Event("resize")); // the 3D canvas takes the new width
  },
  committed: () => {
    // The existing refresh path: task lists, colours, progress, logistics pages and the role all reload.
    void ws.changed();
    if (selected) void selectElement(selected); // the selection's task information, without moving the camera
  },
});

// ---- the properties column (selection, tasks, spatial structure): collapsible on its own (CP3) ---------------
let sideOpen = true;
let sideAutoCollapsed = false;
function setSideOpen(open: boolean) {
  sideOpen = open;
  document.body.classList.toggle("side-collapsed", !open);
  btn.props.setAttribute("aria-expanded", String(open));
  window.dispatchEvent(new Event("resize"));
}
btn.props.addEventListener("click", () => {
  sideAutoCollapsed = false;
  setSideOpen(!sideOpen);
});
btn.propsHide.addEventListener("click", () => {
  sideAutoCollapsed = false;
  setSideOpen(false);
});

function refreshAssistantButton() {
  btn.assistant.hidden = !(me?.authenticated && panel.available);
}

aiView.subscribe(({ highlighted, canRestore }) => {
  aiLegend.hidden = !highlighted.length && !canRestore;
  if (aiLegend.hidden) return aiLegend.replaceChildren();
  const swatch = el("span", undefined, "swatch");
  const clear = el("button", t("va.clear"), "btn small");
  clear.type = "button";
  clear.addEventListener("click", () => void aiView.clear());
  const restore = el("button", t("va.restore"), "btn small");
  restore.type = "button";
  restore.disabled = !canRestore;
  restore.addEventListener("click", () => void aiView.restore());
  aiLegend.replaceChildren(swatch, el("span", t("va.legend", { n: highlighted.length })), clear, restore);
});

btn.assistant.addEventListener("click", () => panel.toggle());

/** Elements an action applies to: the selected element, or everything inside a selected storey/space. */
const selectionTargets = (): string[] => {
  if (!selected) return [];
  const node = spatialIndex.get(selected);
  return node ? descendantElements(node) : [selected];
};

function setStatus(text: string, error = false) {
  statusEl.textContent = text;
  statusEl.title = text; // the bar may cut it short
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
  refreshAccountUi();
}

function refreshAccountUi() {
  btn.account.hidden = me === null;
  btn.account.textContent = me?.authenticated ? t("nav.projects") : t("nav.signIn");
  btn.save.hidden = !(me?.authenticated && source.kind === "local" && state === "ready");
  privacyBadge.textContent =
    source.kind === "saved" ? "☁ Saved in project · stored on your server" : "🔒 Processed locally · never uploaded";
  privacyBadge.classList.toggle("saved", source.kind === "saved");
}

function setMe(m: Me | null) {
  const before = me?.authenticated ? me.username : null;
  const after = m?.authenticated ? m.username : null;
  me = m;
  if (m) pageCtx.me = m;
  // Signed out, or another account signed in: what the previous account opened must not stay on screen.
  if (before !== null && before !== after) {
    closeModel();
    ws.leave();
  }
  refreshAccountUi();
}

/** Closes the open model (or one still downloading or loading) and forgets everything about it. */
function closeModel() {
  openSeq++;
  selectionToken++;
  source = { kind: "none" };
  pageCtx.openFile = null;
  selected = null;
  selectedName = null;
  openProjectId = null;
  openModelName = null;
  aiView.reset();
  taskLayer.detach();
  spatialIndex = new Map();
  window.__bim1.lastLoad = undefined;
  window.__bim1.lastStored = undefined;
  treeEl.replaceChildren();
  showHint("No model loaded.");
  showError(null);
  const eng = engine;
  if (eng) void engineTask(() => eng.unload()).catch((err) => console.error(err));
  if (state !== "starting") setState("empty");
  setStatus("No model loaded");
}

async function signOut() {
  closeModel(); // first, so the model is gone whatever happens to the request
  let failure: unknown = null;
  try {
    await api.logout();
  } catch (err) {
    failure = err;
  }
  try {
    setMe(await api.me());
  } catch {
    // backend unreachable: keep the account state, the model is closed anyway
  }
  if (failure) showError(`Signing out failed: ${errorMessage(failure)}`);
}

function showHint(text: string) {
  stopSections();
  const p = document.createElement("p");
  p.className = "muted";
  p.textContent = text;
  propsEl.replaceChildren(p);
}

async function selectElement(globalId: string | null) {
  if (!engine || state !== "ready") return;
  const eng = engine;
  const token = ++selectionToken;
  // Only a "Show in 3D" focus ends when the selection moves away; the service layer's see-through stays.
  if (focusNote() && eng.getXray().length && !(globalId && eng.getXray().includes(globalId))) await clearXray();
  selected = globalId;
  setState(state); // refresh button state
  markTreeSelection(treeEl, globalId);
  let info: Awaited<ReturnType<ViewerEngine["getElementInfo"]>>;
  try {
    await eng.select(selectionTargets());
    if (token !== selectionToken) return;
    if (!globalId) {
      selectedName = null;
      panel.render();
      taskLayer.clearSelection();
      return showHint("Click an element in the 3D view or the tree.");
    }
    info = await eng.getElementInfo(globalId);
  } catch (err) {
    if (token !== selectionToken) return; // the model was closed meanwhile
    throw err;
  }
  if (token !== selectionToken) return; // a newer selection won, or the model was closed
  selectedName = info && info.name.status === "present" ? info.name.value : null;
  panel.render();
  const node = spatialIndex.get(globalId);
  stopSections();
  renderElementInfo(propsEl, info, node ? { containedElements: descendantElements(node).length } : {});
  if (source.kind === "saved") {
    const versionId = source.version.id;
    try {
      const stored = await api.element(versionId, globalId);
      if (token !== selectionToken) return;
      const cmp = stored && info ? compareWithLocal(storedToElementInfo(stored), info) : null;
      propsEl.append(storedSection(stored, cmp));
      window.__bim1.lastStored = { globalId, stored, comparison: cmp };
      showPropertyTabs(source.version, globalId, stored);
    } catch (err) {
      if (token === selectionToken) propsEl.append(storedSection(null, null, `Stored data unavailable: ${errorMessage(err)}`));
    }
  }
}

/** Puts what the panel shows into the IFC tab and adds the other tabs the caller's role has in this project. */
function showPropertyTabs(version: Version, globalId: string, stored: StoredElement | null) {
  const role = ws.project && ws.project.id === openProjectId ? ws.role : null;
  if (!role || !openProjectId) return;
  const ifc = el("div");
  ifc.append(...[...propsEl.children].filter((c) => !c.classList.contains("sel-title")));
  const panels: [PropTab, HTMLElement][] = [];
  const stops: (() => void)[] = [];
  let setCount: (tab: PropTab, n: number) => void = () => {};
  for (const tab of propertyTabs(role)) {
    const panel = tab === "ifc" ? ifc : el("div");
    if (tab === "tasks") {
      const tasks = taskLayer.elementSection(globalId, stored);
      if (tasks) panel.append(tasks);
    } else if (tab !== "ifc") {
      const section =
        tab === "service"
          ? elementService(ws, openProjectId, version, globalId, stored, (n) => setCount("service", n))
          : elementMaterials(ws, role, openProjectId, version, globalId, stored);
      panel.append(section.node);
      stops.push(section.stop);
    }
    panels.push([tab, panel]);
  }
  const tabs = renderPropertyTabs(panels, initialTab(panels.map(([id]) => id), chosenTab), (tab) => (chosenTab = tab));
  setCount = tabs.setCount;
  stopSections = () => {
    for (const stop of stops) stop();
    stopSections = () => {};
  };
  propsEl.append(...tabs.nodes);
}

function errorMessage(err: unknown): string {
  const m = err instanceof Error ? err.message : String(err);
  return m.length > 300 ? `${m.slice(0, 300)}…` : m;
}

async function openBytes(bytes: Uint8Array, fileName: string, origin: Source = { kind: "local", bytes, name: fileName }) {
  if (!engine || state === "loading" || state === "starting") return;
  const eng = engine;
  const seq = ++openSeq;
  showError(null);
  source = { kind: "none" };
  pageCtx.openFile = null;
  window.__bim1.lastLoad = undefined;
  selected = null;
  selectedName = null;
  openProjectId = null;
  openModelName = null;
  aiView.reset();
  taskLayer.detach();
  spatialIndex = new Map();
  setState("loading");
  loadingTitle.textContent = `Opening ${fileName} (${(bytes.byteLength / 1e6).toFixed(1)} MB)…`;
  loadingStage.textContent = "Checking file";
  loadingProgress.removeAttribute("value");
  setStatus(`Opening ${fileName}…`);
  try {
    if (looksLikeZip(bytes)) throw new Error("This looks like a compressed file (.ifczip or .zip). Unzip it and open the .ifc file inside.");
    if (!looksLikeIfcStep(bytes)) throw new Error("This is not an IFC file (expected the ISO-10303-21 STEP format used by .ifc files).");
    const loaded = await engineTask(async () => {
      if (seq !== openSeq) return null; // closed before its turn
      const r = await eng.load(bytes, fileName, (fraction, stage) => {
        loadingStage.textContent = stage;
        if (fraction === null) loadingProgress.removeAttribute("value");
        else loadingProgress.value = Math.max(0, Math.min(1, fraction));
      });
      loadingStage.textContent = "Reading spatial structure";
      return { r, tree: await eng.spatialTree() };
    });
    // Closed meanwhile (e.g. signed out): show nothing; closeModel() queued the unload after this load.
    if (!loaded || seq !== openSeq) return;
    const { r, tree } = loaded;
    spatialIndex = indexSpatial(tree);
    renderTree(treeEl, tree, { onSelect: (gid) => void selectElement(gid), getNames: (ids) => engine!.getNames(ids) });
    source = origin;
    pageCtx.openFile = origin.kind === "local" ? { bytes: origin.bytes, name: origin.name } : null;
    setState("ready");
    if (r.elementCount === 0) {
      setStatus(`${fileName} · ${r.schema ?? "unknown schema"} · no elements with geometry`, true);
      showError("The file was read, but it contains no elements with 3D geometry. Its spatial structure is listed on the right.");
    } else {
      const label = origin.kind === "saved" ? `${fileName} (v${origin.version.number}, saved)` : fileName;
      setStatus(`${label} · ${r.schema ?? "unknown schema"} · ${r.elementCount} elements · ${(r.loadMs / 1000).toFixed(1)} s`);
    }
    await selectElement(null);
    if (seq !== openSeq) return;
    window.__bim1.lastLoad = r;
  } catch (err) {
    console.error(err);
    if (seq !== openSeq) return;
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
      source: () => { kind: Source["kind"]; versionId?: string };
      lastStored?: { globalId: string; stored: unknown; comparison: unknown };
      /** Task colours applied in the 3D view (GlobalId -> colour). */
      taskColors: () => Record<string, string>;
      /** Runs the 30-second refresh now (tests). */
      pollNow: () => Promise<void>;
      workspace: () => { projectId: string | null; role: string | null };
      /** The AI layer: GlobalIds the engine draws in the AI colour, and whether a view can be restored. */
      ai: () => { highlighted: string[]; canRestore: boolean; layer: string[] };
      /** Elements kept solid while the rest is see-through ("Show in 3D"); [] when off. */
      xray: () => string[];
      /** True while a "Show in 3D" see-through is being drawn or cleared: read `xray()` once this is false. */
      xrayBusy: () => boolean;
    };
  }
}
window.__bim1 = {
  engine: null,
  ready: false,
  selectElement,
  state: () => state,
  selected: () => selected,
  source: () => ({ kind: source.kind, versionId: source.kind === "saved" ? source.version.id : undefined }),
  taskColors: () => {
    try {
      return engine?.getTaskColors() ?? {};
    } catch {
      return {};
    }
  },
  pollNow: () => ws.check(),
  workspace: () => ({ projectId: ws.project?.id ?? null, role: ws.role }),
  ai: () => ({ ...aiView.state, layer: engine?.getAiHighlight() ?? [] }),
  xray: () => {
    try {
      return engine?.getXray() ?? [];
    } catch {
      return [];
    }
  },
  xrayBusy: () => xrayWork > 0,
};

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
  if (engine && state === "ready") void engine.showAll().then(() => clearXray());
}

/** The note of a "Show in 3D" focus, while that focus's see-through is on. */
const focusNote = () => propsEl.querySelector("[data-testid=xray-note]");

/** The "Show in 3D" see-through still being drawn. Its note (and "Show normally") appears before drawing starts, so
 * clearing, or the next focus, first waits for it: otherwise it would finish after them and stay on without a note. */
let focusXray: Promise<void> | null = null;
/** "Show in 3D" see-through changes in progress, drawing or clearing (test hook `xrayBusy`). */
let xrayWork = 0;

async function xrayStep<T>(work: () => Promise<T>): Promise<T> {
  xrayWork++;
  try {
    return await work();
  } finally {
    xrayWork--;
  }
}

/** Ends the see-through of "Show in 3D": every element is drawn normally again (except the service layer's own). */
async function clearXray() {
  focusNote()?.remove();
  await xrayStep(async () => {
    if (focusXray) await focusXray.catch(() => undefined);
    if (engine && state === "ready" && engine.getXray().length) await engine.xray(null);
    await taskLayer.reapply(); // the service layer's own see-through, if it is on
  });
}

btn.fit.addEventListener("click", fit);
btn.hide.addEventListener("click", () => void hideSelection());
btn.isolate.addEventListener("click", () => void isolateSelection());
btn.showAll.addEventListener("click", showAll);

document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.metaKey || e.altKey || state !== "ready" || !overlay.hidden) return;
  if ((e.target as HTMLElement).closest("input, textarea, select")) return;
  const k = e.key.toLowerCase();
  if (k === "escape") void selectElement(null);
  else if (k === "f") fit();
  else if (k === "h") void hideSelection();
  else if (k === "i") void isolateSelection();
  else if (k === "s") showAll();
});

// ---- signed-in pages (hash routes) ---------------------------------------------------------

let pageCleanup: () => void = () => {};
let routeSeq = 0;
/** An element to select and frame once its model is open (from "Show in 3D" on a task). */
let pendingFocus: { modelId: string; globalId: string | null } | null = null;

/** Opens a saved version; resolves true when it is the open model afterwards. */
async function openSavedVersion(versionId: string): Promise<boolean> {
  const seq = openSeq;
  try {
    const v = await api.version(versionId);
    if (!USABLE.includes(v.status)) throw new Error(`This version is ${v.status}.`);
    if (seq !== openSeq) return false;
    setStatus(`Downloading ${v.original_filename}…`);
    const [bytes, model] = await Promise.all([api.fileBytes(v.id), api.model(v.model)]);
    if (seq !== openSeq) return false; // closed or signed out during the download: drop the bytes
    await openBytes(bytes, v.original_filename, { kind: "saved", version: v });
    if (source.kind !== "saved" || source.version.id !== v.id) return false;
    openProjectId = model.project;
    openModelName = model.name;
    panel.render(); // the panel's 3D context line names the model and version just opened
    await taskLayer.attach(v, model.project);
    renderWorkspaceNav();
    return source.kind === "saved" && source.version.id === v.id;
  } catch (err) {
    if (seq === openSeq) showError(`Could not open the saved model: ${errorMessage(err)}`);
    return false;
  }
}

/** Project name, role and tabs in the top bar while a project is open. */
function renderWorkspaceNav() {
  const p = ws.project;
  workspaceNav.hidden = !p || !me?.authenticated;
  if (!p || workspaceNav.hidden) return workspaceNav.replaceChildren();
  const name = link(p.name, `#/projects/${p.id}`, "project-name");
  const role = el("span", roleLabel(p.role), "role-chip");
  const viewing = overlay.hidden ? "model" : (() => {
    const r = parseRoute(location.hash);
    return r.kind === "project" ? r.tab : null;
  })();
  workspaceNav.replaceChildren(name, role, workspaceTabs(p, viewing));
}

/** "Show in 3D": the 3D tab opens the task's model (current version) and frames the element. */
async function focusTask(task: Task) {
  await focusElement(task.model.id, task.element.global_id);
}

async function focusElement(modelId: string, globalId: string) {
  pendingFocus = { modelId, globalId };
  const hash = `#/projects/${ws.project?.id}/model`;
  if (location.hash === hash) await route();
  else location.hash = hash;
}

/** The 3D tab of a project: keeps the open model if it is from this project, else opens one. */
async function showProjectModel(projectId: string) {
  overlay.hidden = true;
  const focus = pendingFocus;
  pendingFocus = null;
  const current = source.kind === "saved" ? source.version : null;
  let wanted: string | null = null;
  try {
    if (focus) {
      const m = await api.model(focus.modelId);
      wanted = m.current_version?.id ?? null;
      if (!wanted) return showError("This model has no usable version.");
    } else if (current && openProjectId === projectId) {
      // The 3D tab shows current versions: an open historical version is replaced by its model's current one.
      wanted = (await api.model(current.model)).current_version?.id ?? current.id;
    } else {
      const models = await api.models(projectId);
      wanted = models.find((m) => m.current_version)?.current_version?.id ?? null;
      if (!wanted) return showError("This project has no model with a processed version yet. Upload one on the Overview tab.");
    }
  } catch (err) {
    return showError(`Could not open the model: ${errorMessage(err)}`);
  }
  if (wanted && current?.id !== wanted) {
    if (!(await openSavedVersion(wanted))) return;
  } else if (current && !taskLayer.isAttached(current.id)) await taskLayer.attach(current, projectId);
  if (focus?.globalId && engine && state === "ready") {
    await selectElement(focus.globalId);
    await engine.fit([focus.globalId]);
    // Walls in front must not hide it (doors and equipment inside the building): the rest is drawn see-through.
    // The note goes first: while it is there, the service layer leaves this see-through alone.
    focusNote()?.remove();
    const note = el("p", undefined, "xray-note muted small");
    note.dataset.testid = "xray-note";
    note.append(t("view.xray"), " ", button(t("view.xrayOff"), () => void clearXray(), "btn link"));
    propsEl.prepend(note);
    const eng = engine;
    const gid = focus.globalId;
    const earlier = focusXray; // an earlier focus still drawing goes first
    const drawing = (async () => {
      if (earlier) await earlier.catch(() => undefined);
      await eng.xray([gid]);
    })();
    focusXray = drawing; // set before anything can click "Show normally"
    await xrayStep(async () => {
      try {
        await drawing;
      } finally {
        if (focusXray === drawing) focusXray = null;
      }
    });
  }
  renderWorkspaceNav();
}

const workspaceCtx: WorkspaceContext = {
  ws,
  navigate: (hash) => (location.hash = hash),
  focusTask: (t) => focusTask(t),
  focusElement: (m, g) => focusElement(m, g),
};

async function route() {
  const seq = ++routeSeq;
  pageCleanup();
  pageCleanup = () => {};
  const r = parseRoute(location.hash);
  if (r.kind === "viewer" || r.kind === "version" || me === null) {
    overlay.hidden = true;
    renderWorkspaceNav();
    if (r.kind === "version" && me?.authenticated) {
      history.replaceState(null, "", "#/");
      await openSavedVersion(r.id);
    }
    return;
  }
  overlay.hidden = false;
  overlayBody.classList.remove("wide");
  if (!me.authenticated || r.kind === "login") return renderLogin(overlayBody, pageCtx);
  if (r.kind === "projects") {
    renderWorkspaceNav();
    return renderProjects(overlayBody, pageCtx);
  }
  let project;
  try {
    project = await ws.enter(r.id);
  } catch (err) {
    overlayBody.replaceChildren(header("Project", pageCtx, { text: "Projects", hash: "#/projects" }), el("p", errorMessage(err), "form-error"));
    return;
  }
  if (!project) {
    overlayBody.replaceChildren(header("Project", pageCtx, { text: "Projects", hash: "#/projects" }), el("p", "Not found.", "form-error"));
    return;
  }
  renderWorkspaceNav();
  if (r.tab === "model") return showProjectModel(project.id);
  if (r.tab === "tasks") {
    pageCleanup = await renderTasks(overlayBody, workspaceCtx, project, projectHeader(project, pageCtx, "tasks"), r.taskId ?? null);
  } else if (r.tab === "logistics") {
    pageCleanup = await renderLogistics(overlayBody, workspaceCtx, project, projectHeader(project, pageCtx, "logistics"), r.path ?? []);
  } else if (r.tab === "service") {
    const done = await renderService(overlayBody, workspaceCtx, project, projectHeader(project, pageCtx, "service"), r.path ?? []);
    if (seq !== routeSeq) return done(); // another page was opened while this one loaded
    pageCleanup = done;
  } else if (r.tab === "members") {
    pageCleanup = await renderMembers(overlayBody, workspaceCtx, project, projectHeader(project, pageCtx, "members"));
  } else pageCleanup = await renderProject(overlayBody, pageCtx, project.id);
  renderWorkspaceNav();
}

// Access changes while a project is open (30-second check, and after every change the user makes).
ws.subscribe((event, w) => {
  if (event === "revoked" || event === "left") {
    panel.reset(); // a pending answer is dropped; nothing shown about the project stays
    void panel.setProject(null).then(refreshAssistantButton);
  } else if (event === "role") {
    panel.reset(); // answers were for the old role
    void aiView.clear();
    void panel.setProject(w.project).then(refreshAssistantButton);
  } else if (event === "entered") {
    void panel.setProject(w.project).then(refreshAssistantButton);
  }
  if (event === "revoked") {
    // Everything shown from the project goes: model, task colours, panels and pages.
    if (openProjectId !== null && openProjectId === w.revoked?.id) closeModel();
    pageCleanup();
    pageCleanup = () => {};
    renderWorkspaceNav();
    showError(`You no longer have access to “${w.revoked?.name}”. Its data has been cleared from this page.`);
    if (!overlay.hidden) location.hash = "#/projects";
  } else if (event === "role") {
    renderWorkspaceNav();
    if (!overlay.hidden) void route(); // redraw the open page for the new role
    else if (selected) void selectElement(selected);
  } else if (event === "entered" || event === "left") renderWorkspaceNav();
});

window.addEventListener("hashchange", () => void route());

// ---- language (EN/FI): the assistant, the viewer controls and the main navigation -----------------------------
langSwitch.value = lang();
langSwitch.addEventListener("change", () => setLang(langSwitch.value as Lang));
const applyLanguage = () => {
  translateStatic();
  langSwitch.value = lang();
  langSwitch.setAttribute("aria-label", t("nav.language"));
  refreshAccountUi();
  renderWorkspaceNav();
  panel.render();
  const st = aiView.state;
  aiLegend.querySelectorAll("span:not(.swatch)").forEach((e) => (e.textContent = t("va.legend", { n: st.highlighted.length })));
  const [clear, restore] = aiLegend.querySelectorAll("button");
  if (clear) clear.textContent = t("va.clear");
  if (restore) restore.textContent = t("va.restore");
};
onLangChange(() => {
  applyLanguage();
  // The service texts are translated too: redraw them (an unsent form on the page starts again).
  if (!overlay.hidden && overlayBody.querySelector(".service, [data-testid=service-summary]")) void route();
  else if (overlay.hidden && selected && propsEl.querySelector(".element-service")) void selectElement(selected);
});
applyLanguage();
btn.account.addEventListener("click", () => (location.hash = me?.authenticated ? "#/projects" : "#/login"));
btn.save.addEventListener("click", () => (location.hash = "#/projects"));
overlay.addEventListener("click", (e) => {
  if (e.target === overlay) location.hash = "#/";
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !overlay.hidden) location.hash = "#/";
});

// Pages open below the top bar, so the project tabs in it stay usable.
const topbar = document.querySelector<HTMLElement>(".topbar")!;
new ResizeObserver(() => document.documentElement.style.setProperty("--topbar-h", `${topbar.offsetHeight}px`)).observe(topbar);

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

// Account features need the backend; a static deployment (viewer only) simply has none.
try {
  setMe(await api.me());
} catch {
  setMe(null);
}
await route();
