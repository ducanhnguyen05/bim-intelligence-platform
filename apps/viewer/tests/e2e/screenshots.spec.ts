import { expect, test } from "@playwright/test";
import { fileURLToPath } from "node:url";
import { byName } from "./helpers";
import { addMember, call, open3D, person, project, taskColors } from "./team";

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
