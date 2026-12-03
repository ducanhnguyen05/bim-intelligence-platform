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
import type { ElementInfo, LoadResult, ProgressFn, SpatialNode, ViewerEngine } from "./ViewerEngine";
import { readIfcSchema } from "../ifc/header";
import { convertThatOpenTree, normalizeThatOpenItem } from "./thatopen-normalize";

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

const HIGHLIGHT: FRAGS.MaterialDefinition = {
  color: new THREE.Color("#f59e0b"),
  renderedFaces: FRAGS.RenderedFaces.TWO,
  opacity: 1,
  transparent: false,
};

export class ThatOpenEngine implements ViewerEngine {
  readonly name: string;
  private readonly opts: Required<ThatOpenOptions>;
  private components!: OBC.Components;
  private world!: OBC.SimpleWorld<OBC.SimpleScene, OBC.OrthoPerspectiveCamera, OBC.SimpleRenderer>;
  private fragments!: OBC.FragmentsManager;
  private loader!: OBC.IfcLoader;
  private model: FRAGS.FragmentsModel | null = null;
  private modelCounter = 0;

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

  async select(globalIds: readonly string[]): Promise<void> {
    const model = this.requireModel();
    await model.resetHighlight();
    const ids = await this.localIds(globalIds);
    if (ids.length) await model.highlight(ids, HIGHLIGHT);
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
    await this.fragments.core.update(true);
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
