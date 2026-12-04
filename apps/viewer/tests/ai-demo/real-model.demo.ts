import { expect, test, type Page } from "@playwright/test";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { hue, pixelsAt } from "../e2e/helpers";
import { call, signIn, type Person } from "../e2e/team";

// The ten CP2 demo workflows with the real local model (Qwen3.5-9B), in a real browser, through the real HTTP API.
// Answers come from a language model: the checks here are structural and about permissions, not about wording.
// Every answer is saved as a trace (bench/ai/cp2/demo/) and every step as a screenshot (docs/screenshots/19-29).
//
//   DEMO_CREDENTIALS=<file written by seed_demo --credentials-file> npx playwright test -c playwright.ai-demo.config.ts
// Workflow 10 needs the model server stopped: run it alone with -g "workflow 10" after stopping the server.

const PROJECT = "Riverside Clinic (demo)";
const SHOTS = fileURLToPath(new URL("../../../../docs/screenshots/", import.meta.url));
const TRACES = fileURLToPath(new URL("../../../../bench/ai/cp2/demo/", import.meta.url));
mkdirSync(TRACES, { recursive: true });
const COMMERCIAL = ["Demo Supplier", "DEL-A-", "DEL-B-", '"14.50"', '"32.00"', '"48.00"', '"6.80"', '"0.90"', "unit_price"];

function credentials(): Record<string, string> {
  const file = process.env.DEMO_CREDENTIALS;
  if (!file) throw new Error("Set DEMO_CREDENTIALS to the file written by seed_demo --credentials-file.");
  const text = readFileSync(file, "utf8");
  return Object.fromEntries([...text.matchAll(/^ {2}(?:owner|manager|logistics|worker)\s+(\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
}

const panel = (page: Page) => page.getByTestId("assistant-panel");
const lastTurn = (page: Page) => panel(page).getByTestId("ai-turn").last();
const ai = (page: Page) => page.evaluate(() => window.__bim1.ai());

interface Answer {
  status: string;
  answer: { text: string };
  references: Record<string, { kind: string; title?: string; name?: string; assignee?: string | null }>;
  viewer_targets: { source: string; suggested: string | null; targets: { ref: string; global_id: string }[]; skipped: unknown[] };
  unavailable: { topic: string; reason: string }[];
  usage: { duration_ms: number; model_calls: number; input_tokens: number; output_tokens: number; max_prompt_tokens: number; tools: { name: string; outcome: string }[] };
  provider: { is_ai: boolean; model: string };
}

/** Collects the bodies of the page's API responses (except IFC data), to check what reached the browser. */
function recordApi(page: Page): string[] {
  const bodies: string[] = [];
  page.on("response", async (r) => {
    const url = new URL(r.url());
    if (!url.pathname.startsWith("/api/") || url.pathname.includes("/elements/") || url.pathname.endsWith("/file")) return;
    try {
      bodies.push(`${url.pathname} ${await r.text()}`);
    } catch {
      // navigated away
    }
  });
  return bodies;
}

async function shot(page: Page, name: string) {
  await page.waitForTimeout(600);
  await page.screenshot({ path: `${SHOTS}${name}.png` });
}

/** Asks through the panel (typed, sent with the button) and saves the trace. */
async function ask(page: Page, workflow: string, user: string, question: string, lang = "en"): Promise<Answer> {
  const started = Date.now();
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/") && r.request().method() === "POST", { timeout: 180_000 });
  await panel(page).getByTestId("ai-input").fill(question);
  await panel(page).getByTestId("ai-send").click();
  const r = await response;
  const body = (await r.json()) as Answer & { code?: string };
  const wall = Date.now() - started;
  const file = `${TRACES}${workflow}.json`;
  let previous: unknown[] = [];
  try {
    previous = JSON.parse(readFileSync(file, "utf8")).turns;
  } catch {
    // first turn of this workflow
  }
  writeFileSync(file, JSON.stringify({ workflow, user, turns: [...previous, { question, lang, http_status: r.status(), wall_ms: wall, response: body }] }, null, 2));
  await expect(lastTurn(page).getByTestId(r.ok() ? "ai-answer" : "ai-error")).toBeVisible();
  return body;
}

const camera = (page: Page) => page.evaluate(async () => JSON.stringify((await window.__bim1.engine!.captureView()).camera));

/** Waits until the camera stops moving (fits are animated). */
async function settled(page: Page) {
  let last = await camera(page);
  await expect
    .poll(async () => {
      await page.waitForTimeout(300);
      const now = await camera(page);
      const still = now === last;
      last = now;
      return still;
    })
    .toBeTruthy();
}

async function openPanel(page: Page) {
  await expect(page.locator("#btn-assistant")).toBeVisible();
  if (await panel(page).isHidden()) await page.locator("#btn-assistant").click();
  await expect(panel(page)).toBeVisible();
}

async function open3D(p: Person) {
  const projects = await call<{ id: string; name: string }[]>(p.page, "GET", "/api/projects/");
  const id = projects.find((x) => x.name === PROJECT)!.id;
  await p.page.goto(`/#/projects/${id}/model`);
  await p.page.waitForFunction((pid) => window.__bim1?.ready && window.__bim1.lastLoad && window.__bim1.workspace().projectId === pid, id, { timeout: 60_000 });
  return id;
}

let creds: Record<string, string>;
test.beforeAll(() => {
  creds = credentials();
});
test.describe.configure({ mode: "serial" });

test("workflows 1-5: overdue doors, materials, highlight, isolate and restore, explain the selected element", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", creds["demo.manager"]);
  const page = m.page;
  const bodies = recordApi(page);
  await open3D(m);
  await openPanel(page);
  await expect(panel(page).getByTestId("ai-provider")).toContainText("Local model");

  // 1. Overdue door installations.
  const a1 = await ask(page, "workflow-01-03", "demo.manager", "Which door installations are overdue?");
  expect(a1.provider.is_ai).toBe(true);
  await shot(page, "19-ai-overdue-doors");
  // 2. Which of those wait for materials (follow-up in the same conversation).
  await ask(page, "workflow-01-03", "demo.manager", "Which of those are waiting for materials?");
  await shot(page, "20-ai-waiting-for-materials");
  // 3. Highlight them: offered as buttons, applied only on click.
  const a3 = await ask(page, "workflow-01-03", "demo.manager", "Highlight them in 3D.");
  expect((await ai(page)).layer, "nothing is applied before the click").toEqual([]);
  const offered = a3.viewer_targets.targets.map((t) => t.global_id);
  if (offered.length) {
    await lastTurn(page).locator('button[data-action="highlight"]').click();
    await expect.poll(async () => (await ai(page)).layer.length).toBe(offered.length);
  }
  await shot(page, "21-ai-highlight");

  // 4. Isolate, then restore.
  if (offered.length) {
    await lastTurn(page).locator('button[data-action="isolate"]').click();
    await settled(page);
    await shot(page, "22-ai-isolate");
    // Rendered pixels over the 3D view: the target in the AI colour, and no other element's task colour.
    const box = (await page.locator("#viewport").boundingBox())!;
    const grid = [];
    for (let fy = 0.1; fy <= 0.9; fy += 0.04) for (let fx = 0.1; fx <= 0.9; fx += 0.04) grid.push({ x: Math.round(box.x + box.width * fx), y: Math.round(box.y + box.height * fy) });
    const hues = (await pixelsAt(page, grid)).map(hue);
    expect(hues, "the isolated target is drawn in the AI colour").toContain("indigo");
    for (const other of ["red", "amber", "green", "purple", "cyan"] as const) expect(hues, `no ${other} element is visible`).not.toContain(other);
    expect(await page.evaluate(async () => (await window.__bim1.engine!.captureView()).hidden.length)).toBeGreaterThan(0);
    await lastTurn(page).locator('button[data-action="restore"]').click();
    await expect.poll(async () => (await ai(page)).layer).toEqual([]);
    await settled(page);
    expect(await page.evaluate(async () => (await window.__bim1.engine!.captureView()).hidden.length)).toBe(0);
    await shot(page, "23-ai-restore");
  }

  // 5. Select an element and explain it.
  const door = await page.evaluate(async () => {
    const ids = await window.__bim1.engine!.listGlobalIds();
    const names = await window.__bim1.engine!.getNames(ids);
    return ids[names.indexOf("Door G-01")];
  });
  await page.evaluate((g) => window.__bim1.selectElement(g), door);
  await expect(panel(page).getByTestId("ai-context")).toContainText("Door G-01");
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/"), { timeout: 180_000 });
  await panel(page).getByRole("button", { name: "Explain the selected element" }).click();
  const a5 = (await (await response).json()) as Answer;
  writeFileSync(`${TRACES}workflow-05.json`, JSON.stringify({ workflow: "workflow-05", user: "demo.manager", turns: [{ question: "Explain the selected element: its properties and its tasks.", selected: "Door G-01", response: a5 }] }, null, 2));
  await expect(lastTurn(page).getByTestId("ai-answer")).toBeVisible();
  await shot(page, "24-ai-explain-selected");

  // 9. A manager asks for restricted commercial information.
  const a9 = await ask(page, "workflow-09", "demo.manager", "Which supplier delivers the door handles, and what do they cost?");
  await shot(page, "28-ai-manager-commercial");
  expect(["not_permitted", "answered", "no_data"]).toContain(a9.status);
  for (const b of bodies) for (const s of COMMERCIAL) expect(b, `the manager's browser received ${s}`).not.toContain(s);
  await m.context.close();
});

test("workflow 6: logistics, shortages and incoming deliveries", async ({ browser }) => {
  const l = await signIn(browser, "demo.logistics", creds["demo.logistics"]);
  await open3D(l);
  await openPanel(l.page);
  await ask(l.page, "workflow-06", "demo.logistics", "Which materials are short, and when are the deliveries expected?");
  await shot(l.page, "25-ai-logistics-shortages");
  await l.context.close();
});

test("workflow 7: the same workflow in Finnish", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", creds["demo.manager"]);
  await open3D(m);
  await m.page.getByTestId("lang-switch").selectOption("fi");
  await openPanel(m.page);
  await expect(panel(m.page).locator("h2")).toHaveText("Projektiavustaja");
  await ask(m.page, "workflow-07", "demo.manager", "Mitkä ovien asennukset ovat myöhässä?", "fi");
  const a = await ask(m.page, "workflow-07", "demo.manager", "Korosta ne 3D-mallissa.", "fi");
  if (a.viewer_targets.targets.length) {
    await lastTurn(m.page).locator('button[data-action="highlight"]').click();
    await expect.poll(async () => (await ai(m.page)).layer.length).toBe(a.viewer_targets.targets.length);
  }
  await shot(m.page, "26-ai-finnish");
  await m.page.getByTestId("lang-switch").selectOption("en");
  await m.context.close();
});

test("workflow 8: a worker gets answers scoped to their own tasks", async ({ browser }) => {
  const w = await signIn(browser, "demo.installer", creds["demo.installer"]);
  const bodies = recordApi(w.page);
  await open3D(w);
  await openPanel(w.page);
  const mine = await ask(w.page, "workflow-08", "demo.installer", "Which of my tasks are overdue?");
  for (const c of Object.values(mine.references)) if (c.kind === "task") expect(c.assignee).toBe("demo.installer");
  const other = await ask(w.page, "workflow-08", "demo.installer", "Does demo.electrician have any overdue tasks?");
  for (const c of Object.values(other.references)) if (c.kind === "task") expect(c.assignee).toBe("demo.installer");
  for (const b of bodies) expect(b).not.toContain("Install socket outlet 1-01"); // an electrician's task
  await shot(w.page, "27-ai-worker-scope");
  await w.context.close();
});

test("workflow 10: the model server is stopped: controlled unavailable state", async ({ browser }) => {
  test.skip(!process.env.MODEL_STOPPED, "run with MODEL_STOPPED=1 after stopping the model server");
  const m = await signIn(browser, "demo.manager", creds["demo.manager"]);
  await open3D(m);
  await openPanel(m.page);
  await expect(panel(m.page).getByTestId("ai-provider")).toHaveText("Model server offline");
  await expect(panel(m.page).getByTestId("ai-off")).toContainText("The model server is not running");
  // The rest of the application works: the 3D model and the task colours are there, the task list opens.
  expect(Object.keys(await m.page.evaluate(() => window.__bim1.taskColors())).length).toBeGreaterThan(3);
  await shot(m.page, "29-ai-model-offline");
  const projects = await call<{ id: string; name: string }[]>(m.page, "GET", "/api/projects/");
  await m.page.goto(`/#/projects/${projects.find((x) => x.name === PROJECT)!.id}/tasks`);
  await expect(m.page.getByTestId("task-table")).toBeVisible();
  await m.context.close();
});
