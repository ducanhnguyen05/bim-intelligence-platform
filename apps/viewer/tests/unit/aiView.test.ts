import { describe, expect, it } from "vitest";
import { AiView } from "../../src/assistant/viewerActions";
import type { Target } from "../../src/assistant/api";
import type { ViewSnapshot } from "../../src/engine/ViewerEngine";
import { AI_HIGHLIGHT_COLOR, SELECTION_COLOR, composedColor } from "../../src/tasks/colors";

/** The engine calls AiView makes, on a model with elements a, b, c (c has no geometry). */
class FakeEngine {
  hidden = new Set<string>();
  ai: string[] = [];
  camera: ViewSnapshot["camera"] = { position: [10, 10, 10], target: [0, 0, 0] };
  calls: string[] = [];
  async setAiHighlight(ids: readonly string[] | null) {
    this.calls.push(`ai:${(ids ?? []).join(",")}`);
    this.ai = (ids ?? []).filter((g) => g !== "c");
  }
  getAiHighlight() {
    return [...this.ai];
  }
  async isolate(ids: readonly string[]) {
    this.calls.push(`isolate:${ids.join(",")}`);
    this.hidden = new Set(["a", "b", "c"].filter((g) => !ids.includes(g)));
  }
  async fit(ids?: readonly string[]) {
    this.calls.push(`fit:${(ids ?? []).join(",")}`);
    this.camera = { position: [1, 1, 1], target: [0.5, 0.5, 0.5] };
  }
  async captureView(): Promise<ViewSnapshot> {
    return { camera: this.camera, hidden: [...this.hidden] };
  }
  async restoreView(v: ViewSnapshot) {
    this.hidden = new Set(v.hidden);
    if (v.camera) this.camera = v.camera;
  }
}

const target = (gid: string, version = "v2"): Target => ({ ref: `E${gid}`, model: "m", version, global_id: gid });

function setup(open: string | null = "v2") {
  const eng = new FakeEngine();
  const view = new AiView({ engine: () => eng as never, openVersion: () => open });
  return { eng, view };
}

describe("appearance precedence", () => {
  it("is selection > AI highlight > task colour > own material", () => {
    expect(composedColor(true, true, "#d32f2f")).toBe(SELECTION_COLOR);
    expect(composedColor(false, true, "#d32f2f")).toBe(AI_HIGHLIGHT_COLOR);
    expect(composedColor(false, false, "#d32f2f")).toBe("#d32f2f");
    expect(composedColor(false, false, undefined)).toBeUndefined();
    expect(new Set([SELECTION_COLOR, AI_HIGHLIGHT_COLOR, "#d32f2f", "#f59e0b", "#2e7d32", "#7b1fa2"]).size).toBe(6);
  });
});

describe("AI view actions", () => {
  it("highlight keeps visibility and camera; restore returns to the first recorded view", async () => {
    const { eng, view } = setup();
    eng.hidden = new Set(["b"]); // the user had hidden b before asking
    const r = await view.apply("highlight", [target("a"), target("c")]);
    expect(r.shown).toEqual(["a"]); // c has no geometry
    expect(eng.hidden).toEqual(new Set(["b"]));
    await view.apply("isolate", [target("a")]);
    expect(eng.hidden).toEqual(new Set(["b", "c"]));
    expect(view.state.canRestore).toBe(true);
    await view.restore();
    expect(eng.ai).toEqual([]);
    expect(eng.hidden).toEqual(new Set(["b"])); // the view before the *first* AI action
    expect(eng.camera).toEqual({ position: [10, 10, 10], target: [0, 0, 0] });
    expect(view.state).toEqual({ highlighted: [], canRestore: false });
  });

  it("clear removes the layer and the AI's visibility changes but keeps the camera", async () => {
    const { eng, view } = setup();
    await view.apply("isolate", [target("b")]);
    await view.clear();
    expect(eng.ai).toEqual([]);
    expect(eng.hidden).toEqual(new Set());
    expect(eng.camera).toEqual({ position: [1, 1, 1], target: [0.5, 0.5, 0.5] });
  });

  it("focus fits the camera without hiding anything", async () => {
    const { eng, view } = setup();
    await view.apply("focus", [target("a")]);
    expect(eng.calls).toEqual(["ai:a", "fit:a"]);
    expect(eng.hidden).toEqual(new Set());
  });

  it("never applies targets of another version, or when no saved model is open", async () => {
    const { eng, view } = setup();
    const r = await view.apply("highlight", [target("a", "v1")]);
    expect(r.shown).toEqual([]) ;
    expect(r.elsewhere).toHaveLength(1);
    expect(eng.calls).toEqual([]);
    const none = setup(null);
    expect((await none.view.apply("highlight", [target("a")])).shown).toEqual([]);
    expect(none.eng.calls).toEqual([]);
  });

  it("forgets everything when the model changes", async () => {
    const { view } = setup();
    const states: number[] = [];
    view.subscribe((s) => states.push(s.highlighted.length));
    await view.apply("highlight", [target("a"), target("b")]);
    view.reset();
    expect(view.state).toEqual({ highlighted: [], canRestore: false });
    expect(states).toEqual([2, 0]);
  });
});
