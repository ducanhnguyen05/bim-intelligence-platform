import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { byName } from "./helpers";
import { addMember, call, open3D, person, project, signIn, taskColors } from "./team";

// Documentation screenshots (docs/screenshots). Run on demand: SCREENSHOTS=1 npx playwright test screenshots
test.skip(!process.env.SCREENSHOTS, "set SCREENSHOTS=1 to refresh the documentation screenshots");

const OUT = fileURLToPath(new URL("../../../../docs/screenshots/", import.meta.url));

test("workspace screenshots", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "olivia");
  const maria = await person(browser, "maria");
  const wendy = await person(browser, "wendy");
  const walt = await person(browser, "walt");
  const { projectId, versionId } = await project(owner, "Riverside block A");
  await addMember(owner, projectId, maria, "manager");
  await addMember(owner, projectId, wendy, "worker");
  await addMember(owner, projectId, walt, "worker");
  const task = async (name: string, title: string, who: typeof wendy, extra: Record<string, unknown> = {}) =>
    call<{ id: string }>(maria.page, "POST", `/api/projects/${projectId}/tasks/`, {
      version_id: versionId, global_id: byName(name).globalId, title, assignee_id: who.id, ...extra,
    });
  const status = (who: typeof wendy, id: string, rv: number, s: string, comment = "") =>
    call(who.page, "POST", `/api/tasks/${id}/status/`, { row_version: rv, status: s, comment });
  const south = await task("Wall South", "Plaster and paint south wall", wendy, { deadline: "2030-06-30", priority: "high", instructions: "Two coats, white." });
  await status(wendy, south.id, 1, "in_progress");
  await task("Wall East", "Install window frames", wendy, { deadline: "2026-11-30" });
  const column = await task("Column C1", "Fire protection coating", walt);
  await status(walt, column.id, 1, "blocked", "Coating not delivered yet");
  const slab = await task("Ground Slab", "Pour screed", walt);
  await status(walt, slab.id, 1, "completed");

  const m = maria.page;
  await m.setViewportSize({ width: 1440, height: 900 });
  await open3D(m, projectId);
  await expect.poll(async () => Object.keys(await taskColors(m)).length).toBe(4);
  await m.evaluate((g) => window.__bim1.selectElement(g), byName("Wall South").globalId);
  await expect(m.getByTestId("element-tasks").locator(".task-item")).toHaveCount(1);
  await m.waitForTimeout(500);
  await m.screenshot({ path: `${OUT}manager-3d-progress.png` });

  await m.goto(`/#/projects/${projectId}/tasks`);
  await m.locator("tr[data-task-id]", { hasText: "Fire protection" }).getByRole("button", { name: "Fire protection coating" }).click();
  await expect(m.getByTestId("task-history")).toContainText("Coating not delivered");
  await m.screenshot({ path: `${OUT}manager-tasks.png` });

  const w = wendy.page;
  await w.setViewportSize({ width: 1440, height: 900 });
  await open3D(w, projectId);
  await expect.poll(async () => Object.keys(await taskColors(w)).length).toBe(2);
  await w.waitForTimeout(500);
  await w.screenshot({ path: `${OUT}worker-3d-my-tasks.png` });

  await w.setViewportSize({ width: 390, height: 844 });
  await w.goto(`/#/projects/${projectId}/tasks`);
  await expect(w.getByTestId("my-tasks").locator(".task-card")).toHaveCount(2);
  await w.screenshot({ path: `${OUT}worker-my-tasks-mobile.png` });

  const o = owner.page;
  await o.setViewportSize({ width: 1280, height: 800 });
  await o.goto(`/#/projects/${projectId}/members`);
  await expect(o.getByTestId("member-table").locator("tbody tr")).toHaveCount(4);
  await o.screenshot({ path: `${OUT}owner-members.png` });

  for (const p of [owner, maria, wendy, walt]) await p.context.close();
});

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

test("demo data screenshots", async ({ browser }) => {
  test.setTimeout(300_000);
  const pw = seedDemo();
  const manager = await signIn(browser, "demo.manager", pw["demo.manager"]);
  const m = manager.page;
  await m.setViewportSize({ width: 1440, height: 900 });
  await m.goto("/#/projects");
  await m.getByRole("link", { name: "Riverside Clinic (demo)" }).first().click();
  const projectId = m.url().match(/projects\/([0-9a-f-]+)/)![1];
  await open3D(m, projectId);
  await expect.poll(async () => Object.keys(await taskColors(m)).length).toBe(14);
  // The distribution board has two tasks (one completed, one in progress): the panel lists both.
  const versionId = (await m.evaluate(() => window.__bim1.source().versionId))!;
  const elements = await call<{ results: { global_id: string; name: string }[] }>(m, "GET", `/api/versions/${versionId}/elements/?page_size=1000`);
  const gidOf = (name: string) => elements.results.find((e) => e.name === name)!.global_id;
  // Roof off, as a manager would look inside: the first floor's installations show their task colours.
  await m.evaluate((g) => window.__bim1.engine!.hide([g]), gidOf("Roof slab"));
  await m.evaluate((g) => window.__bim1.selectElement(g), gidOf("Main distribution board"));
  await expect(m.getByTestId("element-tasks").locator(".task-item")).toHaveCount(2);
  await m.waitForTimeout(500);
  await m.screenshot({ path: `${OUT}demo-manager-3d.png` });

  await m.goto(`/#/projects/${projectId}/tasks`);
  await m.locator("tr[data-task-id]", { hasText: "socket outlet 1-01" }).getByRole("button").first().click();
  await expect(m.getByTestId("task-history")).toContainText("drywall");
  await m.screenshot({ path: `${OUT}demo-manager-tasks.png` });

  const worker = await signIn(browser, "demo.electrician", pw["demo.electrician"]);
  const w = worker.page;
  await w.setViewportSize({ width: 1440, height: 900 });
  await open3D(w, projectId);
  await expect.poll(async () => Object.keys(await taskColors(w)).length).toBeGreaterThan(3);
  await w.getByRole("button", { name: "Isolate my tasks" }).click();
  await w.evaluate(() => window.__bim1.engine!.fit(Object.keys(window.__bim1.taskColors())));
  await w.waitForTimeout(800);
  await w.screenshot({ path: `${OUT}demo-worker-3d-isolated.png` });

  for (const p of [manager, worker]) await p.context.close();
});
