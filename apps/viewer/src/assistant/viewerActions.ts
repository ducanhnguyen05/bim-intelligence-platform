/**
 * AI-controlled 3D view actions (v0.5.0 CP2). Nothing here runs on its own: every action starts from a click by the
 * user, on targets the server has just re-resolved and re-authorized (POST .../assistant/targets/).
 *
 * - Highlight: the AI layer (indigo) on the targets; visibility and camera stay as they are.
 * - Isolate: the AI layer, only the targets visible, camera fitted to them.
 * - Focus: the AI layer, camera fitted to the targets; visibility unchanged.
 * - Clear: removes the AI layer and puts back the visibility from before the first AI action; the camera, the task
 *   colours and the selection stay.
 * - Restore: removes the AI layer and returns to the view (camera and visibility) from before the first AI action.
 * The first AI action records the view; later actions replace the AI layer but keep that first record. A model
 * change (unload, another model or version, sign-out, project switch) forgets both: reset().
 */
import type { ViewerEngine, ViewSnapshot } from "../engine/ViewerEngine";
import type { Target, ViewerActionType } from "./api";

export interface AiViewHost {
  engine(): ViewerEngine | null;
  /** The id of the saved model version open in the 3D view, or null (no model, or a local file). */
  openVersion(): string | null;
}

export interface Applied {
  action: ViewerActionType;
  /** GlobalIds drawn in the AI layer. */
  shown: string[];
  /** Targets in another model or version than the one open (not applied). */
  elsewhere: Target[];
}

type Listener = (state: { highlighted: string[]; canRestore: boolean }) => void;

export class AiView {
  private saved: ViewSnapshot | null = null;
  private highlighted: string[] = [];
  private listeners = new Set<Listener>();
  /** Incremented by reset(): an action that started before a reset does not apply its result. */
  private seq = 0;

  constructor(private host: AiViewHost) {}

  subscribe(l: Listener): () => void {
    this.listeners.add(l);
    return () => this.listeners.delete(l);
  }

  get state() {
    return { highlighted: [...this.highlighted], canRestore: this.saved !== null };
  }

  private emit() {
    const s = this.state;
    for (const l of [...this.listeners]) l(s);
  }

  async apply(action: ViewerActionType, targets: readonly Target[]): Promise<Applied> {
    const eng = this.host.engine();
    const version = this.host.openVersion();
    const here = targets.filter((t) => version !== null && t.version === version);
    const elsewhere = targets.filter((t) => version === null || t.version !== version);
    if (!eng || !here.length) return { action, shown: [], elsewhere };
    const seq = this.seq;
    const gids = [...new Set(here.map((t) => t.global_id))];
    const saved = this.saved ?? (await eng.captureView());
    if (seq !== this.seq) return { action, shown: [], elsewhere: [...targets] };
    this.saved = saved;
    await eng.setAiHighlight(gids);
    if (action === "isolate") {
      await eng.isolate(gids);
      await eng.fit(gids);
    } else if (action === "focus") {
      await eng.fit(gids);
    }
    this.highlighted = eng.getAiHighlight();
    this.emit();
    return { action, shown: [...this.highlighted], elsewhere };
  }

  /** Removes the AI layer and the AI's visibility changes; keeps the camera. */
  async clear(): Promise<void> {
    const eng = this.host.engine();
    if (eng && this.host.openVersion() !== null) {
      await eng.setAiHighlight(null);
      if (this.saved) await eng.restoreView({ camera: null, hidden: this.saved.hidden });
    }
    this.highlighted = [];
    this.saved = null;
    this.emit();
  }

  /** Returns to the view from before the first AI action. */
  async restore(): Promise<void> {
    const eng = this.host.engine();
    if (eng && this.host.openVersion() !== null) {
      await eng.setAiHighlight(null);
      if (this.saved) await eng.restoreView(this.saved);
    }
    this.highlighted = [];
    this.saved = null;
    this.emit();
  }

  /** The model was closed or replaced: forget the layer and the recorded view (the engine already dropped them). */
  reset(): void {
    this.seq++;
    if (!this.highlighted.length && !this.saved) return;
    this.highlighted = [];
    this.saved = null;
    this.emit();
  }
}
