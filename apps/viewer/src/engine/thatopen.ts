/**
 * ViewerEngine adapter for That Open Components + Fragments (+ web-ifc).
 *
 * Pipeline: IFC bytes --(web-ifc WASM, IfcImporter)--> Fragments model (in a Web Worker)
 *           --> three.js scene. Everything runs in the browser; no network I/O with the file.
 */
import * as THREE from "three";
import * as OBC from "@thatopen/components";
import * as FRAGS from "@thatopen/fragments";
import * as WEBIFC from "web-ifc";
import type { ElementInfo, LoadResult, ProgressFn, SpatialNode, ViewerEngine, ViewSnapshot } from "./ViewerEngine";
import { readIfcSchema } from "../ifc/header";
import { convertThatOpenTree, normalizeThatOpenItem } from "./thatopen-normalize";
import { composedColor } from "../tasks/colors";

export type PropsMode = "default" | "all";

export interface ThatOpenOptions {
  /**
   * "default": That Open's built-in subset of attributes/relations (faster).
   * "all": importer.addAllAttributes() + addAllRelations() (needed for type-inherited data).
   */
  propsMode?: PropsMode;
  wasmPath?: string;
  workerUrl?: string;
}

/**
 * Reading one element's data is done level by level with `relations: false`.
 * Measured: requesting nested relations with `relations: true` makes That Open follow *every*
 * relation of each related item (type -> all other instances of that type -> their psets ...),
 * returning 900-4,700 objects for a single beam in a 0.4 MB file. A controlled breadth-first
 * fetch returns only what the property panel needs and produces an acyclic tree.
 */
const ELEMENT_RELATIONS = ["IsDefinedBy", "IsTypedBy", "HasAssociations", "ContainedInStructure"];
const SET_RELATIONS = ["HasProperties", "Quantities"];
const TYPE_RELATIONS = ["HasPropertySets", "HasAssociations"];
const MATERIAL_RELATIONS = ["ForLayerSet", "MaterialLayers", "Material", "ForProfileSet", "MaterialProfiles", "MaterialConstituents", "Materials"];

type RawItem = FRAGS.ItemData;
const localIdOf = (i: RawItem): number | null => {
  const a = i._localId;
  return a && !Array.isArray(a) && typeof a.value === "number" ? a.value : null;
};
const relOf = (i: RawItem, k: string): RawItem[] => (Array.isArray(i[k]) ? (i[k] as RawItem[]) : []);
const catOf = (i: RawItem): string => {
  const a = i._category;
  return a && !Array.isArray(a) ? String(a.value ?? "").toUpperCase() : "";
};
const isSet = (i: RawItem) => ["IFCPROPERTYSET", "IFCELEMENTQUANTITY"].includes(catOf(i));

const IFC2X3_TYPE_CLASSES = [WEBIFC.IFCDOORSTYLE, WEBIFC.IFCWINDOWSTYLE];
/**
 * The Fragments importer only imports element classes on its built-in allowlist and silently
 * drops the rest. Measured on an IFC4X3 road file: all 27 IfcKerb were missing. So we add every
 * IfcElement subclass of every schema web-ifc knows (from its inheritance tables), except void
 * features (openings), which would otherwise be drawn as solid boxes.
 */
const subtypesOf = (cls: number): number[] =>
  Object.values(WEBIFC.InheritanceDef as Record<string, Record<number, number[]>>).flatMap((schema) => schema[cls] ?? []);
const VOIDS = new Set([WEBIFC.IFCFEATUREELEMENTSUBTRACTION, ...subtypesOf(WEBIFC.IFCFEATUREELEMENTSUBTRACTION), WEBIFC.IFCVIRTUALELEMENT]);
const EXTRA_ELEMENT_CLASSES = [...new Set(subtypesOf(WEBIFC.IFCELEMENT))].filter((c) => !VOIDS.has(c));

/** How far (metres) "Show in 3D" keeps the camera from the element, and how faint see-through draws the rest. */
const MIN_FOCUS_DISTANCE = 7;
const XRAY_OPACITY = 0.15;

/** One opaque highlight material per colour, reused (Fragments keeps one highlight per item). */
const materials = new Map<string, FRAGS.MaterialDefinition>();
function material(hex: string): FRAGS.MaterialDefinition {
  let m = materials.get(hex);
  if (!m) {
    m = { color: new THREE.Color(hex), renderedFaces: FRAGS.RenderedFaces.TWO, opacity: 1, transparent: false };
    materials.set(hex, m);
  }
  return m;
}

export class ThatOpenEngine implements ViewerEngine {
  readonly name: string;
  private readonly opts: Required<ThatOpenOptions>;
  private components!: OBC.Components;
  private world!: OBC.SimpleWorld<OBC.SimpleScene, OBC.OrthoPerspectiveCamera, OBC.SimpleRenderer>;
  private fragments!: OBC.FragmentsManager;
  private loader!: OBC.IfcLoader;
  private model: FRAGS.FragmentsModel | null = null;
  private modelCounter = 0;
  /**
   * Appearance is composed here, because Fragments keeps a single highlight per item: an item shows the
   * selection colour if selected, else its task colour if it has one, else its own material.
   */
  private selectedIds = new Set<number>();
  private taskColors = new Map<number, string>();
  private taskColorsByGid: Record<string, string> = {};
  private aiIds = new Set<number>();
  /** While see-through is on: the elements drawn normally (every other one is faint). */
  private xrayKeep: Set<number> | null = null;
  private aiGids: string[] = [];
  private xrayGids: string[] = [];

  constructor(options: ThatOpenOptions = {}) {
    this.opts = {
      propsMode: options.propsMode ?? "default",
      wasmPath: options.wasmPath ?? "/wasm/",
      workerUrl: options.workerUrl ?? "/worker/fragments-worker.mjs",
    };
    this.name = `thatopen-${this.opts.propsMode}`;
  }

  async init(container: HTMLElement): Promise<void> {
    this.components = new OBC.Components();
    const worlds = this.components.get(OBC.Worlds);
    const world = worlds.create<OBC.SimpleScene, OBC.OrthoPerspectiveCamera, OBC.SimpleRenderer>();
    world.scene = new OBC.SimpleScene(this.components);
    world.scene.setup();
    world.scene.three.background = new THREE.Color("#eef1f5");
    world.renderer = new OBC.SimpleRenderer(this.components, container);
    world.camera = new OBC.OrthoPerspectiveCamera(this.components);
    await world.camera.controls.setLookAt(25, 20, 25, 0, 0, 0);
    this.components.init();
    this.components.get(OBC.Grids).create(world);
    this.world = world;

    this.fragments = this.components.get(OBC.FragmentsManager);
    // Use our self-hosted worker instead of FragmentsManager.getWorker(), which downloads it from unpkg.
    this.fragments.init(new URL(this.opts.workerUrl, location.origin).href);
    world.camera.controls.addEventListener("rest", () => void this.fragments.core.update(true));

    this.loader = this.components.get(OBC.IfcLoader);
    // autoSetWasm:false prevents the loader from fetching WASM from unpkg.com.
    await this.loader.setup({ autoSetWasm: false, wasm: { path: this.opts.wasmPath, absolute: true } });
  }

  async load(bytes: Uint8Array, fileName: string, onProgress?: ProgressFn): Promise<LoadResult> {
    const t0 = performance.now();
    await this.unloadCurrent();
    const schema = readIfcSchema(bytes);
    const modelId = `model-${++this.modelCounter}`;
    const all = this.opts.propsMode === "all";
    const stages: Record<string, string> = { geometries: "Building geometry", attributes: "Reading attributes", relations: "Reading relations", conversion: "Converting" };
    const model = await this.loader.load(bytes, true, modelId, {
      userData: { fileName },
      processData: onProgress ? { progressCallback: (p, d) => onProgress(p, stages[d.process] ?? d.process) } : undefined,
      instanceCallback: all
        ? (importer) => {
            importer.addAllAttributes();
            importer.addAllRelations();
          }
        : (importer) => {
            // Measured on a Revit IFC2X3 file: the default class list has the IFC4 type classes
            // (IfcDoorType, IfcWindowType) but not their IFC2X3 equivalents, so door/window
            // type property sets came back empty. Add the IFC2X3 style classes explicitly.
            for (const c of IFC2X3_TYPE_CLASSES) importer.classes.abstract.add(c);
            for (const c of EXTRA_ELEMENT_CLASSES) importer.classes.elements.add(c);
          },
    });
    model.useCamera(this.world.camera.three);
    this.world.scene.three.add(model.object);
    this.model = model;
    await this.fragments.core.update(true);
    const elementCount = (await model.getItemsWithGeometry()).length;
    const loadMs = performance.now() - t0;
    await this.fit();
    return { elementCount, schema, loadMs };
  }

  private async unloadCurrent() {
    this.selectedIds = new Set();
    this.taskColors = new Map();
    this.taskColorsByGid = {};
    this.aiIds = new Set();
    this.aiGids = [];
    this.xrayGids = [];
    this.xrayKeep = null;
    if (!this.model) return;
    const id = this.model.modelId;
    this.world.scene.three.remove(this.model.object);
    this.model = null;
    await this.fragments.core.disposeModel(id);
  }

  private requireModel(): FRAGS.FragmentsModel {
    if (!this.model) throw new Error("No model loaded");
    return this.model;
  }

  private async localId(globalId: string): Promise<number | null> {
    const [id] = await this.requireModel().getLocalIdsByGuids([globalId]);
    return id ?? null;
  }

  private async localIds(globalIds: readonly string[]): Promise<number[]> {
    if (!globalIds.length) return [];
    const ids = await this.requireModel().getLocalIdsByGuids([...globalIds]);
    return ids.filter((x): x is number => x !== null);
  }

  async pickAt(clientX: number, clientY: number): Promise<string | null> {
    const model = this.requireModel();
    const hit = await model.raycast({
      camera: this.world.camera.three,
      mouse: new THREE.Vector2(clientX, clientY),
      dom: this.world.renderer!.three.domElement,
    });
    if (!hit) return null;
    const [guid] = await model.getGuidsByLocalIds([hit.localId]);
    return guid ?? null;
  }

  /** Fetches items with their attributes and the named relations (one level, no recursion). */
  private async fetchLevel(ids: number[], relations: string[]): Promise<RawItem[]> {
    if (!ids.length) return [];
    return this.requireModel().getItemsData(ids, {
      attributesDefault: true,
      relations: Object.fromEntries(relations.map((r) => [r, { attributes: true, relations: false }])),
      relationsDefault: { attributes: false, relations: false },
    });
  }

  /** Replaces each related stub under `key` with a fully fetched item (including `relations`). */
  private async expand(parents: RawItem[], key: string, relations: string[], filter: (i: RawItem) => boolean = () => true) {
    const stubs = parents.flatMap((p) => relOf(p, key)).filter(filter);
    const ids = [...new Set(stubs.map(localIdOf).filter((x): x is number => x !== null))];
    const full = await this.fetchLevel(ids, relations);
    const byId = new Map(full.map((f) => [localIdOf(f), f]));
    for (const p of parents) {
      if (Array.isArray(p[key])) p[key] = relOf(p, key).map((s) => byId.get(localIdOf(s)) ?? s);
    }
    return full;
  }

  /**
   * Builds the acyclic data tree for one element: element -> property/quantity sets -> values,
   * element -> type object -> type sets, element -> material association -> ... -> IfcMaterial.
   */
  async rawItemData(globalId: string): Promise<RawItem | null> {
    const id = await this.localId(globalId);
    if (id === null) return null;
    const [el] = await this.fetchLevel([id], ELEMENT_RELATIONS);
    if (!el) return null;
    // IFC2X3 puts the type object inside IsDefinedBy; IFC4 uses IsTypedBy. Handle both.
    await this.expand([el], "IsDefinedBy", [...SET_RELATIONS, ...TYPE_RELATIONS]);
    await this.expand([el], "IsTypedBy", TYPE_RELATIONS);
    const types = [...relOf(el, "IsTypedBy"), ...relOf(el, "IsDefinedBy").filter((i) => !isSet(i))];
    await this.expand(types, "HasPropertySets", SET_RELATIONS);
    // Material trees are shallow (usage -> set -> layers -> material); 5 levels is plenty.
    let level: RawItem[] = [el, ...types];
    let key = "HasAssociations";
    for (let depth = 0; depth < 5 && level.length; depth++) {
      const next: RawItem[] = [];
      for (const k of depth === 0 ? [key] : MATERIAL_RELATIONS) {
        next.push(...(await this.expand(level, k, MATERIAL_RELATIONS, (i) => catOf(i).startsWith("IFCMATERIAL"))));
      }
      level = next;
      key = "";
    }
    return el;
  }

  async getElementInfo(globalId: string): Promise<ElementInfo | null> {
    const raw = await this.rawItemData(globalId);
    return raw ? normalizeThatOpenItem(raw) : null;
  }

  /** Re-applies the composed appearance of these items only. */
  private async repaint(ids: Iterable<number>): Promise<void> {
    const model = this.requireModel();
    const reset: number[] = [];
    const byColor = new Map<string, number[]>();
    const all = [...new Set(ids)];
    for (const id of all) {
      const color = composedColor(this.selectedIds.has(id), this.aiIds.has(id), this.taskColors.get(id));
      if (color === undefined) reset.push(id);
      else byColor.set(color, [...(byColor.get(color) ?? []), id]);
    }
    if (reset.length) await model.resetHighlight(reset);
    for (const [color, group] of byColor) await model.highlight(group, material(color));
    // A new highlight (or none) is opaque again: keep the see-through of the elements it does not keep.
    const keep = this.xrayKeep;
    if (keep) {
      const faint = all.filter((id) => !keep.has(id));
      if (faint.length) await model.setOpacity(faint, XRAY_OPACITY);
    }
    await this.fragments.core.update(true);
  }

  async select(globalIds: readonly string[]): Promise<void> {
    const next = new Set(await this.localIds(globalIds));
    const changed = [...this.selectedIds, ...next];
    this.selectedIds = next;
    await this.repaint(changed);
  }

  async setTaskColors(colors: Readonly<Record<string, string>>): Promise<void> {
    const model = this.requireModel();
    const gids = Object.keys(colors);
    const ids = gids.length ? await model.getLocalIdsByGuids(gids) : [];
    const next = new Map<number, string>();
    const byGid: Record<string, string> = {};
    ids.forEach((id, i) => {
      if (id === null) return;
      next.set(id, colors[gids[i]]);
      byGid[gids[i]] = colors[gids[i]];
    });
    const changed = [...new Set([...this.taskColors.keys(), ...next.keys()])].filter(
      (id) => this.taskColors.get(id) !== next.get(id),
    );
    this.taskColors = next;
    this.taskColorsByGid = byGid;
    await this.repaint(changed);
  }

  getTaskColors(): Record<string, string> {
    return { ...this.taskColorsByGid };
  }

  async setAiHighlight(globalIds: readonly string[] | null): Promise<void> {
    const model = this.requireModel();
    const gids = [...new Set(globalIds ?? [])];
    const ids = gids.length ? await model.getLocalIdsByGuids(gids) : [];
    const withGeometry = new Set(await this.geometryIds());
    const next = new Set<number>();
    const drawn: string[] = [];
    ids.forEach((id, i) => {
      if (id === null || !withGeometry.has(id)) return;
      next.add(id);
      drawn.push(gids[i]);
    });
    const changed = [...this.aiIds, ...next];
    this.aiIds = next;
    this.aiGids = drawn;
    await this.repaint(changed);
  }

  private geometryCache: { model: FRAGS.FragmentsModel; ids: number[] } | null = null;
  private async geometryIds(): Promise<number[]> {
    const model = this.requireModel();
    if (this.geometryCache?.model !== model) {
      const items = await model.getItemsWithGeometry();
      const ids = (await Promise.all(items.map((i) => i.getLocalId()))).filter((x): x is number => x !== null);
      this.geometryCache = { model, ids };
    }
    return this.geometryCache.ids;
  }

  getAiHighlight(): string[] {
    return [...this.aiGids];
  }

  async captureView(): Promise<ViewSnapshot> {
    const model = this.requireModel();
    const c = this.world.camera.controls;
    const p = c.getPosition(new THREE.Vector3());
    const t = c.getTarget(new THREE.Vector3());
    const hiddenIds = await model.getItemsByVisibility(false);
    const hidden = hiddenIds.length ? (await model.getGuidsByLocalIds(hiddenIds)).filter((g): g is string => !!g) : [];
    return { camera: { position: [p.x, p.y, p.z], target: [t.x, t.y, t.z] }, hidden };
  }

  async restoreView(view: ViewSnapshot): Promise<void> {
    const model = this.requireModel();
    await model.resetVisible();
    if (view.hidden.length) await model.setVisible(await this.localIds(view.hidden), false);
    if (view.camera) {
      const [px, py, pz] = view.camera.position;
      const [tx, ty, tz] = view.camera.target;
      await this.world.camera.controls.setLookAt(px, py, pz, tx, ty, tz, false);
    }
    await this.fragments.core.update(true);
  }

  async hide(globalIds: readonly string[]): Promise<void> {
    await this.requireModel().setVisible(await this.localIds(globalIds), false);
    await this.fragments.core.update(true);
  }

  async isolate(globalIds: readonly string[]): Promise<void> {
    const model = this.requireModel();
    await model.setVisible(undefined, false);
    await model.setVisible(await this.localIds(globalIds), true);
    await this.fragments.core.update(true);
  }

  async showAll(): Promise<void> {
    await this.requireModel().resetVisible();
    await this.fragments.core.update(true);
  }

  async fit(globalIds?: readonly string[]): Promise<void> {
    if (!this.model) return;
    const ids = globalIds?.length ? await this.localIds(globalIds) : [];
    await this.world.camera.fitToItems(ids.length ? { [this.model.modelId]: new Set(ids) } : undefined);
    if (ids.length) {
      // A thin element fits from a few centimetres away, often from inside the building: step back, look down a bit.
      const c = this.world.camera.controls;
      const pos = c.getPosition(new THREE.Vector3());
      const target = c.getTarget(new THREE.Vector3());
      const dir = pos.clone().sub(target);
      if (dir.lengthSq() < 1e-9) dir.set(1, 1, 1);
      dir.normalize();
      dir.y = Math.max(dir.y, 0.35);
      dir.normalize();
      const distance = Math.max(pos.distanceTo(target), MIN_FOCUS_DISTANCE);
      const p = target.clone().add(dir.multiplyScalar(distance));
      await c.setLookAt(p.x, p.y, p.z, target.x, target.y, target.z, false);
    }
    await this.fragments.core.update(true);
  }

  async xray(globalIds: readonly string[] | null): Promise<void> {
    const model = this.requireModel();
    await model.resetOpacity(undefined);
    this.xrayKeep = null;
    // Resetting the opacity drops the colour highlights (selection, AI, task or service colours): paint them again
    // before the rest is made faint, so a coloured element outside `globalIds` keeps its colour, see-through.
    await this.repaint([...this.taskColors.keys(), ...this.selectedIds, ...this.aiIds]);
    this.xrayGids = [];
    if (globalIds?.length) {
      const keep = new Set(await this.localIds(globalIds));
      this.xrayKeep = keep;
      const others = (await this.geometryIds()).filter((id) => !keep.has(id));
      if (others.length) await model.setOpacity(others, XRAY_OPACITY);
      this.xrayGids = [...globalIds];
    }
    await this.fragments.core.update(true);
  }

  getXray(): string[] {
    return [...this.xrayGids];
  }

  async isVisible(globalIds: readonly string[]): Promise<boolean[]> {
    const model = this.requireModel();
    // getVisible() skips ids without geometry, so derive visibility from the hidden set instead.
    const hidden = new Set(await model.getItemsByVisibility(false));
    const ids = await model.getLocalIdsByGuids([...globalIds]);
    return ids.map((id) => id !== null && !hidden.has(id));
  }

  async getNames(globalIds: readonly string[]): Promise<(string | null)[]> {
    const model = this.requireModel();
    const ids = await model.getLocalIdsByGuids([...globalIds]);
    const valid = ids.filter((x): x is number => x !== null);
    const data = valid.length
      ? await model.getItemsData(valid, { attributesDefault: false, attributes: ["Name"], relationsDefault: { attributes: false, relations: false } })
      : [];
    const byId = new Map(valid.map((id, i) => [id, data[i]]));
    return ids.map((id) => {
      const a = id === null ? undefined : byId.get(id)?.Name;
      return a && !Array.isArray(a) && a.value != null ? String(a.value) : null;
    });
  }

  async listGlobalIds(): Promise<string[]> {
    const model = this.requireModel();
    const items = await model.getItemsWithGeometry();
    const ids = (await Promise.all(items.map((i) => i.getLocalId()))).filter((x): x is number => x !== null);
    const guids = await model.getGuidsByLocalIds(ids);
    return guids.filter((g): g is string => !!g);
  }

  async spatialTree(): Promise<SpatialNode | null> {
    const model = this.requireModel();
    const root = await model.getSpatialStructure();
    const ids: number[] = [];
    const collect = (n: FRAGS.SpatialTreeItem) => {
      if (n.localId !== null) ids.push(n.localId);
      n.children?.forEach(collect);
    };
    collect(root);
    const [guids, data] = await Promise.all([
      model.getGuidsByLocalIds(ids),
      model.getItemsData(ids, { attributesDefault: false, attributes: ["Name"], relationsDefault: { attributes: false, relations: false } }),
    ]);
    const byId = new Map<number, { globalId: string | null; name: string | null }>();
    ids.forEach((id, i) => {
      const a = data[i]?.Name;
      byId.set(id, { globalId: guids[i] ?? null, name: a && !Array.isArray(a) && a.value != null ? String(a.value) : null });
    });
    return convertThatOpenTree(root, (id) => byId.get(id) ?? { globalId: null, name: null });
  }

  async unload(): Promise<void> {
    await this.unloadCurrent();
    await this.fragments.core.update(true);
  }

  async dispose(): Promise<void> {
    await this.unloadCurrent();
    this.components?.dispose();
  }
}
