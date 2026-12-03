import { expect, test, type Locator, type Page } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { call, manage, open3D, seedDemo, signIn, taskColors, type Person } from "./team";

// The v0.4.0 walkthrough on the synthetic Riverside Clinic demo (seed_demo, materials imported through the Excel
// import service): a manager defines the materials of a door installation, Logistics reviews them, one material
// is missing, manager and worker see the shortage, Logistics receives it, reserves it, the task becomes materially
// ready, Logistics issues everything, and the inventory reconciles with its ledger (verify_inventory).
//
// Needs the local e2e backend (it seeds the demo through manage.py). SCREENSHOTS=1 also saves the documentation
// screenshots of each step.
test.skip(!!process.env.E2E_BASE_URL, "seeds the demo through the local backend");

const OUT = fileURLToPath(new URL("../../../../docs/screenshots/", import.meta.url));
const DESKTOP = { width: 1440, height: 900 };
const DOOR_TASK = "Hang door G-01";
const DOOR_MATERIALS: [string, string][] = [["DOOR-EI30", "1"], ["FRAME-EI30", "1"], ["HINGE-EI30", "3"], ["HANDLE-01", "1"]];

// Commercial data never sent to managers or workers: keys and the demo's values.
const COMMERCIAL_KEYS = ["supplier", "reference", "unit_price", "currency", "delivery_line", "delivery_id", "import_id", "source_import", "close_reason"];
// Prices are JSON strings ("14.50"); matched with their quotes, since timestamps contain digits like 32.00.
const COMMERCIAL_VALUES = ["Demo Supplier", "DEL-A-", "DEL-B-", '"14.50"', '"32.00"', '"48.00"', '"6.80"', "riverside-clinic-materials"];

/** Collects the bodies of the page's API responses (except IFC element data, whose property names are free text). */
function recordApi(page: Page): string[] {
  const bodies: string[] = [];
  page.on("response", async (r) => {
    const url = new URL(r.url());
    if (!url.pathname.startsWith("/api/") || url.pathname.includes("/elements/") || url.pathname.endsWith("/file")) return;
    try {
      bodies.push(`${url.pathname} ${await r.text()}`);
    } catch {
      // a response the page navigated away from
    }
  });
  return bodies;
}

function expectNoCommercialData(bodies: string[], who: string) {
  expect(bodies.length, `${who}: API responses recorded`).toBeGreaterThan(5);
  for (const body of bodies) {
    for (const key of COMMERCIAL_KEYS) expect(body, `${who} received the key "${key}"`).not.toContain(`"${key}":`);
    for (const value of COMMERCIAL_VALUES) expect(body, `${who} received "${value}"`).not.toContain(value);
  }
}

async function shot(page: Page, name: string) {
  if (!process.env.SCREENSHOTS) return;
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${OUT}${name}.png` });
}

const queueTask = (page: Page, title: string) => page.getByTestId("requirement-queue").locator("article", { hasText: title });
const requirement = (scope: Locator, code: string) => scope.locator(`li.req-item[data-code="${code}"]`);

async function openDrawer(page: Page, projectId: string, title: string) {
  await page.goto(`/#/projects/${projectId}/tasks`);
  await page.getByTestId("task-table").getByRole("button", { name: title }).click();
  await expect(page.getByTestId("task-drawer").locator("h3")).toHaveText(title);
}

test("materials of a door installation: request → review → shortage → receipt → reservation → ready → issue", async ({ browser }) => {
  test.setTimeout(300_000);
  const pw = seedDemo();
  const people: Person[] = [];
  const as = async (username: string) => {
    const p = await signIn(browser, username, pw[username]);
    await p.page.setViewportSize(DESKTOP);
    people.push(p);
    return p;
  };
  const manager = await as("demo.manager");
  const logistics = await as("demo.logistics");
  const worker = await as("demo.installer");
  const m = manager.page, l = logistics.page, w = worker.page;
  const managerApi = recordApi(m);
  const workerApi = recordApi(w);
  const projects = await call<{ id: string; name: string; role: string }[]>(l, "GET", "/api/projects/");
  const project = projects.find((p) => p.name === "Riverside Clinic (demo)")!;
  expect(project.role).toBe("logistics");
  const pid = project.id;

  // Roles: Logistics has a Logistics tab and no Tasks; managers and workers have no Logistics tab.
  await l.goto(`/#/projects/${pid}`);
  await expect(l.locator(".page-head .workspace-tabs a")).toHaveText(["Overview", "3D model", "Logistics"]);
  await expect(l.getByTestId("logistics-overview")).toContainText("awaiting your review");
  await m.goto(`/#/projects/${pid}`);
  await expect(m.locator(".page-head .workspace-tabs a")).toHaveText(["Overview", "3D model", "Tasks", "Members"]);
  await expect(m.getByTestId("readiness-summary")).toBeVisible();

  // 1. The manager defines the door installation's materials in the task drawer.
  await openDrawer(m, pid, DOOR_TASK);
  const materials = m.getByTestId("task-materials");
  await expect(materials.getByTestId("readiness")).toHaveText(/Materials not defined/);
  for (const [code, quantity] of DOOR_MATERIALS) {
    const before = await materials.locator("li.req-item").count();
    await materials.getByTestId("add-requirement").locator("summary").click();
    const add = materials.getByTestId("add-requirement");
    await add.getByLabel("Material").fill(code);
    await expect(add.locator("p.muted")).toContainText("counted in");
    await add.getByLabel("Quantity").fill(quantity);
    await add.getByRole("button", { name: "Add material" }).click();
    await expect(materials.locator("li.req-item")).toHaveCount(before + 1);
  }
  await expect(materials.getByTestId("readiness")).toHaveText(/Materials awaiting review/);
  await expect(requirement(materials, "HINGE-EI30")).toContainText("Requested (not approved)");
  await expect(m.getByTestId("task-history")).toContainText("requested 3 × HINGE-EI30");
  await shot(m, "09-manager-defines-materials");

  // 2. Logistics reviews and approves them (from the overview's "awaiting review" card).
  await l.goto(`/#/projects/${pid}/logistics`);
  await expect(l.getByTestId("card-pending")).toContainText("5"); // 4 for the door + 1 seeded cable request
  // Open tasks with requirements: window 1-01 and light G-01 ready, the tray partly, light G-02 and the socket not
  // ready, the door and the circuit tests awaiting review.
  for (const [state, n] of [["ready", "2"], ["partial", "1"], ["not_ready", "2"], ["awaiting_review", "2"]]) {
    await expect(l.getByTestId(`card-${state}`).locator(".value")).toHaveText(n);
  }
  await shot(l, "10-logistics-overview");
  await l.getByTestId("card-pending").click();
  const pending = queueTask(l, DOOR_TASK);
  await expect(pending.locator("li.req-item")).toHaveCount(4);
  await shot(l, "11-logistics-review-queue");
  for (const [i, [code]] of DOOR_MATERIALS.entries()) {
    await requirement(pending, code).locator('[data-action="approve"]').click();
    // The list reloads; once nothing of the door waits for review, the task leaves this filtered list.
    await expect(pending.locator('[data-action="approve"]')).toHaveCount(DOOR_MATERIALS.length - 1 - i);
  }

  // 3. Logistics reserves what is in stock; the door handle is not in stock, only on order.
  await l.goto(`/#/projects/${pid}/logistics/requirements`);
  const door = queueTask(l, DOOR_TASK);
  for (const [code] of DOOR_MATERIALS.slice(0, 3)) {
    await requirement(door, code).locator('[data-action="reserve"]').click();
    await requirement(door, code).getByTestId("movement-form").getByRole("button", { name: "Reserve" }).click();
    await expect(requirement(queueTask(l, DOOR_TASK), code).locator('[data-fig="missing none"]')).toBeVisible();
  }
  const handle = requirement(door, "HANDLE-01");
  await expect(handle.locator('[data-action="reserve"]')).toHaveCount(0);
  await expect(handle.getByTestId("available")).toContainText("0 pcs");
  await expect(handle.getByTestId("estimate")).toContainText(/expected by .* not guaranteed/);
  await expect(door.getByTestId("readiness").first()).toHaveText(/Materials partly ready/);

  // 4. The manager and the worker see the shortage: what is missing and when it is estimated to arrive.
  await m.evaluate(() => window.__bim1.pollNow());
  await openDrawer(m, pid, DOOR_TASK);
  await expect(m.locator(`tr[data-task-id]`, { hasText: DOOR_TASK }).getByTestId("readiness")).toHaveText(/Materials partly ready/);
  const mHandle = requirement(m.getByTestId("task-materials"), "HANDLE-01");
  await expect(mHandle.locator('[data-fig="missing"]')).toContainText("1 pcs");
  await expect(mHandle.getByTestId("estimate")).toContainText(/Estimate: expected by .* not guaranteed/);
  await expect(requirement(m.getByTestId("task-materials"), "HINGE-EI30").locator('[data-fig="reserved"]')).toContainText("3 pcs");
  await shot(m, "12-manager-materials-shortage");

  await w.goto(`/#/projects/${pid}/tasks`);
  const card = w.getByTestId("my-tasks").locator("article", { hasText: DOOR_TASK });
  await expect(card.getByTestId("readiness")).toHaveText(/Materials partly ready/);
  await expect(requirement(card, "HANDLE-01").getByTestId("estimate")).toContainText("expected by");
  await expect(card).not.toContainText("Available"); // no project stock for workers
  await shot(w, "13-worker-materials-shortage");

  // 5. Logistics receives the door handles (delivery DEL-A-1002, expected in a few days, arrives).
  await l.goto(`/#/projects/${pid}/logistics/deliveries`);
  await l.getByTestId("delivery-table").getByRole("link", { name: "DEL-A-1002" }).click();
  const line = l.getByTestId("delivery-lines").locator('[data-code="HANDLE-01"]');
  await line.locator('[data-action="receive"]').click();
  await expect(line.getByLabel("Quantity")).toHaveValue("4"); // the remaining quantity by default
  await shot(l, "14-logistics-receive-delivery");
  await line.getByRole("button", { name: "Record receipt" }).click();
  await expect(l.getByTestId("delivery-lines").locator('[data-code="HANDLE-01"] .line-status')).toHaveText("Received");

  // 6. Logistics reserves a handle for the door. 7. The task is materially ready.
  await l.goto(`/#/projects/${pid}/logistics/requirements`);
  await requirement(queueTask(l, DOOR_TASK), "HANDLE-01").locator('[data-action="reserve"]').click();
  const form = requirement(queueTask(l, DOOR_TASK), "HANDLE-01").getByTestId("movement-form");
  await expect(form.getByLabel("Quantity")).toHaveValue("1");
  await form.getByRole("button", { name: "Reserve" }).click();
  await expect(queueTask(l, DOOR_TASK).getByTestId("readiness").first()).toHaveText(/Materials ready/);

  await m.evaluate(() => window.__bim1.pollNow());
  await expect(m.locator(`tr[data-task-id]`, { hasText: DOOR_TASK }).getByTestId("readiness")).toHaveText(/Materials ready/);
  await w.evaluate(() => window.__bim1.pollNow());
  await expect(w.getByTestId("my-tasks").locator("article", { hasText: DOOR_TASK }).getByTestId("readiness")).toHaveText(/Materials ready/);
  await shot(w, "15-worker-materials-ready");

  // In 3D the door keeps its task-status colour (not started: red); readiness is text in the element panel.
  const mine = await call<{ results: { title: string; element: { global_id: string } }[] }>(w, "GET", `/api/projects/${pid}/tasks/`);
  const doorGid = mine.results.find((t) => t.title === DOOR_TASK)!.element.global_id;
  await open3D(w, pid);
  await expect.poll(async () => (await taskColors(w))[doorGid]).toBe("#d32f2f");
  await w.evaluate((g) => window.__bim1.selectElement(g), doorGid);
  await expect(w.getByTestId("element-tasks").locator(".task-item", { hasText: DOOR_TASK }).getByTestId("readiness")).toHaveText(/Materials ready/);
  await shot(w, "16-worker-3d-element-readiness");

  // 8. Logistics issues the materials at hand-out.
  for (const [code, quantity] of DOOR_MATERIALS) {
    await requirement(queueTask(l, DOOR_TASK), code).locator('[data-action="issue"]').click();
    const issue = requirement(queueTask(l, DOOR_TASK), code).getByTestId("movement-form");
    await expect(issue.getByLabel("Quantity")).toHaveValue(quantity);
    await issue.getByRole("button", { name: "Issue" }).click();
    await expect(requirement(queueTask(l, DOOR_TASK), code).locator('[data-fig="issued"]')).toContainText(`${quantity} pcs`);
  }
  await expect(queueTask(l, DOOR_TASK).getByTestId("readiness").first()).toHaveText(/Materials ready/);

  // 9. Inventory and ledger agree: the handle's figures and its ledger trail, then verify_inventory.
  await l.goto(`/#/projects/${pid}/logistics/materials`);
  await l.getByTestId("material-table").getByRole("link", { name: "HANDLE-01" }).click();
  const figures = l.getByTestId("material-figures");
  await expect(figures).toContainText("On hand3 pcs");
  await expect(figures).toContainText("Reserved for tasks0 pcs");
  await expect(figures).toContainText("Issued so far1 pcs");
  await expect(l.getByTestId("ledger").locator("tbody tr")).toHaveCount(3);
  await expect(l.getByTestId("ledger").locator("tbody tr").first()).toHaveAttribute("data-kind", "issue");
  await shot(l, "17-logistics-ledger");
  expect(manage("verify_inventory")).toContain("Inventory consistent");

  // The manager's and the worker's pages never received suppliers, references, prices or import data.
  await m.evaluate(() => window.__bim1.pollNow());
  await openDrawer(m, pid, DOOR_TASK);
  await expect(requirement(m.getByTestId("task-materials"), "HANDLE-01").locator('[data-fig="issued"]')).toContainText("1 pcs");
  expectNoCommercialData(managerApi, "manager");
  expectNoCommercialData(workerApi, "worker");

  for (const p of people) await p.context.close();
});
