/**
 * ViewerEngine adapter for ifc-lite (Rust/WASM parser + geometry, MPL-2.0) rendered with three.js.
 *
 * ifc-lite provides parsing, geometry and property extraction but no viewer components, so
 * camera, picking, highlight and visibility are implemented here on plain three.js.
 */
import * as THREE from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { GeometryProcessor } from "@ifc-lite/geometry";
import {
  IfcParser,
  extractEntityAttributesOnDemand,
  extractAllMaterialsOnDemand,
  extractPropertiesOnDemand,
  extractQuantitiesOnDemand,
  extractTypePropertiesOnDemand,
  extractTypeQuantitiesOnDemand,
  type IfcDataStore,
  type MaterialInfo,
} from "@ifc-lite/parser";
import { RelationshipType } from "@ifc-lite/data";
import type { ElementInfo, LoadResult, PropertyEntry, PropertySet, PropertyValue, SpatialNode, ViewerEngine, ViewSnapshot } from "./ViewerEngine";
import { absent, present } from "./ViewerEngine";
import { readIfcSchema } from "../ifc/header";
import { meshDataToThree } from "./ifclite-mesh";
import { isRenderable } from "./renderable";
import { composedColor } from "../tasks/colors";

const materials = new Map<string, THREE.MeshStandardMaterial>();
const material = (hex: string) => {
  let m = materials.get(hex);
  if (!m) materials.set(hex, (m = new THREE.MeshStandardMaterial({ color: hex, side: THREE.DoubleSide })));
  return m;
};

type Extracted = { name: string; type?: number; value: unknown; values?: string[] };

function toPropValue(p: Extracted): PropertyValue {
  const v = p.value;
  if (v === null || v === undefined) return p.values?.length ? p.values.join(", ") : null;
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") return v;
  return String(v);
}

function materialNames(info: MaterialInfo | null, out: string[]) {
  if (!info) return;
  const add = (n?: string) => n && !out.includes(n) && out.push(n);
  if (info.type === "Material") add(info.name);
  info.layers?.forEach((l) => add(l.materialName));
  info.profiles?.forEach((l) => add(l.materialName));
  info.constituents?.forEach((l) => add(l.materialName));
  info.materials?.forEach((m) => add(m.name));
}

export class IfcLiteEngine implements ViewerEngine {
  readonly name = "ifclite";
  private renderer!: THREE.WebGLRenderer;
  private scene!: THREE.Scene;
  private camera!: THREE.PerspectiveCamera;
  private controls!: OrbitControls;
  private geometry = new GeometryProcessor();
  private store: IfcDataStore | null = null;
  private meshes = new Map<number, THREE.Mesh[]>();
  private originalMaterial = new Map<THREE.Mesh, THREE.Material | THREE.Material[]>();
  private modelRoot = new THREE.Group();
  private raycaster = new THREE.Raycaster();

  async init(container: HTMLElement): Promise<void> {
    this.renderer = new THREE.WebGLRenderer({ antialias: true, logarithmicDepthBuffer: true });
    this.renderer.setPixelRatio(window.devicePixelRatio);
    container.append(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.scene.background = new THREE.Color("#eef1f5");
    this.camera = new THREE.PerspectiveCamera(50, 1, 0.1, 10000);
    this.camera.position.set(25, 20, 25);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.scene.add(new THREE.AmbientLight(0xffffff, 0.7));
    const sun = new THREE.DirectionalLight(0xffffff, 0.9);
    sun.position.set(50, 80, 50);
    this.scene.add(sun, this.modelRoot);
    const resize = () => {
      this.renderer.setSize(container.clientWidth, container.clientHeight);
      this.camera.aspect = container.clientWidth / Math.max(1, container.clientHeight);
      this.camera.updateProjectionMatrix();
    };
    new ResizeObserver(resize).observe(container);
    resize();
    const loop = () => {
      requestAnimationFrame(loop);
      this.renderer.render(this.scene, this.camera);
    };
    loop();
    await this.geometry.init();
  }

  async load(bytes: Uint8Array, _fileName: string): Promise<LoadResult> {
    const t0 = performance.now();
    this.clear();
    const schema = readIfcSchema(bytes);
    // Properties and geometry are separate passes in ifc-lite; run them concurrently.
    const parse = new IfcParser().parseColumnar(bytes.slice().buffer);
    const geom = (async () => {
      for await (const ev of this.geometry.processStreaming(bytes)) {
        if (ev.type === "batch") {
          for (const md of ev.meshes) {
            if (!isRenderable(md.ifcType)) continue;
            const m = meshDataToThree(md);
            this.modelRoot.add(m);
            const list = this.meshes.get(md.expressId) ?? [];
            list.push(m);
            this.meshes.set(md.expressId, list);
          }
        }
      }
    })();
    const [store] = await Promise.all([parse, geom]);
    this.store = store;
    // Second pass: meshes that arrived without ifcType are checked against the parsed model.
    for (const [id, list] of this.meshes) {
      if (isRenderable(store.entities.getTypeName(id))) continue;
      for (const m of list) {
        this.modelRoot.remove(m);
        m.geometry.dispose();
        (m.material as THREE.Material).dispose();
      }
      this.meshes.delete(id);
    }
    const loadMs = performance.now() - t0;
    await this.fit();
    return { elementCount: this.meshes.size, schema, loadMs };
  }

  private clear() {
    for (const m of this.originalMaterial.keys()) m.material = this.originalMaterial.get(m)!;
    this.originalMaterial.clear();
    this.selectedGids = new Set();
    this.taskColors = {};
    this.aiGids = new Set();
    this.xrayGids = [];
    this.modelRoot.traverse((o) => {
      if (o instanceof THREE.Mesh) {
        o.geometry.dispose();
        (Array.isArray(o.material) ? o.material : [o.material]).forEach((mat) => mat.dispose());
      }
    });
    this.modelRoot.clear();
    this.meshes.clear();
    this.store = null;
  }

  private requireStore(): IfcDataStore {
    if (!this.store) throw new Error("No model loaded");
    return this.store;
  }

  private idOf(globalId: string): number | null {
    const id = this.requireStore().entities.getExpressIdByGlobalId(globalId);
    return id && id > 0 ? id : null;
  }

  async pickAt(clientX: number, clientY: number): Promise<string | null> {
    const rect = this.renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(((clientX - rect.left) / rect.width) * 2 - 1, -((clientY - rect.top) / rect.height) * 2 + 1);
    this.raycaster.setFromCamera(ndc, this.camera);
    const hit = this.raycaster.intersectObjects(this.modelRoot.children, false).find((h) => h.object.visible);
    if (!hit) return null;
    const gid = this.requireStore().entities.getGlobalId(hit.object.userData.expressId);
    return gid || null;
  }

  async getElementInfo(globalId: string): Promise<ElementInfo | null> {
    const store = this.requireStore();
    const id = this.idOf(globalId);
    if (id === null) return null;
    const attrs = extractEntityAttributesOnDemand(store, id);
    const f = (s: string | undefined) => (s ? present(s) : absent<string>());
    const toSets = (sets: Array<{ name: string; properties: Extracted[] }>, source: "instance" | "type"): PropertySet[] =>
      sets.map((s) => ({ name: s.name, source, properties: s.properties.map((p): PropertyEntry => ({ name: p.name, value: toPropValue(p) })) }));
    const toQtos = (sets: Array<{ name: string; quantities: Array<{ name: string; value: number }> }>, source: "instance" | "type"): PropertySet[] =>
      sets.map((s) => ({ name: s.name, source, properties: s.quantities.map((q) => ({ name: q.name, value: q.value })) }));

    const typeProps = extractTypePropertiesOnDemand(store, id);
    const typeQtos = extractTypeQuantitiesOnDemand(store, id);
    const psets = [
      ...toSets(extractPropertiesOnDemand(store, id) as never, "instance"),
      ...toSets((typeProps?.properties ?? []) as never, "type"),
    ];
    const qtos = [
      ...toQtos(extractQuantitiesOnDemand(store, id) as never, "instance"),
      ...toQtos(((typeQtos as { quantities?: unknown } | null)?.quantities ?? []) as never, "type"),
    ];
    const materials: string[] = [];
    // extractMaterialsOnDemand returns only the first association; some exporters attach two
    // (e.g. a layer set plus a plain IfcMaterial), so collect every association.
    extractAllMaterialsOnDemand(store, id).forEach((m) => materialNames(m, materials));
    if (typeProps?.typeId) extractAllMaterialsOnDemand(store, typeProps.typeId).forEach((m) => materialNames(m, materials));

    // Direct spatial containment (IfcRelContainedInSpatialStructure), element -> container.
    const containerId = store.relationships.getRelated(id, RelationshipType.ContainsElements, "inverse")[0];
    const container = containerId
      ? present({ ifcClass: store.entities.getTypeName(containerId).toUpperCase(), name: store.entities.getName(containerId) || null })
      : absent<{ ifcClass: string; name: string | null }>();

    return {
      globalId: f(attrs.globalId),
      ifcClass: f(store.entities.getTypeName(id)?.toUpperCase()),
      name: f(attrs.name),
      description: f(attrs.description),
      psets,
      qtos,
      materials,
      container,
    };
  }

  private selectedGids = new Set<string>();
  private taskColors: Record<string, string> = {};
  private aiGids = new Set<string>();
  private xrayGids: string[] = [];

  /** Selection over AI highlight over task colour over the element's own material (as in the That Open engine). */
  private repaint(gids: Iterable<string>) {
    for (const g of new Set(gids)) {
      const color = composedColor(this.selectedGids.has(g), this.aiGids.has(g), this.taskColors[g]);
      for (const m of this.meshesFor([g])) {
        if (!this.originalMaterial.has(m)) this.originalMaterial.set(m, m.material);
        m.material = color ? material(color) : this.originalMaterial.get(m)!;
      }
    }
  }

  async select(globalIds: readonly string[]): Promise<void> {
    const changed = [...this.selectedGids, ...globalIds];
    this.selectedGids = new Set(globalIds);
    this.repaint(changed);
  }

  async setTaskColors(colors: Readonly<Record<string, string>>): Promise<void> {
    const changed = [...Object.keys(this.taskColors), ...Object.keys(colors)];
    this.taskColors = Object.fromEntries(Object.entries(colors).filter(([g]) => this.idOf(g) !== null));
    this.repaint(changed);
  }

  getTaskColors(): Record<string, string> {
    return { ...this.taskColors };
  }

  async setAiHighlight(globalIds: readonly string[] | null): Promise<void> {
    const next = new Set((globalIds ?? []).filter((g) => this.meshesFor([g]).length > 0));
    const changed = [...this.aiGids, ...next];
    this.aiGids = next;
    this.repaint(changed);
  }

  getAiHighlight(): string[] {
    return [...this.aiGids];
  }

  async captureView(): Promise<ViewSnapshot> {
    const store = this.requireStore();
    const hidden: string[] = [];
    for (const [id, list] of this.meshes) {
      if (list.length && list.every((m) => !m.visible)) hidden.push(store.entities.getGlobalId(id));
    }
    const p = this.camera.position;
    const t = this.controls.target;
    return { camera: { position: [p.x, p.y, p.z], target: [t.x, t.y, t.z] }, hidden: hidden.filter(Boolean) };
  }

  async restoreView(view: ViewSnapshot): Promise<void> {
    this.modelRoot.children.forEach((c) => (c.visible = true));
    this.meshesFor(view.hidden).forEach((m) => (m.visible = false));
    if (view.camera) {
      this.camera.position.set(...view.camera.position);
      this.controls.target.set(...view.camera.target);
      this.camera.updateProjectionMatrix();
      this.controls.update();
    }
  }

  private meshesFor(globalIds: readonly string[]): THREE.Mesh[] {
    return globalIds.flatMap((g) => {
      const id = this.idOf(g);
      return (id !== null && this.meshes.get(id)) || [];
    });
  }

  async hide(globalIds: readonly string[]): Promise<void> {
    this.meshesFor(globalIds).forEach((m) => (m.visible = false));
  }

  async isolate(globalIds: readonly string[]): Promise<void> {
    this.modelRoot.children.forEach((c) => (c.visible = false));
    this.meshesFor(globalIds).forEach((m) => (m.visible = true));
  }

  async showAll(): Promise<void> {
    this.modelRoot.children.forEach((c) => (c.visible = true));
  }

  async fit(globalIds?: readonly string[]): Promise<void> {
    const box = new THREE.Box3();
    const objs = globalIds?.length ? this.meshesFor(globalIds) : this.modelRoot.children;
    objs.forEach((c) => c.visible && box.expandByObject(c));
    if (box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3()).length();
    this.camera.near = Math.max(size / 1000, 0.01);
    this.camera.far = size * 100;
    this.camera.position.copy(center).add(new THREE.Vector3(1, 0.8, 1).normalize().multiplyScalar(size));
    this.camera.updateProjectionMatrix();
    this.controls.target.copy(center);
    this.controls.update();
  }

  /** The benchmark engine records see-through but does not draw it (the product engine is That Open). */
  async xray(globalIds: readonly string[] | null): Promise<void> {
    this.xrayGids = [...(globalIds ?? [])];
  }

  getXray(): string[] {
    return [...this.xrayGids];
  }

  async isVisible(globalIds: readonly string[]): Promise<boolean[]> {
    return globalIds.map((g) => {
      const id = this.idOf(g);
      const list = id === null ? undefined : this.meshes.get(id);
      return !!list?.length && list.some((m) => m.visible);
    });
  }

  async getNames(globalIds: readonly string[]): Promise<(string | null)[]> {
    const store = this.requireStore();
    return globalIds.map((g) => {
      const id = this.idOf(g);
      return id === null ? null : store.entities.getName(id) || null;
    });
  }

  async listGlobalIds(): Promise<string[]> {
    const store = this.requireStore();
    return [...this.meshes.keys()].map((id) => store.entities.getGlobalId(id)).filter(Boolean);
  }

  async spatialTree(): Promise<SpatialNode | null> {
    const store = this.requireStore();
    const root = store.spatialHierarchy?.project;
    if (!root) return null;
    type N = { expressId: number; name: string; children: N[]; elements: number[] };
    const convert = (n: N): SpatialNode => ({
      ifcClass: store.entities.getTypeName(n.expressId)?.toUpperCase() ?? null,
      name: n.name || null,
      globalId: store.entities.getGlobalId(n.expressId) || null,
      children: n.children.map(convert),
      elements: n.elements
        .map((id) => ({ globalId: store.entities.getGlobalId(id), ifcClass: store.entities.getTypeName(id)?.toUpperCase() ?? null }))
        .filter((e) => !!e.globalId),
    });
    return convert(root as unknown as N);
  }

  async unload(): Promise<void> {
    this.clear();
  }

  async dispose(): Promise<void> {
    this.clear();
    this.renderer.dispose();
  }
}
