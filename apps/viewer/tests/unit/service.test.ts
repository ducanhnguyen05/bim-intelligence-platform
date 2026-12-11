import { describe, expect, it } from "vitest";
import type { Role } from "../../src/api/client";
import { suggestions } from "../../src/assistant/suggestions";
import { changedFields, checklistProblems, codePrefix, displayStatus, hasService, isPlace, managesService, suggestItems, today, workSteps } from "../../src/service/model";
import { changeText, valueText } from "../../src/service/views";
import { parseRoute } from "../../src/ui/accountPages";
import { initialTab, propertyTabs } from "../../src/ui/propertyTabs";

const ROLES: Role[] = ["owner", "manager", "logistics", "worker", "viewer", "facility_manager", "technician"];
const ann = { id: 1, username: "ann" };

describe("service roles", () => {
  it("opens the service area to owners, facility managers and technicians only", () => {
    expect(ROLES.filter((r) => hasService(r))).toEqual(["owner", "facility_manager", "technician"]);
    expect(ROLES.filter((r) => managesService(r))).toEqual(["owner", "facility_manager"]);
    expect(hasService(null)).toBe(false);
  });

  it("gives every role its property tabs and nothing else", () => {
    expect(Object.fromEntries(ROLES.map((r) => [r, propertyTabs(r)]))).toEqual({
      owner: ["ifc", "tasks", "materials", "service"],
      manager: ["ifc", "tasks", "materials"],
      logistics: ["ifc", "materials"],
      worker: ["ifc", "tasks", "materials"],
      viewer: ["ifc"],
      facility_manager: ["ifc", "service"],
      technician: ["ifc", "service"],
    });
    expect(propertyTabs(null)).toEqual(["ifc"]);
  });

  it("opens the role's own work first and keeps a chosen tab only while it exists", () => {
    expect(initialTab(propertyTabs("worker"), null)).toBe("tasks");
    expect(initialTab(propertyTabs("technician"), null)).toBe("service");
    expect(initialTab(propertyTabs("logistics"), null)).toBe("ifc");
    expect(initialTab(propertyTabs("owner"), "service")).toBe("service");
    expect(initialTab(propertyTabs("manager"), "service")).toBe("tasks");
  });

  it("has suggested questions for every role", () => {
    for (const r of ROLES) for (const l of ["en", "fi"] as const) expect(suggestions(r, l).length, r).toBeGreaterThan(0);
  });
});

describe("work orders", () => {
  it("shows an open order with an assignee as assigned", () => {
    expect(displayStatus({ status: "open", assignee: null })).toBe("open");
    expect(displayStatus({ status: "open", assignee: ann })).toBe("assigned");
    expect(displayStatus({ status: "blocked", assignee: ann })).toBe("blocked");
  });

  it("offers only the steps the server accepts", () => {
    expect(workSteps({ status: "open", assignee: null })).toEqual([]);
    expect(workSteps({ status: "open", assignee: ann })).toEqual(["start"]);
    expect(workSteps({ status: "in_progress", assignee: ann })).toEqual(["submit", "block"]);
    expect(workSteps({ status: "blocked", assignee: ann })).toEqual(["resume"]);
    for (const status of ["awaiting_review", "completed", "cancelled"] as const) expect(workSteps({ status, assignee: ann })).toEqual([]);
  });

  it("finds unanswered items and missing notes", () => {
    const items = [
      { id: 1, text: "Hinges", mandatory: true },
      { id: 2, text: "Seal", mandatory: true },
      { id: 3, text: "Paint", mandatory: false },
      { id: 4, text: "Lock", mandatory: true },
    ];
    const answers = new Map([
      [1, { result: "not_ok", note: " " }],
      [3, { result: "na", note: "" }],
      [4, { result: "na", note: "" }],
    ]);
    expect(checklistProblems(items, answers)).toEqual({ unanswered: [2], noteMissing: [1, 4] });
    answers.set(1, { result: "not_ok", note: "Loose" }).set(2, { result: "ok", note: "" }).set(4, { result: "na", note: "No lock" });
    expect(checklistProblems(items, answers)).toEqual({ unanswered: [], noteMissing: [] });
  });

  it("uses the server's day (UTC)", () => {
    expect(today(new Date("2026-12-11T23:30:00Z"))).toBe("2026-12-11");
    expect(today(new Date("2026-12-12T01:30:00+02:00"))).toBe("2026-12-11");
  });
});

describe("assets", () => {
  it("suggests codes and names for a bulk registration", () => {
    const doors = [
      { global_id: "a", name: "Door 1", ifc_class: "IfcDoor" },
      { global_id: "b", name: "  ", ifc_class: "IfcDoor" },
    ];
    expect(suggestItems(doors, "door-", 9)).toEqual([
      { global_id: "a", code: "DOOR-009", name: "Door 1" },
      { global_id: "b", code: "DOOR-010", name: "IfcDoor" },
    ]);
    expect(codePrefix("IfcDoor")).toBe("DOOR");
    expect(codePrefix("IFCWALLSTANDARDCASE")).toBe("WALLSTANDARDCASE");
  });

  it("does not offer places and openings for registration", () => {
    for (const c of ["IfcSpace", "IFCBUILDINGSTOREY", "IfcSite", "IfcOpeningElement"]) expect(isPlace(c), c).toBe(true);
    for (const c of ["IfcDoor", "IfcWindow", "IfcPump", "IfcFlowTerminal"]) expect(isPlace(c), c).toBe(false);
  });

  it("sends only the fields that changed", () => {
    const before = { code: "D-1", name: "Door", due: null, tags: [{ a: 1 }] };
    expect(changedFields(before, { code: "D-1", name: "Front door", due: null, tags: [{ a: 1 }] })).toEqual({ name: "Front door" });
    expect(changedFields(before, { tags: [{ a: 2 }] })).toEqual({ tags: [{ a: 2 }] });
  });
});

describe("history texts", () => {
  it("names known values and people, and never shows ids or raw objects", () => {
    expect(valueText("status", "awaiting_review")).toBe("Awaiting review");
    expect(valueText("condition", "poor")).toBe("Poor");
    expect(valueText("assignee", ann)).toBe("ann");
    expect(valueText("name", "good")).toBe("good"); // free text stays as it is
    expect(valueText("checklist", [1, 2])).toBe("2 item(s)");
    expect(changeText({ status: ["open", "in_progress"], request: [null, "6f1c"] })).toBe("Status: Open → In progress");
    expect(changeText({ assignee: [ann, null] })).toBe("Assigned to: ann → —");
  });
});

describe("service addresses", () => {
  it("keeps what follows /service/", () => {
    expect(parseRoute("#/projects/p1/service")).toEqual({ kind: "project", id: "p1", tab: "service", path: [] });
    expect(parseRoute("#/projects/p1/service/orders/o1")).toEqual({ kind: "project", id: "p1", tab: "service", path: ["orders", "o1"] });
  });
});
