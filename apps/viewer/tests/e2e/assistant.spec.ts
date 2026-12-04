import { expect, test, type Page } from "@playwright/test";
import { hue, pixelsAt, type Hue } from "./helpers";
import { addMember, call, manage, open3D, person, project, seedDemo, signIn, uploadVersion, DEMO } from "./team";

// The assistant panel (v0.5.0 CP2) with the scripted test provider (AI_PROVIDER=fake in e2e-server.sh): no model,
// reproducible answers, labelled "not AI". 3D actions are checked on rendered pixels and on the engine's AI layer.
//
// Needs the local e2e backend (seeds the demo and sets ai_mode through manage.py).
test.skip(!!process.env.E2E_BASE_URL, "seeds the demo and sets the assistant policy through the local backend");

const PROJECT = "Riverside Clinic (demo)";
const panel = (page: Page) => page.getByTestId("assistant-panel");
const lastTurn = (page: Page) => panel(page).getByTestId("ai-turn").last();
const ai = (page: Page) => page.evaluate(() => window.__bim1.ai());

interface AskBody {
  status: string;
  viewer_targets: { source: string; suggested: string | null; targets: { ref: string; global_id: string; version: string }[] };
  references: Record<string, { kind: string; assignee?: string | null; supplier?: string }>;
}

/** Asks through the panel and returns the server's JSON answer. */
async function ask(page: Page, question: string): Promise<AskBody> {
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/") && r.request().method() === "POST");
  await panel(page).getByTestId("ai-input").fill(question);
  await panel(page).getByTestId("ai-send").click();
  const r = await response;
  expect(r.ok(), `ask → ${r.status()}`).toBeTruthy();
  await expect(lastTurn(page).getByTestId("ai-answer")).toBeVisible();
  return (await r.json()) as AskBody;
}

async function openPanel(page: Page) {
  await expect(page.locator("#btn-assistant")).toBeVisible();
  if (await panel(page).isHidden()) await page.locator("#btn-assistant").click();
  await expect(panel(page)).toBeVisible();
}

/** Screen points over the given elements (well inside them), found by picking a grid over the 3D view. */
async function pointsOf(page: Page, gids: readonly string[] | null, wanted = 1) {
  const box = (await page.locator("#viewport").boundingBox())!;
  const found = new Map<string, { gid: string; x: number; y: number }>();
  for (let fy = 0.15; fy <= 0.85; fy += 0.035) {
    for (let fx = 0.15; fx <= 0.85; fx += 0.035) {
      const x = Math.round(box.x + box.width * fx);
      const y = Math.round(box.y + box.height * fy);
      const picks = await page.evaluate(
        ([px, py]) => Promise.all([[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]].map(([dx, dy]) => window.__bim1.engine!.pickAt(px + dx, py + dy))),
        [x, y],
      );
      const gid = picks[0];
      const inSet = gid && (gids === null ? true : gids.includes(gid));
      if (gid && inSet && picks.every((g) => g === gid) && !found.has(gid)) found.set(gid, { gid, x, y });
      if (found.size >= wanted) return [...found.values()];
    }
  }
  return [...found.values()];
}

async function hues(page: Page, points: readonly { x: number; y: number }[]): Promise<Hue[]> {
  return (await pixelsAt(page, points)).map(hue);
}

const camera = (page: Page) => page.evaluate(async () => (await window.__bim1.engine!.captureView()).camera);
const near = (a: { position: number[]; target: number[] } | null, b: { position: number[]; target: number[] } | null) =>
  !!a && !!b && [...a.position, ...a.target].every((v, i) => Math.abs(v - [...b.position, ...b.target][i]) < 1e-3);

/** Waits until the camera stops moving (fits are animated). */
async function settled(page: Page) {
  let last = await camera(page);
  await expect
    .poll(async () => {
      await page.waitForTimeout(250);
      const now = await camera(page);
      const still = near(now, last);
      last = now;
      return still;
    })
    .toBeTruthy();
}

let demo: Record<string, string>;

test.beforeAll(() => {
  demo = seedDemo();
  manage("ai_policy", "--project", PROJECT, "--mode", "local");
});

test("manager: overdue tasks, user-activated highlight, selection precedence, isolate and restore", async ({ browser }) => {
  test.setTimeout(240_000);
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  const projects = await call<{ id: string; name: string }[]>(page, "GET", "/api/projects/");
  const projectId = projects.find((p) => p.name === PROJECT)!.id;
  await open3D(page, projectId);
  await openPanel(page);
  await expect(panel(page).getByTestId("ai-provider")).toHaveText("Scripted test provider · not AI");
  await expect(panel(page).getByTestId("ai-context")).toContainText("Architecture and MEP");
  await expect(panel(page).getByTestId("ai-context")).toContainText("nothing selected");
  // The rest of the page still works with the panel open: the task layer is drawn.
  await expect.poll(async () => Object.keys(await page.evaluate(() => window.__bim1.taskColors())).length).toBeGreaterThan(3);

  const cameraBefore = await camera(page);
  const a = await ask(page, "Which tasks are overdue? Highlight them in 3D.");
  expect(a.status).toBe("answered");
  expect(a.viewer_targets.source).toBe("suggestion");
  expect(a.viewer_targets.suggested).toBe("highlight");
  const gids = a.viewer_targets.targets.map((t) => t.global_id);
  expect(gids.length).toBeGreaterThanOrEqual(2);
  const turn = lastTurn(page);
  await expect(turn.getByTestId("ai-answer")).toContainText("Scripted test answer (not AI)");
  await expect(turn.locator(".ref-card.task").first()).toBeVisible();
  await expect(turn.getByTestId("ai-actions")).toContainText(`Suggested: Highlight · ${gids.length} elements in 3D`);
  // Nothing happened in 3D on its own.
  expect(await ai(page)).toEqual({ highlighted: [], canRestore: false, layer: [] });
  await expect(page.getByTestId("ai-legend")).toBeHidden();
  expect(near(await camera(page), cameraBefore), "the camera did not move by itself").toBeTruthy();
  // The page fits the window with the panel open (the top bar wraps at this width): nothing scrolls.
  expect(await page.evaluate(() => document.scrollingElement!.scrollHeight <= window.innerHeight)).toBeTruthy();

  // Focus: the camera fits the targets, which are drawn in the AI colour. (Both are on the ground floor, under the
  // first-floor slab, so Focus alone does not make them visible: Isolate below does.)
  await turn.locator('button[data-action="focus"]').click();
  await expect.poll(async () => (await ai(page)).layer.sort()).toEqual([...gids].sort());
  await expect(page.getByTestId("ai-legend")).toContainText(`AI highlight · ${gids.length} elements`);
  await settled(page);
  expect(near(await camera(page), cameraBefore), "focus moved the camera").toBeFalsy();

  // Isolate: only the targets stay visible, in the AI colour.
  await turn.locator('button[data-action="isolate"]').click();
  await settled(page);
  const seen = await pointsOf(page, null, 40);
  expect(seen.length, "elements visible after Isolate").toBeGreaterThan(0);
  expect(seen.filter((p) => !gids.includes(p.gid)), "only targets are visible").toEqual([]);
  const target = seen[0];
  await expect.poll(async () => (await hues(page, [target]))[0]).toBe("indigo");
  expect(await page.evaluate(async () => (await window.__bim1.engine!.captureView()).hidden.length)).toBeGreaterThan(0);

  // Selection wins over the AI highlight, and the AI highlight comes back after it.
  await page.evaluate((g) => window.__bim1.selectElement(g), target.gid);
  await expect.poll(async () => (await hues(page, [target]))[0]).toBe("cyan");
  await expect(panel(page).getByTestId("ai-context")).not.toContainText("nothing selected");
  await page.evaluate(() => window.__bim1.selectElement(null));
  await expect.poll(async () => (await hues(page, [target]))[0]).toBe("indigo");

  // Restore: the view from before the first AI action (camera and visibility), without the AI colour.
  await turn.locator('button[data-action="restore"]').click();
  await expect.poll(async () => (await ai(page)).layer).toEqual([]);
  await settled(page);
  await expect.poll(async () => near(await camera(page), cameraBefore)).toBeTruthy();
  expect(await page.evaluate(async () => (await window.__bim1.engine!.captureView()).hidden.length)).toBe(0);
  await expect(page.getByTestId("ai-legend")).toBeHidden();

  // Highlight in the unchanged view, then Clear: the windows' own colours (task colours) come back.
  const w = await ask(page, "Highlight the windows.");
  const windows = w.viewer_targets.targets.map((t) => t.global_id);
  expect(windows.length).toBeGreaterThan(0);
  const visible = await pointsOf(page, windows, 2);
  expect(visible.length, "a window is visible in the default view").toBeGreaterThan(0);
  const own = await hues(page, visible);
  expect(own).not.toContain("indigo");
  await lastTurn(page).locator('button[data-action="highlight"]').click();
  await expect.poll(() => hues(page, visible)).toEqual(visible.map(() => "indigo"));
  expect(near(await camera(page), cameraBefore), "Highlight leaves the camera alone").toBeTruthy();
  await page.getByTestId("ai-legend").getByRole("button", { name: "Clear highlight" }).click();
  await expect.poll(() => hues(page, visible)).toEqual(own);
  await expect.poll(async () => (await ai(page)).layer).toEqual([]);

  // Explain the selected element: the suggestion asks about the selection; the card comes from the database.
  await page.evaluate((g) => window.__bim1.selectElement(g), target.gid);
  const explain = panel(page).getByRole("button", { name: "Explain the selected element" });
  await expect(explain).toBeVisible();
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/"));
  await explain.click();
  const explained = (await (await response).json()) as AskBody;
  expect(Object.values(explained.references).some((c) => c.kind === "element")).toBeTruthy();
  await expect(lastTurn(page).locator(".ref-card.element")).toContainText(target.gid);

  // Restricted commercial data: a manager's deliveries question is refused by role, and no supplier reaches the page.
  const d = await ask(page, "Which deliveries are expected this week?");
  expect(d.status).toBe("not_permitted");
  await expect(lastTurn(page)).toContainText("Your role does not include this information.");
  await expect(panel(page)).not.toContainText("Demo Supplier");

  // Clear conversation.
  await panel(page).getByTestId("ai-clear").click();
  await expect(panel(page).getByTestId("ai-turn")).toHaveCount(0);
  await m.context.close();
});

test("logistics sees deliveries; a worker's answer is limited to their own tasks", async ({ browser }) => {
  test.setTimeout(120_000);
  const l = await signIn(browser, "demo.logistics", demo["demo.logistics"]);
  const projects = await call<{ id: string; name: string }[]>(l.page, "GET", "/api/projects/");
  const projectId = projects.find((p) => p.name === PROJECT)!.id;
  await l.page.goto(`/#/projects/${projectId}/logistics`);
  await openPanel(l.page);
  await expect(panel(l.page).getByTestId("ai-context")).toContainText("no model open");
  const d = await ask(l.page, "Which deliveries are still open?");
  expect(d.status).toBe("answered");
  const lines = Object.values(d.references).filter((c) => c.kind === "delivery_line");
  expect(lines.length).toBeGreaterThan(0);
  await expect(lastTurn(l.page).locator(".ref-card.delivery_line").first()).toContainText("Supplier");
  const s = await ask(l.page, "Which materials are short?");
  expect(s.status).toMatch(/answered|no_data/);
  await l.context.close();

  const w = await signIn(browser, "demo.installer", demo["demo.installer"]);
  await w.page.goto(`/#/projects/${projectId}/tasks`);
  await openPanel(w.page);
  const mine = await ask(w.page, "Which of my tasks are overdue?");
  const tasks = Object.values(mine.references).filter((c) => c.kind === "task");
  for (const c of tasks) expect(c.assignee).toBe("demo.installer");
  // Highlight from a page without the 3D view: the click opens the current model, then draws the layer.
  if (mine.viewer_targets.targets.length) {
    await lastTurn(w.page).locator('button[data-action="highlight"]').click();
    await w.page.waitForFunction((id) => window.__bim1.workspace().projectId === id && window.__bim1.source().kind === "saved", projectId, { timeout: 45_000 });
    await expect.poll(async () => (await ai(w.page)).layer.length, { timeout: 45_000 }).toBeGreaterThan(0);
  }
  await w.context.close();
});

test("Finnish interface: panel, suggestions, navigation and a Finnish answer; IFC names unchanged", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  const projects = await call<{ id: string; name: string }[]>(page, "GET", "/api/projects/");
  const projectId = projects.find((p) => p.name === PROJECT)!.id;
  await page.goto(`/#/projects/${projectId}/tasks`);
  await page.getByTestId("lang-switch").selectOption("fi");
  await expect(page.locator("#btn-assistant")).toHaveText("Avustaja");
  await expect(page.locator("nav.workspace-tabs a[data-tab=\"tasks\"]").first()).toHaveText("Tehtävät");
  await openPanel(page);
  await expect(panel(page).locator("h2")).toHaveText("Projektiavustaja");
  await expect(panel(page).getByTestId("ai-provider")).toHaveText("Skriptattu testipalvelu · ei tekoälyä");
  await panel(page).getByRole("button", { name: "Mitkä ovien asennukset ovat myöhässä?" }).click();
  await expect(lastTurn(page).getByTestId("ai-answer")).toContainText("Testivastaus (ei tekoälyä)");
  await expect(lastTurn(page).locator(".ref-card.task").first()).toContainText("Määräaika");
  await expect(lastTurn(page).locator(".ref-card.task", { hasText: "Hang door G-01" })).toBeVisible(); // task titles stay
  // The choice is remembered, and English comes back with the switcher.
  await page.reload();
  await expect(page.locator("#btn-assistant")).toHaveText("Avustaja");
  await page.getByTestId("lang-switch").selectOption("en");
  await expect(page.locator("#btn-assistant")).toHaveText("Assistant");
  await m.context.close();
});

test("off, offline, errors, cancel, and answers that arrive after the context changed", async ({ browser }) => {
  test.setTimeout(180_000);
  // A project with the assistant off (the default): the panel says so, and nothing can be asked.
  const owner = await person(browser, "owner");
  const { projectId, modelId, versionId: v1 } = await project(owner, "No assistant");
  const o = owner.page;
  await o.goto(`/#/projects/${projectId}/tasks`);
  await openPanel(o);
  await expect(panel(o).getByTestId("ai-off")).toHaveText("The assistant is not enabled for this project.");
  await expect(panel(o).getByTestId("ai-input")).toBeDisabled();

  // The server without the assistant: no button at all, and the page works as before.
  await o.route("**/api/projects/*/assistant/", (r) => r.fulfill({ json: { server: false, enabled: false, code: "ai_disabled", tools: [], provider: null, available: false } }));
  await o.reload();
  await o.waitForFunction(() => window.__bim1?.ready);
  await expect(o.getByTestId("task-table")).toBeVisible();
  await expect(o.locator("#btn-assistant")).toBeHidden();
  await o.unroute("**/api/projects/*/assistant/");

  // Synthetic fixture data, so the operator approves local processing for this test project.
  manage("ai_policy", "--project", projectId, "--mode", "local", "--approve-private-local");
  // Version 2: the same elements, another file (identical bytes would be the same version).
  const v2 = await uploadVersion(o, modelId, Buffer.from(DEMO.toString("utf8").replace("'2026-12-03T00:00:00'", "'2026-12-04T00:00:00'")), "house-v2.ifc");
  expect(v2).not.toBe(v1);
  await o.reload();
  await o.waitForFunction(() => window.__bim1?.ready);

  // Model server offline (status says unavailable): controlled message, input disabled.
  await o.route("**/api/projects/*/assistant/", (r) =>
    r.fulfill({ json: { server: true, enabled: true, code: null, tools: [], provider: { name: "local", model: "qwen3.5-9b", label: "Qwen3.5-9B", is_ai: true }, available: false } }),
  );
  await openPanel(o);
  await expect(panel(o).getByTestId("ai-provider")).toHaveText("Model server offline");
  await expect(panel(o).getByTestId("ai-off")).toContainText("The model server is not running");
  await o.unroute("**/api/projects/*/assistant/");
  await o.reload();
  await o.waitForFunction(() => window.__bim1?.ready);
  await openPanel(o);
  await expect(panel(o).getByTestId("ai-provider")).toHaveText("Scripted test provider · not AI");

  // An error from the server is shown as a controlled message.
  await o.route("**/assistant/ask/", (r) => r.fulfill({ status: 503, json: { code: "ai_unavailable", detail: "x" } }));
  await panel(o).getByTestId("ai-input").fill("How many doors are in the model?");
  await panel(o).getByTestId("ai-send").click();
  await expect(lastTurn(o).getByTestId("ai-error")).toHaveText("The model server is not available right now. Try again later.");
  await o.unroute("**/assistant/ask/");

  // Cancel while waiting.
  let release!: () => void;
  const held = new Promise<void>((r) => (release = r));
  await o.route("**/assistant/ask/", async (r) => {
    await held;
    await r.continue().catch(() => undefined);
  });
  await panel(o).getByTestId("ai-input").fill("How many doors are in the model?");
  await panel(o).getByTestId("ai-send").click();
  await expect(panel(o).getByTestId("ai-cancel")).toBeVisible();
  await panel(o).getByTestId("ai-cancel").click();
  await expect(lastTurn(o).getByTestId("ai-error")).toHaveText("Cancelled.");
  release();
  await o.unroute("**/assistant/ask/");

  // A project change while a question is pending: the late answer is never shown.
  let release2!: () => void;
  const held2 = new Promise<void>((r) => (release2 = r));
  await o.route("**/assistant/ask/", async (r) => {
    await held2;
    await r.continue().catch(() => undefined);
  });
  await panel(o).getByTestId("ai-input").fill("How many doors are in the model?");
  await panel(o).getByTestId("ai-send").click();
  const other = await call<{ id: string }>(o, "POST", "/api/projects/", { name: "Another project" });
  await o.goto(`/#/projects/${other.id}/tasks`);
  await expect.poll(() => o.evaluate(() => window.__bim1.workspace().projectId)).toBe(other.id);
  release2();
  await o.waitForTimeout(1500);
  await o.unroute("**/assistant/ask/");
  await o.goto(`/#/projects/${projectId}/tasks`);
  await openPanel(o);
  await expect(panel(o).getByTestId("ai-turn")).toHaveCount(0);

  // A historical version open in 3D: the click opens the current version, where the targets are, and draws there.
  await o.goto(`/#/versions/${v1}`);
  await o.waitForFunction((v) => window.__bim1.source().versionId === v && window.__bim1.workspace().projectId, v1);
  await openPanel(o);
  await expect(panel(o).getByTestId("ai-context")).toContainText("historical version");
  const walls = await ask(o, "Show the walls in the model.");
  expect(walls.viewer_targets.targets.length).toBeGreaterThan(0);
  expect(walls.viewer_targets.targets.every((t) => t.version === v2)).toBeTruthy();
  expect(await ai(o)).toEqual({ highlighted: [], canRestore: false, layer: [] });
  await lastTurn(o).locator('button[data-action="highlight"]').click();
  await o.waitForFunction((v) => window.__bim1.source().versionId === v, v2, { timeout: 45_000 });
  await expect.poll(async () => (await ai(o)).layer.length).toBe(walls.viewer_targets.targets.length);
  await o.getByTestId("ai-legend").getByRole("button", { name: "Clear highlight" }).click();

  // A role change after the answer: the click is refused by the server and nothing is drawn.
  const mia = await person(browser, "mia");
  await addMember(owner, projectId, mia, "manager");
  await open3D(mia.page, projectId);
  await openPanel(mia.page);
  const answer = await ask(mia.page, "Show the walls in the model.");
  expect(answer.viewer_targets.targets.length).toBeGreaterThan(0);
  await call(o, "PATCH", `/api/projects/${projectId}/members/${mia.id}/`, { role: "viewer" });
  const refused = mia.page.waitForResponse((r) => r.url().includes("/assistant/targets/"));
  await lastTurn(mia.page).locator('button[data-action="highlight"]').click();
  expect((await refused).status()).toBe(409);
  await expect.poll(() => mia.page.evaluate(() => window.__bim1.workspace().role)).toBe("viewer");
  await expect(panel(mia.page).getByTestId("ai-turn")).toHaveCount(0); // the conversation was reset
  expect((await ai(mia.page)).layer).toEqual([]);
  await mia.context.close();
  await owner.context.close();
});
