import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { selectInTree } from "./helpers";
import { addMember, call, open3D, person, uploadVersion, type Person } from "./team";

// Service management (v0.6.0 CP1), full stack, through the browser: registration from the 3D view, an inspection with
// a defect report and a rejected submission, the corrective order made from the defect, and the approval by another
// person. Then: what the other roles can and cannot see, stale changes, and losing an assignment or a role.

const CLINIC = readFileSync(fileURLToPath(new URL("../../../../backend/demo/demo-building.ifc", import.meta.url)));
const DOOR = "Door G-01";

/** A project with the synthetic clinic model, owned by `owner`. */
async function clinic(owner: Person, name: string) {
  const p = await call<{ id: string }>(owner.page, "POST", "/api/projects/", { name });
  const m = await call<{ id: string }>(owner.page, "POST", `/api/projects/${p.id}/models/`, { name: "Architecture and MEP" });
  const versionId = await uploadVersion(owner.page, m.id, CLINIC, "demo-building.ifc");
  return { projectId: p.id, modelId: m.id, versionId };
}

async function closeAll(...people: Person[]) {
  for (const p of people) await p.context.close();
}

const status = async (page: Page, url: string) => (await page.request.get(url)).status();
const serviceUrl = (projectId: string, rest = "") => `/#/projects/${projectId}/service${rest}`;
const idIn = (page: Page) => page.url().split("/").at(-1)!;
/** Opens a service page afresh (a hash change to the address already open would do nothing). */
async function openService(page: Page, projectId: string, rest = "") {
  await page.goto("/#/projects");
  await page.goto(serviceUrl(projectId, rest));
}

interface ElementRow {
  global_id: string;
  name: string;
}
async function elementId(page: Page, versionId: string, name: string): Promise<string> {
  const r = await call<{ results: ElementRow[] }>(page, "GET", `/api/versions/${versionId}/elements/?q=${encodeURIComponent(name)}`);
  return r.results.find((e) => e.name === name)!.global_id;
}
async function registerAsset(page: Page, projectId: string, versionId: string, name: string, code: string) {
  return call<{ id: string }>(page, "POST", `/api/projects/${projectId}/assets/`, { version_id: versionId, global_id: await elementId(page, versionId, name), code, name });
}
interface Order {
  id: string;
  row_version: number;
  number: number;
}

test("a door is registered, inspected, repaired and approved, and every step stays in its history", async ({ browser }) => {
  test.setTimeout(600_000);
  const owner = await person(browser, "owner");
  const fiona = await person(browser, "fiona");
  const tess = await person(browser, "tess");
  const theo = await person(browser, "theo");
  const { projectId } = await clinic(owner, "Clinic service");
  const o = owner.page, f = fiona.page, a = tess.page, b = theo.page;

  await test.step("1. the owner gives the new roles on the Members page", async () => {
    await o.goto(`/#/projects/${projectId}/members`);
    for (const [who, role, label] of [[fiona, "facility_manager", "Facility Manager"], [tess, "technician", "Service Technician"], [theo, "worker", "Worker"]] as const) {
      await o.getByLabel("Username to add").fill(who.username);
      await o.getByLabel("Role of the new member").selectOption({ label });
      await o.getByRole("button", { name: "Add member" }).click();
      await expect(o.locator(`tr[data-username="${who.username}"] select`)).toHaveValue(role);
    }
    // Theo was added as a construction worker by mistake: the same list changes the role.
    await o.locator(`tr[data-username="${theo.username}"] select`).selectOption("technician");
    await expect(o.locator(`tr[data-username="${theo.username}"] select`)).toHaveValue("technician");
    await expect(o.getByTestId("member-table")).toContainText("Open work orders");
  });

  await test.step("1. the facility manager registers the door selected in the 3D view", async () => {
    await open3D(f, projectId);
    // No construction tasks for this role: the 3D colours are the service layer (v0.6.0 CP2), or none.
    await expect(f.getByTestId("task-mode")).toHaveValue("service");
    await expect(f.getByTestId("task-mode").locator("option")).toHaveText(["Service", "None"]);
    await selectInTree(f, DOOR, "IFCDOOR");
    const tabs = f.getByTestId("property-tabs").getByRole("tab");
    await expect(tabs).toHaveText(["IFC", "Service"]);
    await expect(tabs.filter({ hasText: "Service" })).toHaveAttribute("aria-selected", "true");
    const panel = f.getByTestId("element-service");
    await expect(panel).toContainText("not registered as an asset");
    await panel.getByText("Register this element as an asset").click();
    const form = f.getByTestId("register-form");
    await expect(form.getByLabel("Name")).toHaveValue(DOOR);
    await form.getByLabel("Code").fill("door-g01");
    await form.getByLabel("Criticality").selectOption("high");
    await form.getByLabel("Manufacturer").fill("Example Doors");
    await form.getByLabel("Responsible person").selectOption({ label: fiona.username });
    await form.getByRole("button", { name: "Register asset" }).click();
    await expect(f.getByTestId("element-asset")).toContainText("DOOR-G01 · Door G-01");
    expect(await f.evaluate(() => window.__bim1.selected())).not.toBeNull(); // the selection stays
  });

  let inspection = "";
  await test.step("2. the manager creates an inspection and assigns it to technician A", async () => {
    await f.getByRole("link", { name: "Open asset and create work" }).click();
    await expect(f.getByTestId("asset-head")).toContainText("DOOR-G01");
    await f.getByText("New work order", { exact: true }).click();
    const form = f.getByTestId("new-order-form");
    await form.getByLabel("Title").fill("Yearly fire door inspection");
    await form.getByLabel("Type").selectOption("inspection");
    await expect(form.getByText("Another person must approve the completed work")).toBeHidden(); // always required here
    await expect(form).toContainText("approved by an owner or facility manager who neither did nor submitted it");
    await form.getByLabel("Assigned to").selectOption({ value: String(tess.id) });
    await form.getByLabel("Due date").fill("2030-06-30");
    await form.getByLabel("Instructions").fill("Use the fire door checklist.");
    for (const [i, text] of ["Hinges tight", "Closes by itself"].entries()) {
      await form.getByRole("button", { name: "Add item" }).click();
      await form.getByLabel("What to check").nth(i).fill(text);
    }
    await form.getByRole("button", { name: "Create work order" }).click();
    await expect(f.getByTestId("order-head")).toContainText("WO-1 · Yearly fire door inspection");
    await expect(f.getByTestId("order-status").first()).toHaveText("Assigned");
    inspection = idIn(f);
  });

  await test.step("3. technician A starts the work, reports a defect and submits", async () => {
    await openService(a, projectId);
    await expect(a.locator(".workspace-tabs").first().getByRole("link")).toHaveText(["Overview", "3D model", "My work"]);
    await a.getByTestId("my-orders").getByRole("link", { name: /Yearly fire door inspection/ }).click();
    await expect(a.getByTestId("asset-details")).toContainText("Example Doors");
    await expect(a.getByTestId("earlier-work")).toContainText("No earlier service work");
    for (const management of ["edit-order", "review-panel", "cancel-order", "act-for"]) await expect(a.getByTestId(management)).toHaveCount(0);
    await a.getByTestId("start-work").click();
    await expect(a.getByTestId("order-status").first()).toHaveText("In progress");

    await a.getByText("Report a defect or ask a question").click();
    const report = a.getByTestId("report-form");
    await report.getByLabel("Description").fill("Upper hinge is loose, the door drags on the floor.");
    await report.getByLabel("Priority").selectOption("high");
    await report.getByRole("button", { name: "Send" }).click();
    await expect(a.getByTestId("report-form")).toBeHidden(); // sent: the page is drawn again with the form closed

    await a.getByText("Complete and submit the work").click();
    const form = a.getByTestId("completion-form");
    await form.getByLabel("Work done").fill("Looked at the door.");
    await form.getByLabel("Condition you found").selectOption("fair");
    await form.getByLabel("Hinges tight *").selectOption("not_ok");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(form.getByRole("alert")).toContainText("Answer these items: Closes by itself");
    await form.getByLabel("Closes by itself *").selectOption("ok");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(form.getByRole("alert")).toContainText("Add a note to: Hinges tight");
    await form.getByLabel("Note: Hinges tight").fill("Upper hinge loose");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(a.getByTestId("waiting-review")).toBeVisible();
    await expect(a.getByTestId("completion-form")).toHaveCount(0);
  });

  await test.step("3. the manager sends it back; the technician submits again; the manager approves", async () => {
    await openService(f, projectId, "/orders/review");
    await f.getByTestId("order-table").getByRole("link", { name: /WO-1/ }).click();
    const review = f.getByTestId("review-panel");
    await review.getByRole("button", { name: "Send back" }).click();
    await review.getByRole("button", { name: "Send back" }).click();
    await expect(review.getByRole("alert")).toContainText("Write a short text first");
    await review.getByRole("textbox").fill("Measure the gap at the bottom too.");
    await review.getByRole("button", { name: "Send back" }).click();
    await expect(f.getByTestId("order-status").first()).toHaveText("In progress");

    await openService(a, projectId, `/orders/${inspection}`);
    await expect(a.getByTestId("rejected-note")).toContainText("Measure the gap at the bottom too.");
    await a.getByText("Complete and submit the work").click();
    const form = a.getByTestId("completion-form");
    await expect(form.getByLabel("Work done")).toHaveValue("Looked at the door."); // the earlier text as a start
    await form.getByLabel("Work done").fill("Inspected the door. The gap at the bottom is 3 mm, it should be 6 mm.");
    await form.getByLabel("Condition you found").selectOption("poor");
    await form.getByLabel("Hinges tight *").selectOption("not_ok");
    await form.getByLabel("Note: Hinges tight").fill("Upper hinge loose");
    await form.getByLabel("Closes by itself *").selectOption("ok");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(a.getByTestId("waiting-review")).toBeVisible();

    await openService(f, projectId, `/orders/${inspection}`);
    await expect(f.getByTestId("submissions").getByTestId("record")).toHaveCount(2); // the rejected one is kept
    await expect(f.getByTestId("submissions")).toContainText("Looked at the door.");
    await f.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await f.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await expect(f.getByTestId("order-status").first()).toHaveText("Completed");
  });

  let repair = "";
  await test.step("4. the manager accepts the defect: exactly one corrective order, for technician B", async () => {
    await openService(f, projectId, "/requests");
    const board = f.getByTestId("request-board");
    await expect(board.getByTestId("col-submitted")).toContainText("To decide (1)");
    await board.getByRole("link", { name: /Upper hinge is loose/ }).click();
    const requestId = idIn(f);
    await f.getByText("Accept and create a corrective order").click();
    const form = f.getByTestId("accept-form");
    await expect(form.getByLabel("Title")).toHaveValue(/^Repair: Upper hinge is loose/);
    await expect(form.getByLabel("Instructions")).toHaveValue(/drags on the floor/);
    await form.getByLabel("Title").fill("Refasten the upper hinge");
    await form.getByLabel("Assigned to").selectOption({ value: String(theo.id) });
    await form.getByRole("button", { name: "Accept and create the order" }).click();
    await expect(f.getByTestId("corrective-order")).toContainText("WO-2");
    await expect(f.getByTestId("accept")).toHaveCount(0);
    // Accepting again is refused, and no second order appears.
    const r = await call<{ row_version: number; work_order: { id: string } }>(f, "GET", `/api/service-requests/${requestId}/`);
    repair = r.work_order.id;
    const token = (await f.context().cookies()).find((c) => c.name === "csrftoken")!.value;
    const again = await f.request.post(`/api/service-requests/${requestId}/decide/`, { headers: { "X-CSRFToken": token, Origin: new URL(f.url()).origin }, data: { row_version: r.row_version, decision: "accept" } });
    expect(again.status()).toBe(409);
    expect((await again.json()).code).toBe("already_decided");
    const orders = await call<{ count: number }>(f, "GET", `/api/projects/${projectId}/work-orders/?kind=corrective`);
    expect(orders.count).toBe(1);
    // The reporter sees the decision, without the resulting order.
    await openService(a, projectId, "/requests");
    await expect(a.getByTestId("col-decided")).toContainText("Accepted");
    await expect(a.getByTestId("col-decided")).not.toContainText("WO-2");
  });

  await test.step("5. technician B starts, is blocked, resumes and submits the repair", async () => {
    await openService(b, projectId);
    await b.getByTestId("my-orders").getByRole("link", { name: /Refasten the upper hinge/ }).click();
    await expect(b.getByTestId("earlier-work").getByTestId("past-work")).toContainText("gap at the bottom is 3 mm");
    await expect(b.locator("#app-overlay-body")).not.toContainText(tess.username); // what was done, not by whom
    await b.getByTestId("start-work").click();
    await b.getByTestId("block-work").getByRole("button", { name: "Report blocked" }).click();
    await b.getByTestId("block-work").getByRole("textbox").fill("Waiting for longer screws.");
    await b.getByTestId("block-work").getByRole("button", { name: "Report blocked" }).click();
    await expect(b.getByTestId("order-status").first()).toHaveText("Blocked");
    await b.getByTestId("resume-work").click();
    await b.getByText("Complete and submit the work").click();
    const form = b.getByTestId("completion-form");
    await form.getByLabel("Work done").fill("Replaced the hinge screws and adjusted the door.");
    await form.getByLabel("Condition you found").selectOption("good");
    await form.getByLabel("Parts used").fill("4 screws 5 × 60 mm");
    await form.getByLabel("Time spent (minutes)").fill("45");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(b.getByTestId("waiting-review")).toBeVisible();
  });

  await test.step("6. the owner approves; a correction is added without changing the record", async () => {
    await openService(o, projectId, `/orders/${repair}`);
    await o.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await o.getByTestId("approve").getByRole("textbox").fill("Checked on site.");
    await o.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await expect(o.getByTestId("order-status").first()).toHaveText("Completed");
    await expect(o.getByTestId("order-history")).toContainText("Waiting for longer screws.");

    await openService(f, projectId, "/history");
    await expect(f.getByTestId("record-table").locator("tbody tr")).toHaveCount(2); // accepted work only
    await f.getByTestId("record-table").getByRole("link", { name: /Refasten the upper hinge/ }).click();
    const original = await f.getByTestId("record-original").innerText();
    expect(original).toContain("4 screws 5 × 60 mm");
    await f.getByText("Add a correction").first().click();
    const form = f.getByTestId("amend-form");
    await form.getByLabel("Correction", { exact: true }).fill("The screws were 5 × 70 mm.");
    await form.getByLabel("Why it is needed").fill("Wrong size written down.");
    await form.getByRole("button", { name: "Add correction" }).click();
    await expect(f.getByTestId("amendments")).toContainText("The screws were 5 × 70 mm.");
    await expect(f.getByTestId("amendments")).toContainText(fiona.username);
    expect(await f.getByTestId("record-original").innerText()).toBe(original);
    // The asset shows the new condition and both pieces of work.
    await openService(f, projectId, "/assets");
    const row = f.getByTestId("asset-table").locator("tbody tr");
    await expect(row).toContainText("Good");
    await row.getByRole("link", { name: "DOOR-G01" }).click();
    await expect(f.getByTestId("asset-records").getByTestId("record")).toHaveCount(2);
  });

  await test.step("7. each technician keeps their own record and sees nothing of the other's", async () => {
    await openService(a, projectId);
    await expect(a.getByTestId("my-orders")).toContainText("No work is assigned to you right now.");
    await expect(a.getByTestId("my-completed")).toContainText("Yearly fire door inspection");
    await expect(a.locator("#app-overlay-body")).not.toContainText("Refasten the upper hinge");
    await openService(a, projectId, `/orders/${repair}`); // a guessed address
    await expect(a.getByTestId("not-available")).toBeVisible();
    await openService(a, projectId, "/history");
    await expect(a.getByTestId("record-table").locator("tbody tr")).toHaveCount(2); // own: one sent back, one approved
    const asset = (await call<{ results: { id: string }[] }>(f, "GET", `/api/projects/${projectId}/assets/`)).results[0].id;
    expect(await status(a, `/api/work-orders/${repair}/`)).toBe(404);
    expect(await status(a, `/api/assets/${asset}/`)).toBe(404); // no active work on it any more
    expect((await call<{ count: number }>(a, "GET", `/api/projects/${projectId}/assets/`)).count).toBe(0);
    // In the 3D view the door shows its IFC data, and no asset.
    await open3D(a, projectId);
    await selectInTree(a, DOOR, "IFCDOOR");
    await expect(a.getByTestId("element-service")).toContainText("You have no active work on this element.");
    await a.getByRole("tab", { name: "IFC" }).click();
    await expect(a.getByTestId("stored-section")).toBeVisible();
  });
  await closeAll(owner, fiona, tess, theo);
});

test("each role gets its own property tabs, and the other project roles see no service data", async ({ browser }) => {
  test.setTimeout(400_000);
  const owner = await person(browser, "owner");
  const { projectId, modelId, versionId } = await clinic(owner, "Clinic roles");
  const asset = await registerAsset(owner.page, projectId, versionId, DOOR, "DOOR-G01");
  const roles = {
    manager: { tabs: ["IFC", "Tasks", "Materials"], open: "element-tasks", nav: ["Overview", "3D model", "Tasks", "Members"] },
    worker: { tabs: ["IFC", "Tasks", "Materials"], open: "element-tasks", nav: ["Overview", "3D model", "My tasks"] },
    logistics: { tabs: ["IFC", "Materials"], open: "stored-section", nav: ["Overview", "3D model", "Logistics"] },
    viewer: { tabs: ["IFC"], open: "stored-section", nav: ["Overview", "3D model"] },
  };
  for (const [role, expected] of Object.entries(roles)) {
    const p = await person(browser, role);
    await addMember(owner, projectId, p, role);
    await open3D(p.page, projectId);
    await expect(p.page.locator("#workspace-nav .workspace-tabs a")).toHaveText(expected.nav);
    await selectInTree(p.page, DOOR, "IFCDOOR");
    await expect(p.page.getByTestId("property-tabs").getByRole("tab")).toHaveText(expected.tabs);
    await expect(p.page.getByTestId(expected.open)).toBeVisible();
    await expect(p.page.getByTestId("element-service")).toHaveCount(0);
    await expect(p.page.locator("#side-panel")).not.toContainText("DOOR-G01");
    for (const url of [`/api/projects/${projectId}/assets/`, `/api/projects/${projectId}/work-orders/`, `/api/projects/${projectId}/service-records/`, `/api/projects/${projectId}/service/summary/`]) expect(await status(p.page, url), `${role} ${url}`).toBe(403);
    expect([403, 404]).toContain(await status(p.page, `/api/assets/${asset.id}/`));
    // The address of the Service page shows nothing either.
    await p.page.goto(serviceUrl(projectId));
    await expect(p.page.getByTestId("no-service")).toBeVisible();
    // The role's own data is still there.
    expect(await status(p.page, `/api/models/${modelId}/`)).toBe(200);
    expect(await status(p.page, `/api/versions/${versionId}/file`)).toBe(200);
    if (role !== "viewer" && role !== "logistics") expect(await status(p.page, `/api/projects/${projectId}/tasks/`)).toBe(200);
    if (role === "logistics") expect(await status(p.page, `/api/projects/${projectId}/materials/`)).toBe(200);
    await p.context.close();
  }

  // The owner has every tab; the arrow keys move between them, and the chosen tab stays for the next element.
  const o = owner.page;
  await open3D(o, projectId);
  await expect(o.locator("#workspace-nav .workspace-tabs a")).toHaveText(["Overview", "3D model", "Tasks", "Logistics", "Service", "Members"]);
  await selectInTree(o, DOOR, "IFCDOOR");
  await expect(o.getByTestId("property-tabs").getByRole("tab")).toHaveText(["IFC", "Tasks", "Materials", "Service"]);
  await expect(o.getByTestId("element-tasks")).toBeVisible();
  await o.getByRole("tab", { name: "Tasks" }).press("ArrowRight");
  await expect(o.getByTestId("element-materials")).toContainText("No tasks on this element");
  await o.getByRole("tab", { name: "Materials" }).press("ArrowRight");
  await expect(o.getByTestId("element-asset")).toContainText("DOOR-G01");
  await selectInTree(o, "Door G-02", "IFCDOOR");
  await expect(o.getByTestId("element-service")).toContainText("not registered as an asset");
  await o.locator(".tree .node", { hasText: /^Ground Floor$/ }).click(); // a storey is not equipment
  await expect(o.getByTestId("element-service")).toContainText("cannot be registered as equipment");
  await selectInTree(o, DOOR, "IFCDOOR");
  // A language switch translates the open tab.
  await o.getByTestId("lang-switch").selectOption("fi");
  await expect(o.getByTestId("property-tabs").getByRole("tab").last()).toContainText("Huolto");
  await o.goto(serviceUrl(projectId));
  await expect(o.getByTestId("asset-table")).toContainText("Käytössä");
  await o.getByTestId("lang-switch").selectOption("en");
  await expect(o.getByTestId("asset-table")).toContainText("In service");
  await owner.context.close();
});

test("a file opened locally has no tabs and asks the server for nothing", async ({ page }) => {
  const calls: string[] = [];
  page.on("request", (r) => {
    if (/\/api\/(projects|assets|work-orders|service)/.test(r.url())) calls.push(r.url());
  });
  await page.goto("/");
  await page.waitForFunction(() => window.__bim1?.ready);
  await page.setInputFiles("#file-input", { name: "clinic.ifc", mimeType: "application/octet-stream", buffer: CLINIC });
  await page.waitForFunction(() => window.__bim1.lastLoad, null, { timeout: 45_000 });
  await selectInTree(page, DOOR, "IFCDOOR");
  await expect(page.getByTestId("psets")).toBeVisible();
  await expect(page.getByTestId("property-tabs")).toHaveCount(0);
  expect(calls).toEqual([]);
});

test("stale changes keep the input, and a lost assignment or role closes the work", async ({ browser }) => {
  test.setTimeout(400_000);
  const owner = await person(browser, "owner");
  const fiona = await person(browser, "fiona");
  const tess = await person(browser, "tess");
  const theo = await person(browser, "theo");
  const { projectId, versionId } = await clinic(owner, "Clinic changes");
  for (const [who, role] of [[fiona, "facility_manager"], [tess, "technician"], [theo, "technician"]] as const) await addMember(owner, projectId, who, role);
  const asset = await registerAsset(fiona.page, projectId, versionId, DOOR, "DOOR-G01");
  const create = (title: string, assignee: Person) => call<Order>(fiona.page, "POST", `/api/projects/${projectId}/work-orders/`, { asset_id: asset.id, kind: "inspection", title, assignee_id: assignee.id });
  const first = await create("Inspect the door", tess);
  const f = fiona.page, o = owner.page, a = tess.page;

  // Two managers edit the same order: the second one is refused, keeps the text and can look at the latest version.
  await openService(f, projectId, `/orders/${first.id}`);
  await f.getByText("Edit or reassign").click();
  await f.getByTestId("order-edit").getByLabel("Title").fill("Inspect the fire door");
  const latest = await call<Order>(o, "PATCH", `/api/work-orders/${first.id}/`, { row_version: first.row_version, priority: "high" });
  await f.getByTestId("order-edit").getByRole("button", { name: "Save changes" }).click();
  await expect(f.getByTestId("order-edit").getByRole("alert")).toContainText("nothing was saved");
  await expect(f.getByTestId("order-edit").getByLabel("Title")).toHaveValue("Inspect the fire door");
  await f.getByTestId("newer-version").getByRole("button").click();
  await expect(f.locator(".svc-facts").first()).toContainText("High");
  await expect(f.getByTestId("order-head")).toContainText("Inspect the door");

  // A refresh does not overwrite a form that is being filled in.
  await openService(a, projectId, `/orders/${first.id}`);
  await a.getByTestId("start-work").click();
  await a.getByText("Complete and submit the work").click();
  await a.getByTestId("completion-form").getByLabel("Work done").fill("Half written");
  const started = await call<Order>(o, "GET", `/api/work-orders/${first.id}/`);
  expect(started.row_version).toBe(latest.row_version + 1);
  const noted = await call<Order>(o, "PATCH", `/api/work-orders/${first.id}/`, { row_version: started.row_version, instructions: "Also check the closer." });
  await a.evaluate(() => window.__bim1.pollNow());
  await expect(a.getByTestId("newer-version")).toBeVisible();
  await expect(a.getByTestId("completion-form").getByLabel("Work done")).toHaveValue("Half written");

  // The work goes to the other technician: Tess's page closes, and Theo starts it himself.
  await call(o, "PATCH", `/api/work-orders/${first.id}/`, { row_version: noted.row_version, assignee_id: theo.id });
  await a.evaluate(() => window.__bim1.pollNow());
  await expect(a.getByTestId("not-available")).toBeVisible();
  await expect(a.locator(".service")).not.toContainText("Inspect the door");
  await openService(theo.page, projectId, `/orders/${first.id}`);
  await expect(theo.page.getByTestId("order-status").first()).toHaveText("Assigned");
  await expect(theo.page.getByTestId("start-work")).toBeVisible();
  await expect(theo.page.locator("#app-overlay-body")).not.toContainText(tess.username);

  // A role change: the owner is told what it releases, and the open page follows the new role.
  await o.goto(`/#/projects/${projectId}/members`);
  await o.locator(`tr[data-username="${theo.username}"] select`).selectOption("viewer");
  await expect(o.getByTestId("page-error")).toContainText("1 service work order(s)");
  await theo.page.evaluate(() => window.__bim1.pollNow());
  await expect(theo.page.getByTestId("no-service")).toBeVisible();
  expect(await status(theo.page, `/api/work-orders/${first.id}/`)).toBe(403); // a member, but without service access
  const released = await call<Order & { assignee: unknown; status: string }>(f, "GET", `/api/work-orders/${first.id}/`);
  expect([released.assignee, released.status]).toEqual([null, "open"]);

  // A manager records work for a technician, and cannot approve it; the owner can.
  const second = await create("Grease the hinges", tess);
  await openService(f, projectId, `/orders/${second.id}`);
  await f.getByText(`Record work for ${tess.username}`).click();
  await expect(f.getByTestId("act-for")).toContainText("you cannot approve it");
  await f.getByTestId("act-for").getByTestId("start-work").click();
  await expect(f.getByTestId("order-status").first()).toHaveText("In progress");
  await f.getByText(`Record work for ${tess.username}`).click();
  await f.getByText("Complete and submit the work").click();
  const form = f.getByTestId("completion-form");
  await form.getByLabel("Work done").fill("Greased.");
  await form.getByLabel("Condition you found").selectOption("good");
  await form.getByRole("button", { name: "Submit for review" }).click();
  await expect(f.getByTestId("another-reviewer")).toContainText("Another owner or facility manager has to");
  await expect(f.getByTestId("approve")).toHaveCount(0);
  await openService(o, projectId, `/orders/${second.id}`);
  await expect(o.getByTestId("submissions")).toContainText(fiona.username);
  await o.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
  await o.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
  await expect(o.getByTestId("order-status").first()).toHaveText("Completed");
  await closeAll(owner, fiona, tess, theo);
});

test("several elements are registered together, all or none", async ({ browser }) => {
  test.setTimeout(240_000);
  const owner = await person(browser, "owner");
  const { projectId, versionId } = await clinic(owner, "Clinic register");
  const p = owner.page;
  await openService(p, projectId);
  await expect(p.getByTestId("empty")).toContainText("No assets yet");
  await registerAsset(p, projectId, versionId, DOOR, "DOOR-001");
  await p.getByRole("link", { name: "Register several elements" }).click();
  await p.getByLabel("IFC class").fill("Door");
  await p.getByRole("button", { name: "Find elements" }).click();
  await expect(p.getByTestId("element-table").locator("tbody tr")).toHaveCount(4);
  await p.getByRole("button", { name: "Choose all on this page" }).click();
  await expect(p.getByTestId("chosen-count")).toHaveText("4 element(s) chosen");
  await p.getByRole("button", { name: "Continue to codes and names" }).click();
  const rows = p.getByTestId("bulk-table").locator("tbody tr");
  await expect(rows).toHaveCount(4);
  const confirm = p.getByRole("button", { name: "Register 4 asset(s)" });
  await expect(confirm).toBeDisabled();
  await p.getByRole("button", { name: "Check all" }).click();
  await expect(rows.filter({ hasText: DOOR })).toContainText("Already registered as DOOR-001");
  await expect(confirm).toBeDisabled();
  // Without the registered door, and with free codes, the rest can be registered.
  await p.getByTestId("element-table").getByLabel(`Choose ${DOOR}`).uncheck();
  await p.getByLabel("First number").fill("2");
  await p.getByRole("button", { name: "Continue to codes and names" }).click();
  await p.getByRole("button", { name: "Check all" }).click();
  await p.getByRole("button", { name: "Register 3 asset(s)" }).click();
  await expect(p.getByTestId("asset-table").locator("tbody tr")).toHaveCount(4);
  await expect(p.getByTestId("asset-table")).toContainText("DOOR-004");
  // From the list straight to the element in the 3D view.
  await p.getByTestId("asset-table").locator("tr", { hasText: "DOOR-004" }).getByRole("button", { name: "Show in 3D" }).click();
  await p.waitForFunction(() => window.__bim1.selected() !== null, null, { timeout: 45_000 });
  await p.getByRole("tab", { name: "Service" }).click();
  await expect(p.getByTestId("element-asset")).toContainText("DOOR-004");
  await owner.context.close();
});
