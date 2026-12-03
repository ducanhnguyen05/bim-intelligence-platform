import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { call, open3D, signIn, taskColors } from "./team";

// Documentation screenshots (docs/screenshots), all from the synthetic demo data (`manage.py seed_demo`):
// the Riverside Clinic project, the demo.* accounts and the seeded tasks, whose deadlines are relative to the day
// of seeding. Run on demand: SCREENSHOTS=1 npx playwright test screenshots
test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1 to refresh the documentation screenshots");

const OUT = fileURLToPath(new URL("../../../../docs/screenshots/", import.meta.url));
const DESKTOP = { width: 1440, height: 900 };

/** Runs `manage.py seed_demo` against the e2e backend's database and returns username → password. */
function seedDemo(): Record<string, string> {
  const backend = fileURLToPath(new URL("../../../../backend/", import.meta.url));
  const env = {
    ...process.env,
    BIM_ENV: "test",
    ALLOW_DEMO_DATA: "true",
    POSTGRES_DB: process.env.E2E_POSTGRES_DB ?? "bim_platform_e2e",
    STORAGE_ROOT: process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`,
  };
  const python = process.env.PYTHON ?? `${backend}.venv/bin/python`;
  const run = (...args: string[]) => execFileSync(python, ["manage.py", "seed_demo", ...args], { cwd: backend, env, encoding: "utf8" });
  let out = run();
  if (!out.includes("  ROLE")) out = run("--reset-passwords"); // already seeded by an earlier run
  return Object.fromEntries([...out.matchAll(/^ {2}(?:owner|manager|worker)\s+(\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
}

/** GlobalIds of the open model's elements by name. */
async function elementIds(page: Page): Promise<(name: string) => string> {
  const versionId = (await page.evaluate(() => window.__bim1.source().versionId))!;
  const { results } = await call<{ results: { global_id: string; name: string }[] }>(page, "GET", `/api/versions/${versionId}/elements/?page_size=1000`);
  return (name) => results.find((e) => e.name === name)!.global_id;
}

/** The roof hidden with the viewer's Hide tool, as a user would do to look inside. */
async function hideRoof(page: Page, gid: (name: string) => string) {
  await page.evaluate((g) => window.__bim1.engine!.hide([g]), gid("Roof slab"));
}

const settle = (page: Page) => page.waitForTimeout(600);

test("portfolio screenshots from the demo data", async ({ browser }) => {
  test.setTimeout(300_000);
  const pw = seedDemo();

  // --- Manager ---------------------------------------------------------------------------------------------
  const manager = await signIn(browser, "demo.manager", pw["demo.manager"]);
  const m = manager.page;
  await m.setViewportSize(DESKTOP);
  const projects = await call<{ id: string; name: string }[]>(m, "GET", "/api/projects/");
  const projectId = projects.find((p) => p.name === "Riverside Clinic (demo)")!.id;

  // The model is opened first, so the top bar shows the saved model (not the guest "processed locally" badge).
  await open3D(m, projectId);
  await expect.poll(async () => Object.keys(await taskColors(m)).length).toBe(14);
  const gid = await elementIds(m);
  await m.goto(`/#/projects/${projectId}/overview`);
  await expect(m.getByTestId("summary-total")).toContainText("15");
  await settle(m);
  await m.screenshot({ path: `${OUT}01-manager-overview.png` });

  await m.getByRole("link", { name: "3D model" }).first().click();
  await expect.poll(async () => Object.keys(await taskColors(m)).length).toBe(14);
  await hideRoof(m, gid);
  // The distribution board has two tasks (one completed, one in progress): the panel lists both.
  await m.evaluate((g) => window.__bim1.selectElement(g), gid("Main distribution board"));
  await expect(m.getByTestId("element-tasks").locator(".task-item")).toHaveCount(2);
  await settle(m);
  await m.screenshot({ path: `${OUT}02-manager-3d-progress.png` });

  await m.goto(`/#/projects/${projectId}/tasks`);
  await m.locator("tr[data-task-id]", { hasText: "socket outlet 1-01" }).getByRole("button").first().click();
  await expect(m.getByTestId("task-history")).toContainText("drywall");
  await settle(m);
  await m.screenshot({ path: `${OUT}03-manager-tasks.png` });

  // A new task on an element selected in 3D (filled in, not submitted, so the other screenshots stay as seeded).
  await m.getByRole("link", { name: "3D model" }).first().click();
  await expect.poll(async () => Object.keys(await taskColors(m)).length).toBe(14);
  await m.evaluate((g) => window.__bim1.selectElement(g), gid("Ceiling light 1-01"));
  const section = m.getByTestId("element-tasks");
  await expect(section).toContainText("No tasks on this element.");
  await section.getByText("New task on this element").click();
  const form = m.getByTestId("new-task-form");
  const deadline = new Date(Date.now() + 10 * 86_400_000).toISOString().slice(0, 10);
  await form.getByLabel("Title").fill("Mount ceiling light 1-01");
  await form.getByLabel("Instructions").fill("Same fixture as on the ground floor. Check the ceiling grid before drilling.");
  await form.getByLabel("Assign to worker").selectOption({ label: "demo.electrician" });
  await form.getByLabel("Deadline").fill(deadline);
  await form.getByLabel("Priority").selectOption("normal");
  await form.getByLabel("Deadline").blur();
  // The side panel scrolled to the selected element's heading, with the form below it.
  await m.evaluate(() => {
    document.querySelector('section[aria-labelledby="props-title"]')!.scrollIntoView({ block: "start" });
    window.scrollTo(0, 0);
  });
  await expect(form.getByRole("button", { name: "Create task" })).toBeInViewport();
  await settle(m);
  await m.screenshot({ path: `${OUT}04-manager-new-task.png` });

  // --- Worker ----------------------------------------------------------------------------------------------
  // demo.installer: the default view of the whole building (nothing hidden); the facade windows carry tasks.
  const worker = await signIn(browser, "demo.installer", pw["demo.installer"]);
  const w = worker.page;
  await w.setViewportSize(DESKTOP);
  await open3D(w, projectId);
  await expect.poll(async () => Object.keys(await taskColors(w)).length).toBe(6);
  await settle(w);
  await w.screenshot({ path: `${OUT}05-worker-3d-highlighted.png` });

  await w.getByRole("button", { name: "Isolate my tasks" }).click();
  await w.evaluate(() => window.__bim1.engine!.fit(Object.keys(window.__bim1.taskColors())));
  await settle(w);
  await w.screenshot({ path: `${OUT}06-worker-3d-isolated.png` });

  await w.getByRole("button", { name: "Show whole building" }).click();
  await w.setViewportSize({ width: 390, height: 844 });
  await w.goto(`/#/projects/${projectId}/tasks`);
  await expect(w.getByTestId("my-tasks").locator(".task-card").first()).toBeVisible();
  await settle(w);
  await w.screenshot({ path: `${OUT}07-worker-mobile-tasks.png` });

  // --- Owner -----------------------------------------------------------------------------------------------
  const owner = await signIn(browser, "demo.owner", pw["demo.owner"]);
  const o = owner.page;
  await o.setViewportSize(DESKTOP);
  await open3D(o, projectId);
  await o.goto(`/#/projects/${projectId}/members`);
  await expect(o.getByTestId("member-table").locator("tbody tr")).toHaveCount(4);
  await settle(o);
  await o.screenshot({ path: `${OUT}08-owner-members.png` });

  for (const p of [manager, worker, owner]) await p.context.close();
});
