/**
 * Engine-neutral contract for a browser IFC viewer.
 *
 * Both candidate libraries (That Open, ifc-lite) are wrapped behind this interface so the
 * comparison is fair and the UI never depends on a specific library. Elements are always
 * addressed by IFC GlobalId at this boundary; engine-internal ids stay inside the adapter.
 */

/** A value that may be missing from the IFC file. Never replaced with a guess. */
export type Field<T> = { status: "present"; value: T } | { status: "absent" };

export const present = <T>(value: T): Field<T> => ({ status: "present", value });
export const absent = <T = never>(): Field<T> => ({ status: "absent" });

export type PropertyValue = string | number | boolean | null;

export interface PropertyEntry {
  name: string;
  value: PropertyValue;
  /** IFC value type when known, e.g. IFCLABEL, IFCLENGTHMEASURE. */
  valueType?: string;
}

export interface PropertySet {
  name: string;
  /** "instance" = defined on the element, "type" = inherited from its type object. */
  source: "instance" | "type";
  properties: PropertyEntry[];
}

export interface SpatialContainer {
  ifcClass: string;
  name: string | null;
}

export interface ElementInfo {
  globalId: Field<string>;
  ifcClass: Field<string>;
  name: Field<string>;
  description: Field<string>;
  /** Empty array = no property sets found for this element. */
  psets: PropertySet[];
  /** Quantity sets (IfcElementQuantity). Empty array = none found. */
  qtos: PropertySet[];
  /** Material names, de-duplicated, in file order. Empty array = none found. */
  materials: string[];
  /** Direct spatial container (usually an IfcBuildingStorey). */
  container: Field<SpatialContainer>;
}

export interface LoadResult {
  /** Number of elements that have geometry. */
  elementCount: number;
  /** IFC schema from the file header, e.g. IFC2X3, IFC4, IFC4X3_ADD2. */
  schema: string | null;
  /** Wall-clock time from receiving the bytes until the model is ready to inspect. */
  loadMs: number;
}

/** An element listed under a spatial node (by IFC class, name fetched on demand). */
export interface TreeElement {
  globalId: string;
  ifcClass: string | null;
}

export interface SpatialNode {
  ifcClass: string | null;
  name: string | null;
  globalId: string | null;
  /** Spatial children (site, building, storey, space, facility part ...). */
  children: SpatialNode[];
  /** Elements contained directly in this node, including their decomposed parts. */
  elements: TreeElement[];
}

/** What captureView() records and restoreView() puts back: the camera and which elements are hidden. */
export interface ViewSnapshot {
  camera: { position: [number, number, number]; target: [number, number, number] } | null;
  /** GlobalIds hidden at capture time (an empty list: everything visible). */
  hidden: string[];
}

/** Load progress: fraction in [0, 1] when known, plus a short stage label. */
export type ProgressFn = (fraction: number | null, stage: string) => void;

export interface ViewerEngine {
  readonly name: string;
  init(container: HTMLElement): Promise<void>;
  /** Loads one model, replacing any previous model. Bytes never leave the browser. */
  load(bytes: Uint8Array, fileName: string, onProgress?: ProgressFn): Promise<LoadResult>;
  /** Returns the GlobalId of the element under the given client coordinates, or null. */
  pickAt(clientX: number, clientY: number): Promise<string | null>;
  getElementInfo(globalId: string): Promise<ElementInfo | null>;
  /**
   * Highlights exactly these elements (an empty list clears the selection). Selection is temporary and drawn over
   * task colours; deselecting an element restores its task colour.
   */
  select(globalIds: readonly string[]): Promise<void>;
  /**
   * Replaces the persistent task colours: GlobalId -> CSS hex colour. Elements not listed keep their own material.
   * Independent of selection and visibility.
   */
  setTaskColors(colors: Readonly<Record<string, string>>): Promise<void>;
  /** The task colours currently applied (GlobalIds without geometry in this model are left out). */
  getTaskColors(): Record<string, string>;
  /**
   * The AI highlight layer (v0.5.0): these elements are drawn in the AI highlight colour; null or [] removes the
   * layer. Precedence of appearance: selection > AI highlight > task colour > the element's own material, so
   * removing the layer shows whatever is underneath again. GlobalIds without geometry are ignored.
   */
  setAiHighlight(globalIds: readonly string[] | null): Promise<void>;
  /** The AI-highlighted GlobalIds that are drawn (those with geometry in this model). */
  getAiHighlight(): string[];
  /** The camera and the hidden elements, for restoreView(). */
  captureView(): Promise<ViewSnapshot>;
  restoreView(view: ViewSnapshot): Promise<void>;
  hide(globalIds: readonly string[]): Promise<void>;
  isolate(globalIds: readonly string[]): Promise<void>;
  showAll(): Promise<void>;
  /**
   * Fits the camera to the given elements, or to the whole model when omitted/empty. For given elements the camera
   * keeps a few metres away and looks slightly down, so a thin element (a window, a door) is framed with its context.
   */
  fit(globalIds?: readonly string[]): Promise<void>;
  /**
   * See-through (v0.6.0 CP2): every element except these is drawn faint, so an element inside the building is not
   * hidden by the walls in front of it. null or [] draws everything normally again. Colours and selection are kept.
   */
  xray(globalIds: readonly string[] | null): Promise<void>;
  /** The elements kept solid while see-through is on ([] = off). */
  getXray(): string[];
  /** Visibility per GlobalId (false = hidden or unknown). */
  isVisible(globalIds: readonly string[]): Promise<boolean[]>;
  /** Name attribute per GlobalId (null = absent). Used to label tree entries lazily. */
  getNames(globalIds: readonly string[]): Promise<(string | null)[]>;
  /** All GlobalIds of elements with geometry (used for tests and benchmarks). */
  listGlobalIds(): Promise<string[]>;
  spatialTree(): Promise<SpatialNode | null>;
  /** Removes the loaded model, if any, and frees its memory. The engine stays ready for the next load. */
  unload(): Promise<void>;
  dispose(): Promise<void>;
}
