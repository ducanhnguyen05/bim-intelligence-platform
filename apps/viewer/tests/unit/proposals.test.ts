import { afterEach, describe, expect, it } from "vitest";
import type { ProposalCard } from "../../src/assistant/api";
import type { ReservationPreview } from "../../src/assistant/api";
import { errorText, fieldValue, remaining, reservationRows, shownState, unitLabel } from "../../src/assistant/proposals";
import { setLang, t } from "../../src/i18n";

const card = (over: Partial<ProposalCard> = {}): ProposalCard =>
  ({
    id: "p1",
    kind: "update_task",
    state: "pending",
    sequence: 1,
    created_at: "2026-12-04T10:00:00Z",
    expires_at: "2026-12-04T10:15:00Z",
    seconds_left: 900,
    failure_code: null,
    stale: false,
    decided_at: null,
    result: null,
    preview: { task: { title: "Hang door G-01", status: "not_started", element: "x", element_name: "Door G-01" }, changes: [], comment: null, warnings: [] },
    ...over,
  }) as ProposalCard;

afterEach(() => setLang("en"));

describe("proposal cards", () => {
  it("formats the countdown and never shows a negative time", () => {
    expect(remaining(900)).toBe("15:00");
    expect(remaining(61.9)).toBe("1:01");
    expect(remaining(-5)).toBe("0:00");
  });

  it("shows the server's state, refined by the countdown and a request in progress", () => {
    expect(shownState(card(), 10)).toBe("pending");
    expect(shownState(card(), 0)).toBe("expired"); // Confirm is no longer offered; the server decides
    expect(shownState(card(), 10, "confirm")).toBe("confirming");
    expect(shownState(card(), 10, "reject")).toBe("rejecting");
    expect(shownState(card({ state: "confirmed" }), 0)).toBe("confirmed");
    expect(shownState(card({ state: "failed", failure_code: "stale", stale: true }), 0)).toBe("stale");
    expect(shownState(card({ state: "failed", failure_code: "insufficient_stock" }), 0)).toBe("failed");
    expect(shownState(card({ state: "expired" }), 100)).toBe("expired");
  });

  it("names empty values and translates statuses and priorities, but keeps stored text", () => {
    expect(fieldValue("assignee", null)).toBe("unassigned");
    expect(fieldValue("deadline", null)).toBe("not set");
    expect(fieldValue("status", "in_progress")).toBe("In progress");
    expect(fieldValue("priority", "high")).toBe("high");
    expect(fieldValue("title", "Hang door G-01")).toBe("Hang door G-01");
    setLang("fi");
    expect(fieldValue("status", "blocked")).toBe("Estetty");
    expect(fieldValue("priority", "high")).toBe("korkea");
    expect(fieldValue("title", "Hang door G-01")).toBe("Hang door G-01"); // never translated
  });

  it("shows pieces as kpl in Finnish and every other unit as stored (CP4)", () => {
    expect(unitLabel("pcs")).toBe("pcs");
    setLang("fi");
    expect(unitLabel("pcs")).toBe("kpl");
    expect(unitLabel("m")).toBe("m");
    expect(unitLabel("kg")).toBe("kg");
  });

  it("counts a reservation card's quantities in kpl in Finnish, never in pcs (CP4)", () => {
    const preview = {
      task: { title: "Hang door G-01" },
      requirement: { code: "HINGE-EI30", name: "Certified fire door hinge", unit: "pcs", required: "6", reserved: ["4", "6"], missing: ["2", "0"] },
      quantity: "2",
      stock: { on_hand: ["20", "20"], reserved: ["4", "6"], available: ["16", "14"] },
      readiness: ["partial", "ready"],
      warnings: [],
    } as unknown as ReservationPreview;
    const en = reservationRows(preview);
    expect(en).toContainEqual(["prop.f.quantity", "2 pcs"]);
    setLang("fi");
    const fi = reservationRows(preview);
    expect(fi).toContainEqual(["prop.f.quantity", "2 kpl"]);
    expect(fi).toContainEqual(["prop.f.available", "16 → 14 kpl"]);
    expect(fi).toContainEqual(["prop.f.material", "HINGE-EI30 · Certified fire door hinge"]); // stored text as is
    expect(JSON.stringify(fi)).not.toContain("pcs");
    expect(preview.requirement.unit).toBe("pcs"); // the card's data is never changed
  });

  it("explains refusals by code in both languages, with a fallback for unknown codes", () => {
    expect(errorText("stale")).toContain("nothing was changed");
    expect(errorText("insufficient_stock")).toContain("nothing was reserved");
    expect(errorText("weird_code")).toBe("Not carried out (code weird_code); nothing was changed.");
    setLang("fi");
    expect(errorText("proposal_expired")).toContain("vanheni");
    expect(t("prop.confirm")).toBe("Vahvista");
    expect(t("prop.reject")).toBe("Hylkää");
  });

  it("describes the assistant as preparing changes, not as read-only", () => {
    expect(t("ai.readOnly")).toContain("nothing changes until you press Confirm");
    expect(t("readiness.not_defined")).toBe("no material requirements defined");
    expect(t("prop.prepared", { n: 2 })).toContain("2 proposal(s)");
    expect(t("prop.none")).toBe("No proposal was prepared in this answer: nothing will change.");
    setLang("fi");
    expect(t("prop.none")).toContain("mikään ei muutu");
  });
});
