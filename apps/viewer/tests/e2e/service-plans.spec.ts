import { expect, test, type Browser, type Page } from "@playwright/test";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { hue, pixelAt } from "./helpers";
import { addMember, call, manage, open3D, person, signIn, taskColors, uploadVersion, type Person } from "./team";

// Recurring maintenance and the 3D overlay switch (v0.6.0 CP2), full stack, through the browser:
// 1. the owner of Harbour Workshop switches Construction / Service / None on the same building (pixels included);
// 2–4. a fixed-calendar plan from the form to an approved order, and a completion-based plan that moves only on
//      accepted work; the scheduler runs as `manage.py service_tick --date` (twice: no duplicate);
// 5. pause, resume, missed dates and a cancelled order that asks for the next date;
// 6. equipment removed in a revision and returned: due dates stay, the 3D location is withheld until confirmed;
// 7–8. what technicians, construction roles and old roles see; long pages reach every action; Finnish labels.

const DEMO_DIR = "../../../../backend/demo/";
const HARBOUR = [1, 2, 3].map((v) => readFileSync(fileURLToPath(new URL(`${DEMO_DIR}harbour-workshop-v${v}.ifc`, import.meta.url))));
const MANIFEST = JSON.parse(readFileSync(fileURLToPath(new URL(`${DEMO_DIR}harbour-workshop.manifest.json`, import.meta.url)), "utf8")) as {
  equipment: { code: string; global_id: string; name: string }[];
};
const gid = (code: string) => MANIFEST.equipment.find((e) => e.code === code)!.global_id;

const day = (n = 0) => new Date(Date.now() + n * 86_400_000).toISOString().slice(0, 10);
const serviceUrl = (projectId: string, rest = "") => `/#/projects/${projectId}/service${rest}`;
async function openService(page: Page, projectId: string, rest = "") {
  await page.goto("/#/projects");
  await page.goto(serviceUrl(projectId, rest));
}
const status = async (page: Page, url: string) => (await page.request.get(url)).status();
const idIn = (page: Page) => page.url().split("/").at(-1)!;

/** One run of the scheduler on the e2e database, for today. It covers every project of the database, so tests count
 * their own plans' orders rather than the run's totals (and never move the date, which would move other tests' plans). */
function tick(): { evaluated: number; created: number; skipped: number; failures: unknown[] } {
  const r = JSON.parse(manage("service_tick", "--date", day(), "--json"));
  return { evaluated: r.evaluated, created: r.orders_created, skipped: r.skipped_occurrences, failures: r.failures };
}

// --- the seeded Harbour Workshop -------------------------------------------------------------------------------------

const STORAGE = process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`;
const ACCOUNTS = `${STORAGE}/harbour-accounts.txt`;

/** Seeds Harbour Workshop once per e2e database (the server empties storage and database together); username → password. */
function harbourAccounts(): Record<string, string> {
  if (!existsSync(ACCOUNTS)) manage("seed_harbour_demo", "--credentials-file", ACCOUNTS);
  return Object.fromEntries([...readFileSync(ACCOUNTS, "utf8").matchAll(/^ {2}\S+\s+(harbour\.\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
}
async function harbour(browser: Browser, username: string) {
  const who = await signIn(browser, username, harbourAccounts()[username]);
  const projects = await call<{ id: string; name: string }[]>(who.page, "GET", "/api/projects/");
  return { who, projectId: projects.find((p) => p.name === "Harbour Workshop (demo)")!.id };
}

// --- a fresh project with Harbour v1 ----------------------------------------------------------------------------------

async function workshop(owner: Person, name: string) {
  const p = await call<{ id: string }>(owner.page, "POST", "/api/projects/", { name });
  const m = await call<{ id: string }>(owner.page, "POST", `/api/projects/${p.id}/models/`, { name: "Workshop" });
  const versionId = await uploadVersion(owner.page, m.id, HARBOUR[0], "harbour-workshop-v1.ifc");
  return { projectId: p.id, modelId: m.id, versionId };
}
interface AssetRow {
  id: string;
  row_version: number;
}
const register = (page: Page, projectId: string, versionId: string, code: string, name: string) =>
  call<AssetRow>(page, "POST", `/api/projects/${projectId}/assets/`, { version_id: versionId, global_id: gid(code), code, name });
interface PlanRow {
  id: string;
  row_version: number;
  next_due: string | null;
  needs_reset: boolean;
  orders: { id: string }[];
}
const newPlan = (page: Page, assetId: string, body: Record<string, unknown>) =>
  call<PlanRow>(page, "POST", `/api/assets/${assetId}/plans/`, { kind: "preventive", basis: "calendar", interval_unit: "month", interval_count: 1, lead_days: 14, ...body });
interface OrderRow {
  id: string;
  number: number;
  row_version: number;
  status: string;
  checklist: { id: number }[];
  occurrence_date: string | null;
}
const ordersOf = async (page: Page, projectId: string, planId: string) =>
  (await call<{ results: OrderRow[] }>(page, "GET", `/api/projects/${projectId}/work-orders/?plan=${planId}`)).results;

async function closeAll(...people: Person[]) {
  for (const p of people) await p.context.close();
}

// --- 1 and 7: the owner's three layers on one building ----------------------------------------------------------------

/** Isolates one element, frames it and returns screen points that hit only it. */
async function pointsOn(page: Page, globalId: string) {
  await page.evaluate(async (g) => {
    await window.__bim1.engine!.isolate([g]);
    await window.__bim1.engine!.fit([g]);
  }, globalId);
  const box = (await page.locator("#viewport").boundingBox())!;
  const points: { x: number; y: number }[] = [];
  for (let fy = 0.2; fy <= 0.8 && points.length < 3; fy += 0.05) {
    for (let fx = 0.2; fx <= 0.8 && points.length < 3; fx += 0.05) {
      const x = Math.round(box.x + box.width * fx), y = Math.round(box.y + box.height * fy);
      const hits = await page.evaluate(([px, py]) => Promise.all([[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]].map(([dx, dy]) => window.__bim1.engine!.pickAt(px + dx, py + dy))), [x, y]);
      if (hits.every((h) => h === globalId)) points.push({ x, y });
    }
  }
  expect(points.length, `points on ${globalId}`).toBeGreaterThan(0);
  return points;
}
const hueAt = async (page: Page, p: { x: number; y: number }) => hue(await pixelAt(page, p.x, p.y));

test("the owner switches Construction, Service and None on the same building, under selection and AI highlight", async ({ browser }) => {
  test.setTimeout(240_000);
  const { who: owner, projectId } = await harbour(browser, "harbour.owner");
  const o = owner.page;
  await open3D(o, projectId);
  const mode = o.getByTestId("task-mode");
  await expect(mode).toHaveValue("construction"); // as before v0.6.0 CP2
  await expect(mode.locator("option")).toHaveText(["Construction tasks", "Service", "None"]);
  await expect(o.getByTestId("task-legend")).toBeVisible();
  await expect.poll(async () => Object.keys(await taskColors(o)).length).toBe(4); // the seeded construction tasks

  await mode.selectOption("service");
  const legend = o.getByTestId("service-legend");
  await expect(o.getByTestId("see-through").locator("input")).toBeChecked();
  await expect(legend.locator("li")).toHaveCount(6);
  await expect(legend.locator('li[data-state="overdue"]')).toContainText("Overdue");
  // SD-02 went missing and came back, EL-02 changed class: listed, never coloured.
  const uncertain = o.getByTestId("service-uncertain");
  await expect(uncertain).toContainText("SD-02");
  await expect(uncertain).toContainText("EL-02");
  const colors = await taskColors(o);
  expect(colors[gid("SD-02")]).toBeUndefined();
  expect(colors[gid("EL-02")]).toBeUndefined();
  const { versionId } = await o.evaluate(() => window.__bim1.source());
  const overlay = await call<{ elements: { code: string; global_id: string }[] }>(o, "GET", `/api/versions/${versionId}/service-overlay/`);
  expect(overlay.elements.map((e) => e.code)).not.toContain("WIN-G-01"); // retired: no colour
  expect(Object.keys(colors).sort()).toEqual(overlay.elements.map((e) => e.global_id).sort());
  expect(colors[gid("EL-01")]).toBe("#b91c1c"); // a missed monthly test: overdue
  expect(colors[gid("AHU-01")]).toBe("#b91c1c"); // awaiting review, but past its date: overdue comes first
  expect(colors[gid("FD-01")]).toBe("#f97316"); // started ahead of its date: in progress
  expect(colors[gid("SD-01")]).toBe("#6b7280"); // covered during the paint works: out of service
  expect(colors[gid("DB-01")]).toBe("#facc15"); // due within 30 days
  expect(colors[gid("FLT-01")]).toBe("#16a34a"); // the accepted filter change moved the plan on
  expect(colors[gid("WIN-G-02")]).toBe("#cbd5e1"); // its only plan is paused: neutral, never green

  // Pixels: overlay < AI highlight < selection, and None gives the model's own appearance back.
  const ahu = gid("AHU-01");
  const [p] = await pointsOn(o, ahu);
  await expect.poll(() => hueAt(o, p)).toBe("red");
  await o.evaluate((g) => window.__bim1.engine!.setAiHighlight([g]), ahu);
  await expect.poll(() => hueAt(o, p)).toBe("indigo");
  await o.evaluate((g) => window.__bim1.selectElement(g), ahu);
  await expect.poll(() => hueAt(o, p)).toBe("cyan");
  await o.evaluate(() => window.__bim1.selectElement(null));
  await expect.poll(() => hueAt(o, p)).toBe("indigo");
  await o.evaluate(() => window.__bim1.engine!.setAiHighlight(null));
  await expect.poll(() => hueAt(o, p)).toBe("red");
  await mode.selectOption("none");
  await expect.poll(() => taskColors(o)).toEqual({});
  await expect.poll(() => o.evaluate(() => window.__bim1.xray())).toEqual([]); // no see-through either
  await expect.poll(() => hueAt(o, p)).not.toBe("red");
  await mode.selectOption("construction");
  await expect.poll(async () => Object.keys(await taskColors(o)).length).toBe(4);
  expect((await taskColors(o))[ahu]).toBeUndefined();
  await closeAll(owner);
});

// --- 2, 3 and 4: plans from the form to approved work -----------------------------------------------------------------

test("a monthly plan is created with a date preview, the scheduler makes one order, and the technician's work is approved", async ({ browser }) => {
  test.setTimeout(420_000);
  const owner = await person(browser, "owner");
  const fiona = await person(browser, "fiona");
  const tess = await person(browser, "tess");
  const tom = await person(browser, "tom");
  const { projectId, versionId } = await workshop(owner, "Workshop plans");
  await addMember(owner, projectId, fiona, "facility_manager");
  await addMember(owner, projectId, tess, "technician");
  await addMember(owner, projectId, tom, "technician");
  const f = fiona.page;
  const ahu = await register(f, projectId, versionId, "AHU-01", "Air handling unit");
  const filter = await register(f, projectId, versionId, "FLT-01", "Supply air filter");
  const first = day(10);

  await test.step("2. the facility manager creates a fixed-calendar plan and checks its dates first", async () => {
    await openService(f, projectId, `/assets/${ahu.id}`);
    await expect(f.getByTestId("asset-plans")).toContainText("This asset has no maintenance plan.");
    await f.getByTestId("new-plan").locator("summary").click();
    const form = f.getByTestId("new-plan-form");
    await form.getByLabel("Title").fill("Monthly AHU check");
    await form.getByLabel("Schedule type").selectOption("calendar");
    await form.getByLabel("Every").fill("1");
    await form.getByLabel("Unit").selectOption("month");
    await form.getByLabel("First due date").fill(first);
    await form.getByLabel("Create order ahead (days)").fill("14");
    await form.getByLabel("Default technician").selectOption({ label: tess.username });
    await form.getByRole("button", { name: "Add item" }).click();
    await form.getByLabel("What to check").first().fill("Belt tension within limits");
    await expect(form.getByRole("button", { name: "Check dates" })).toBeVisible();
    await form.getByRole("button", { name: "Check dates" }).click();
    const preview = f.getByTestId("plan-preview");
    await expect(preview.locator("li").first()).toHaveAttribute("data-due", first);
    expect(await preview.locator("li").count()).toBeGreaterThan(2);
    // Changing a date asks for a new preview before anything is saved.
    await form.getByLabel("Every").fill("2");
    await expect(form.getByRole("button", { name: "Check dates" })).toBeVisible();
    await form.getByLabel("Every").fill("1");
    await form.getByRole("button", { name: "Check dates" }).click();
    await form.getByRole("button", { name: "Create plan" }).click();
    await expect(f.getByTestId("plan-head")).toContainText("MP-1 · Monthly AHU check");
    await expect(f.getByTestId("plan-head").getByTestId("plan-state")).toHaveText("Active");
    await expect(f.getByTestId("plan-next-dates").locator("li").first()).toHaveAttribute("data-due", first);
  });
  const planId = idIn(f);

  await test.step("3. the scheduler creates one order, and a second run creates none", async () => {
    expect(tick().failures).toEqual([]);
    expect((await ordersOf(f, projectId, planId)).map((o) => o.occurrence_date)).toEqual([first]);
    expect(tick().failures).toEqual([]);
    expect((await ordersOf(f, projectId, planId)).map((o) => o.occurrence_date)).toEqual([first]); // no duplicate
    await openService(f, projectId, "/due");
    const row = f.getByTestId("due-table").locator("tr", { hasText: "Monthly AHU check" });
    await expect(row).toContainText("WO-1");
    await expect(row).toContainText(tess.username);
    await expect(row.getByTestId("due-flag").first()).toHaveText("Due soon");
    await openService(f, projectId, `/assets/${ahu.id}`);
    await expect(f.getByTestId("asset-plans")).toContainText("MP-1 · Monthly AHU check");
    await expect(f.getByTestId("asset-plans").getByTestId("due-flag").first()).toHaveText("Due soon");
  });

  await test.step("4. the technician sees only their own scheduled work, opens it in 3D and submits it; the manager approves", async () => {
    const t = tess.page;
    await openService(t, projectId);
    await t.getByTestId("my-orders").getByRole("link", { name: /Monthly AHU check/ }).click();
    await expect(t.getByTestId("order-head")).toBeVisible();
    const orderId = idIn(t);
    const facts = t.locator("dl.svc-facts").first();
    await expect(facts).toContainText(`Scheduled for`);
    await expect(facts).not.toContainText("MP-1"); // no plan details for technicians
    expect(await status(t, `/api/maintenance-plans/${planId}/`)).toBe(403);
    expect(await status(t, `/api/projects/${projectId}/maintenance-plans/`)).toBe(403);
    expect(await status(t, `/api/projects/${projectId}/service/due/`)).toBe(403);
    await t.getByRole("button", { name: "Show in 3D" }).click();
    await t.waitForFunction((g) => window.__bim1.selected() === g, gid("AHU-01"), { timeout: 45_000 });
    await expect(t.getByTestId("xray-note")).toBeVisible();
    // The note appears as drawing starts; the see-through is complete when xrayBusy() turns false.
    await expect.poll(() => t.evaluate(() => window.__bim1.xrayBusy())).toBe(false);
    expect(await t.evaluate(() => window.__bim1.xray())).toEqual([gid("AHU-01")]);
    await t.getByTestId("xray-note").getByRole("button", { name: "Show normally" }).click();
    await expect(t.getByTestId("xray-note")).toHaveCount(0);
    // The technician's service layer keeps its own see-through: their own equipment only.
    await expect.poll(() => t.evaluate(() => window.__bim1.xray())).toEqual([gid("AHU-01")]);
    await t.getByTestId("see-through").locator("input").uncheck();
    await expect.poll(() => t.evaluate(() => window.__bim1.xray())).toEqual([]);
    await openService(t, projectId, `/orders/${orderId}`);
    await t.getByTestId("start-work").click();
    await t.getByText("Complete and submit the work").click();
    const form = t.getByTestId("completion-form");
    await form.getByLabel("Work done").fill("Belt tensioned, fan current 3.9 A.");
    await form.getByLabel("Condition you found").selectOption("good");
    await form.getByLabel("Belt tension within limits *").selectOption("ok");
    await form.getByRole("button", { name: "Submit for review" }).click();
    await expect(t.getByTestId("waiting-review")).toBeVisible();

    await openService(tom.page, projectId);
    await expect(tom.page.getByTestId("my-orders")).not.toContainText("Monthly AHU check");

    await openService(f, projectId, `/plans/${planId}`);
    await f.getByTestId("plan-order-table").getByRole("link", { name: /WO-1/ }).click();
    await f.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await f.getByTestId("approve").getByRole("button", { name: "Approve" }).click();
    await expect(f.getByTestId("order-status").first()).toHaveText("Completed");
    // A fixed calendar does not move with the work: the next date is still a month after the first.
    const plan = await call<PlanRow>(f, "GET", `/api/maintenance-plans/${planId}/`);
    expect(plan.next_due! > first).toBe(true);
  });

  await test.step("4. a completion-based plan moves only when work is accepted, counted from the day it was done", async () => {
    const plan = await newPlan(f, filter.id, { basis: "completion", title: "Filter change", interval_count: 6, first_due: day(3), default_assignee_id: tess.id, review_required: true });
    tick();
    const [order] = await ordersOf(f, projectId, plan.id);
    const t = tess.page;
    await call(t, "POST", `/api/work-orders/${order.id}/status/`, { row_version: order.row_version, status: "in_progress" });
    const now = await call<OrderRow>(t, "GET", `/api/work-orders/${order.id}/`);
    await call(t, "POST", `/api/work-orders/${order.id}/submit/`, { row_version: now.row_version, performed_on: day(-1), work_done: "Changed the filter.", condition: "good", results: {} });
    expect((await call<PlanRow>(f, "GET", `/api/maintenance-plans/${plan.id}/`)).next_due).toBeNull(); // submitted, not accepted: no next date yet
    const waiting = await call<OrderRow>(f, "GET", `/api/work-orders/${order.id}/`);
    await call(f, "POST", `/api/work-orders/${order.id}/review/`, { row_version: waiting.row_version, decision: "approve", note: "" });
    const moved = (await call<PlanRow>(f, "GET", `/api/maintenance-plans/${plan.id}/`)).next_due!;
    const expected = new Date(`${day(-1)}T00:00:00Z`);
    expected.setUTCMonth(expected.getUTCMonth() + 6);
    expect(moved.slice(0, 7)).toBe(expected.toISOString().slice(0, 7));
    await openService(f, projectId, `/plans/${plan.id}`);
    await expect(f.getByTestId("plan-events-list")).toContainText("Next date set");
  });
  await closeAll(owner, fiona, tess, tom);
});

// --- 5: pause, resume, missed dates, cancellation ---------------------------------------------------------------------

test("missed dates are shown before saving, pausing stops orders, and a cancelled order asks for the next date", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "owner");
  const fiona = await person(browser, "fiona");
  const { projectId, versionId } = await workshop(owner, "Workshop pauses");
  await addMember(owner, projectId, fiona, "facility_manager");
  const f = fiona.page;
  const light = await register(f, projectId, versionId, "EL-01", "Emergency exit light");
  const pump = await register(f, projectId, versionId, "P-01", "Heating pump");

  await test.step("a plan that started months ago: the earlier dates are listed as skipped before it is saved", async () => {
    await openService(f, projectId, `/assets/${light.id}`);
    await f.getByTestId("new-plan").locator("summary").click();
    const form = f.getByTestId("new-plan-form");
    await form.getByLabel("Title").fill("Monthly emergency light test");
    await form.locator("select").first().selectOption("inspection"); // Type (the first field of the grid)
    await form.getByLabel("First due date").fill(day(-95));
    await form.getByRole("button", { name: "Check dates" }).click();
    await expect(f.getByTestId("preview-skipped")).toContainText("earlier dates will be recorded as skipped");
    await form.getByRole("button", { name: "Create plan" }).click();
    await expect(f.getByTestId("plan-head")).toContainText("Monthly emergency light test");
  });
  const planId = idIn(f);

  await test.step("the scheduler orders only the latest missed date and records the rest as skipped", async () => {
    tick();
    const orders = await ordersOf(f, projectId, planId);
    expect(orders.filter((o) => o.occurrence_date! < day())).toHaveLength(1);
    await f.reload();
    await expect(f.getByTestId("plan-events-list")).toContainText("Dates skipped");
    await expect(f.getByTestId("plan-head").getByTestId("due-flag").first()).toHaveText("Overdue");
  });

  await test.step("5. paused, the plan creates nothing; resumed, its history and orders are all still there", async () => {
    const pause = f.getByTestId("plan-pause");
    await pause.getByRole("button", { name: "Pause plan" }).click();
    await pause.getByRole("button", { name: "Pause plan" }).click();
    await expect(pause.getByRole("alert")).toContainText("Write a short text first");
    await pause.getByRole("textbox").fill("Lights replaced next week.");
    await pause.getByRole("button", { name: "Pause plan" }).click();
    await expect(f.getByTestId("plan-head").getByTestId("plan-state")).toHaveText("Paused");
    const before = (await ordersOf(f, projectId, planId)).length;
    tick();
    expect(await ordersOf(f, projectId, planId)).toHaveLength(before);
    const resume = f.getByTestId("plan-resume");
    await resume.getByRole("button", { name: "Resume plan" }).click();
    await resume.getByRole("button", { name: "Resume plan" }).click();
    await expect(f.getByTestId("plan-head").getByTestId("plan-state")).toHaveText("Active");
    await expect(f.getByTestId("plan-order-table").locator("tbody tr")).toHaveCount(before);
    await expect(f.getByTestId("plan-events-list")).toContainText("Lights replaced next week.");
    await expect(f.getByTestId("plan-events-list")).toContainText("Scheduler"); // the scheduler, never a person
  });

  await test.step("5. a cancelled order of a completion-based plan: the plan waits for the manager's next date", async () => {
    const plan = await newPlan(f, pump.id, { basis: "completion", title: "Pump inspection", kind: "inspection", interval_count: 3, first_due: day(2) });
    tick();
    const [order] = await ordersOf(f, projectId, plan.id);
    await call(f, "POST", `/api/work-orders/${order.id}/status/`, { row_version: order.row_version, status: "cancelled", comment: "Pump replaced first." });
    tick();
    expect(await ordersOf(f, projectId, plan.id)).toHaveLength(1); // nothing new until the manager sets a date
    await openService(f, projectId, "/due/reset_needed");
    await f.getByTestId("due-table").getByRole("link", { name: /Pump inspection/ }).click();
    await expect(f.getByTestId("plan-reset-needed")).toBeVisible();
    const form = f.getByTestId("plan-schedule-form");
    await form.locator('input[type="date"]').fill(day(20));
    await form.getByLabel("Reason").fill("New pump installed; inspect it after commissioning.");
    await form.getByRole("button", { name: "Check dates" }).click();
    await expect(f.getByTestId("schedule-preview").locator("li").first()).toHaveAttribute("data-due", day(20));
    await form.getByRole("button", { name: "Save dates" }).click();
    await expect(f.getByTestId("plan-reset-needed")).toHaveCount(0);
    expect((await call<PlanRow>(f, "GET", `/api/maintenance-plans/${plan.id}/`)).needs_reset).toBe(false);
  });
  await closeAll(owner, fiona);
});

// --- 6: removal, return and explicit confirmation ---------------------------------------------------------------------

test("equipment removed in a revision keeps its due dates without a 3D location until a manager confirms it", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "owner");
  const fiona = await person(browser, "fiona");
  const { projectId, modelId, versionId } = await workshop(owner, "Workshop revisions");
  await addMember(owner, projectId, fiona, "facility_manager");
  const f = fiona.page;
  const sd = await register(f, projectId, versionId, "SD-02", "Smoke detector, store");
  const el = await register(f, projectId, versionId, "EL-02", "Emergency exit light, fire door");
  const plan = await newPlan(f, sd.id, { title: "Yearly smoke detector test", kind: "inspection", interval_unit: "year", first_due: day(10) });
  await newPlan(f, el.id, { title: "Monthly light test", kind: "inspection", first_due: day(40) });
  tick();
  expect((await ordersOf(f, projectId, plan.id)).map((o) => o.occurrence_date)).toEqual([day(10)]);
  const nextDue = (await call<PlanRow>(f, "GET", `/api/maintenance-plans/${plan.id}/`)).next_due;

  await test.step("6. v2 removes SD-02: the plan and its order stay due, the location is withheld", async () => {
    // A page opened while the location was still confirmed: the click checks again and does not focus (CP3-D11).
    await openService(f, projectId, `/assets/${sd.id}`);
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeEnabled();
    await uploadVersion(owner.page, modelId, HARBOUR[1], "harbour-workshop-v2.ifc");
    const before = f.url();
    await f.getByRole("button", { name: "Show in 3D" }).click();
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
    await expect(f.getByTestId("show3d-held")).toHaveText("Not shown in 3D: location uncertain");
    expect(f.url()).toBe(before);
    await openService(f, projectId, `/assets/${sd.id}`);
    await expect(f.getByTestId("asset-location")).toContainText("not in the current model version");
    await expect(f.getByTestId("confirm-location")).toHaveCount(0);
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
    await expect(f.getByRole("button", { name: "Show in 3D" })).toHaveAccessibleDescription("Not shown in 3D: location uncertain");
    await expect(f.getByTestId("asset-plans")).toContainText("Yearly smoke detector test");
    await openService(f, projectId, "/due/location_uncertain");
    await expect(f.getByTestId("due-table")).toContainText("SD-02");
    await expect(f.getByTestId("due-table")).toContainText("EL-02"); // changed class: an identity review first
    for (const code of ["SD-02", "EL-02"]) {
      const r = f.getByTestId("due-table").locator("tr", { hasText: code });
      await expect(r.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
      await expect(r.getByTestId("show3d-held")).toBeVisible();
    }
    expect((await call<PlanRow>(f, "GET", `/api/maintenance-plans/${plan.id}/`)).next_due).toBe(nextDue);
    expect((await ordersOf(f, projectId, plan.id)).map((o) => o.status)).toEqual(["open"]); // the order stays due
    await openService(f, projectId, `/assets/${el.id}`);
    await expect(f.getByTestId("asset-location")).toContainText("An owner or manager has to resolve the review");
    await expect(f.getByTestId("confirm-location")).toHaveCount(0);
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled(); // identity review: no focus either
    await openService(f, projectId, `/plans/${plan.id}`);
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
  });

  await test.step("6. v3 returns SD-02: still held until the facility manager checks and confirms it", async () => {
    await uploadVersion(owner.page, modelId, HARBOUR[2], "harbour-workshop-v3.ifc");
    await openService(f, projectId, `/assets/${sd.id}`);
    await expect(f.getByTestId("asset-location")).toContainText("missing in between");
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled(); // came back: not yet confirmed
    const confirm = f.getByTestId("confirm-location");
    await confirm.getByRole("button", { name: "Confirm location" }).click();
    await confirm.getByRole("textbox").fill("Checked on site: same detector, same ceiling position.");
    await confirm.getByRole("button", { name: "Confirm location" }).click();
    await expect(f.getByTestId("asset-location")).toHaveCount(0);
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeEnabled();
    await expect(f.getByTestId("show3d-held")).toHaveCount(0);
    await expect(f.getByTestId("events")).toContainText("Location confirmed");
    await expect(f.getByTestId("events")).toContainText("same ceiling position");
    await f.getByRole("button", { name: "Show in 3D" }).click(); // confirmed: the focus works again
    await f.waitForFunction((g) => window.__bim1.selected() === g, gid("SD-02"), { timeout: 45_000 });
  });
  await closeAll(owner, fiona);
});

test("held locations in the Harbour demo never get a service focus, on any page and for any role", async ({ browser }) => {
  test.setTimeout(180_000);
  const { who: fm, projectId } = await harbour(browser, "harbour.facility");
  const f = fm.page;
  await openService(f, projectId, "/due");
  for (const code of ["EL-02", "SD-02"]) {
    const r = f.getByTestId("due-table").locator("tr", { hasText: code }).first();
    await expect(r.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
  }
  const ahu = f.getByTestId("due-table").locator("tr", { hasText: "AHU-01" }).first();
  await expect(ahu.getByRole("button", { name: "Show in 3D" })).toBeEnabled();
  await openService(f, projectId, "/assets");
  for (const code of ["EL-02", "SD-02"]) {
    const r = f.locator("tr", { hasText: code }).first();
    await expect(r.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
    await r.getByRole("link", { name: code }).click();
    await expect(f.getByTestId("asset-location")).toBeVisible();
    await expect(f.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
    await expect(f.getByTestId("show3d-held")).toBeVisible();
    await openService(f, projectId, "/assets");
  }
  // The technician's own EL-02 order: the warning, a due order, and no focus.
  const { who: tech } = await harbour(browser, "harbour.technician-b");
  const t = tech.page;
  await openService(t, projectId);
  const card = t.getByTestId("my-orders").locator("article", { hasText: "EL-02 ·" }).first();
  await expect(card.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
  await card.locator(".task-top a").click();
  await expect(t.getByTestId("order-head")).toBeVisible();
  await expect(t.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
  await expect(t.getByTestId("show3d-held")).toBeVisible();
  await closeAll(fm, tech);
});

// --- 7 and 8: roles, long pages, Finnish -------------------------------------------------------------------------------

test("technicians see only their own targets, construction roles no service data, and long pages reach every action", async ({ browser }) => {
  test.setTimeout(300_000);
  const { who: tech, projectId } = await harbour(browser, "harbour.technician-a");
  const t = tech.page;
  await open3D(t, projectId);
  const mode = t.getByTestId("task-mode");
  await expect(mode).toHaveValue("service");
  await expect(mode.locator("option")).toHaveText(["My service work", "None"]);
  await expect(t.getByTestId("service-legend")).toBeVisible();
  // Technician A works on the AHU, the filter, the pump: never technician B's lights, detectors or door.
  const mine = await taskColors(t);
  expect(Object.keys(mine).sort()).toEqual([gid("AHU-01"), gid("P-01")].sort());
  for (const code of ["EL-01", "SD-01", "FD-01", "DB-01"]) expect(mine[gid(code)]).toBeUndefined();
  const { versionId } = await t.evaluate(() => window.__bim1.source());
  const overlay = await call<{ scope: string; elements: { code: string }[] }>(t, "GET", `/api/versions/${versionId}/service-overlay/`);
  expect(overlay.scope).toBe("mine");
  expect(overlay.elements.map((e) => e.code).sort()).toEqual(["AHU-01", "P-01"]);
  expect(await status(t, `/api/projects/${projectId}/maintenance-plans/`)).toBe(403);

  for (const username of ["harbour.worker", "harbour.site-manager", "harbour.logistics", "harbour.viewer"]) {
    const { who } = await harbour(browser, username);
    const p = who.page;
    expect(await status(p, `/api/versions/${versionId}/service-overlay/`), username).toBe(403);
    expect(await status(p, `/api/projects/${projectId}/service/due/`), username).toBe(403);
    expect(await status(p, `/api/projects/${projectId}/maintenance-plans/`), username).toBe(403);
    if (username === "harbour.worker" || username === "harbour.site-manager") {
      await open3D(p, projectId);
      await expect(p.getByTestId("task-mode").locator("option")).not.toContainText(["Service"]);
      await expect(p.getByTestId("service-legend")).toHaveCount(0);
    }
    await who.context.close();
  }

  await test.step("8. on a short window, every action of a long page can be reached by scrolling and with the keyboard", async () => {
    const { who: fm } = await harbour(browser, "harbour.facility");
    const f = fm.page;
    await f.setViewportSize({ width: 1280, height: 560 });
    await openService(f, projectId, "/plans");
    await f.getByTestId("plan-table").getByRole("link", { name: /Quarterly AHU service/ }).click();
    await expect(f.getByTestId("plan-head")).toBeVisible();
    const last = f.getByTestId("plan-edit").locator("summary");
    await last.scrollIntoViewIfNeeded();
    await expect(last).toBeInViewport();
    await f.getByTestId("plan-head").click();
    let reached = false;
    for (let i = 0; i < 60 && !reached; i++) {
      await f.keyboard.press("Tab");
      reached = await last.evaluate((s) => s === document.activeElement);
    }
    expect(reached, "the last fold is reached with Tab").toBe(true);
    await expect(last).toBeInViewport();
    await f.keyboard.press("Enter");
    const save = f.getByTestId("plan-edit-form").getByRole("button", { name: "Save changes" });
    await save.scrollIntoViewIfNeeded();
    await expect(save).toBeInViewport();

    // Finnish: the due list and the plan words.
    await f.evaluate(() => localStorage.setItem("bim.lang", "fi"));
    await f.reload(); // the language is read at start-up
    await openService(f, projectId, "/due");
    await expect(f.locator("nav.subtabs").getByRole("link", { name: "Erääntyvät" })).toBeVisible();
    await expect(f.getByTestId("due-chips")).toContainText("Myöhässä");
    await f.evaluate(() => localStorage.setItem("bim.lang", "en"));
    await fm.context.close();
  });
  await tech.context.close();
});
