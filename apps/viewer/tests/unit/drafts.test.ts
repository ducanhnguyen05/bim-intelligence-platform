import { afterEach, describe, expect, it, vi } from "vitest";
import type { Outcome } from "../../src/assistant/api";
import { Drafts, kindLabel, needsRows, stateGroup } from "../../src/assistant/drafts";
import { setLang, t } from "../../src/i18n";

const op = (over: Partial<Outcome> = {}): Outcome => ({
  n: 1,
  kind: "create_task",
  state: "needs_input",
  target: null,
  words: "the selected wall",
  proposal: null,
  draft: 1,
  missing: ["title"],
  suggestions: [],
  candidates: [],
  choice: null,
  reason: null,
  detail: {},
  changes: [],
  summary: {},
  ...over,
});

const noHost = { send: () => undefined, busy: () => false };

afterEach(() => {
  setLang("en");
  vi.useRealTimers();
});

describe("requested changes and drafts (CP3.1)", () => {
  it("groups the server's outcome states", () => {
    expect(stateGroup("prepared")).toBe("ready");
    expect(stateGroup("already_pending")).toBe("ready");
    expect(stateGroup("needs_input")).toBe("waiting");
    expect(stateGroup("choose")).toBe("waiting");
    for (const s of ["not_permitted", "not_found", "invalid", "unsupported", "too_many", "unclear"] as const) expect(stateGroup(s)).toBe("refused");
    expect(stateGroup("cancelled")).toBe("neutral");
  });

  it("shows rows for several changes or one that waits, not for one finished change", () => {
    expect(needsRows({ operations: [] })).toBe(false);
    expect(needsRows({})).toBe(false); // a read-only answer
    expect(needsRows({ operations: [op({ state: "prepared", draft: null, proposal: "p1", missing: [] })] })).toBe(false);
    expect(needsRows({ operations: [op({ state: "not_permitted", draft: null, missing: [] })] })).toBe(false);
    expect(needsRows({ operations: [op()] })).toBe(true);
    expect(needsRows({ operations: [op({ state: "choose", missing: [], candidates: [{ ref: "T1", label: "Hang door G-01" }] })] })).toBe(true);
    const ready = op({ state: "prepared", draft: null, proposal: "p1", missing: [] });
    expect(needsRows({ operations: [ready, { ...ready, n: 2, state: "not_permitted", proposal: null }] })).toBe(true);
  });

  it("offers a draft's controls only while the server lists it as open and it has not expired", () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-05T10:00:00Z"));
    const d = new Drafts(noHost);
    expect(d.isOpen(1)).toBe(false);
    d.update([{ id: 2, kind: "create_task", missing: ["title"], choice: null, expires_in: 900 }]);
    expect(d.isOpen(2)).toBe(true);
    expect(d.isOpen(1)).toBe(false); // an older draft: its controls are gone, ids are never reused
    expect(d.isOpen(null)).toBe(false);
    vi.setSystemTime(new Date("2026-12-05T10:15:01Z"));
    expect(d.isOpen(2)).toBe(false); // the server drops it too; a click would get draft_expired
    d.update([{ id: 3, kind: "update_task", missing: ["comment"], choice: null, expires_in: 900 }]);
    expect(d.isOpen(3)).toBe(true);
    d.drop(3); // the server said draft_expired
    expect(d.isOpen(3)).toBe(false);
    d.update([{ id: 4, kind: "reserve_material", missing: ["quantity"], choice: null, expires_in: 900 }]);
    d.clear(); // the conversation was cleared or reset: its drafts go with it
    expect(d.isOpen(4)).toBe(false);
  });

  it("labels suggestions as AI-generated and translates the new controls", () => {
    expect(t("op.ai")).toBe("AI-generated suggestion");
    expect(t("op.draft.hint")).toContain("Not a proposal");
    expect(t("op.suggest.comment")).toContain("only if it is true");
    expect(kindLabel("create_task")).toBe("New task");
    expect(kindLabel("other")).toBe("Other change");
    expect(t("ai.err.draft_expired")).toBe("This draft is no longer open. Ask again.");
    setLang("fi");
    expect(t("op.ai")).toBe("Tekoälyn ehdotus");
    expect(t("op.accept")).toBe("Hyväksy");
    expect(t("op.cancel")).toBe("Peru luonnos");
    expect(t("op.state.needs_input")).toBe("Tarvitsee tietoja");
    expect(kindLabel("reserve_material")).toBe("Materiaalin varaus");
  });
});
