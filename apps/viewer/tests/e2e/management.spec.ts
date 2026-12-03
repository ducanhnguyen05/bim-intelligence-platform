import { expect, test, type Page } from "@playwright/test";
import { ALL_IDS, hue, pixelAt, visibility } from "./helpers";
import { call, open3D, person, project, taskColors, viewCentre, type Person } from "./team";

// Construction management, full stack: owner → manager creates a task on a 3D element → worker sees it in the
// building and updates it → manager sees the progress. Colours are checked on rendered pixels.

const RED = "#d32f2f", AMBER = "#f59e0b", GREEN = "#2e7d32", PURPLE = "#7b1fa2";

async function centreHue(page: Page) {
  const { x, y } = await viewCentre(page);
  return hue(await pixelAt(page, x, y));
}

async function closeAll(...people: Person[]) {
  for (const p of people) await p.context.close();
}

test("manager → worker → manager: a task created on a 3D element is updated by the worker and the progress shows", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "owner");
  const maria = await person(browser, "maria");
  const wendy = await person(browser, "wendy");
  const walt = await person(browser, "walt");
  const { projectId } = await project(owner, "Riverside block A");

  // The owner adds the team on the Members page.
  await owner.page.goto(`/#/projects/${projectId}/members`);
  for (const [who, role] of [[maria, "manager"], [wendy, "worker"], [walt, "worker"]] as const) {
    await owner.page.getByLabel("Username to add").fill(who.username);
    await owner.page.getByLabel("Role of the new member").selectOption(role);
    await owner.page.getByRole("button", { name: "Add member" }).click();
    await expect(owner.page.locator(`tr[data-username="${who.username}"]`)).toBeVisible();
  }

  // Manager: opens the model, clicks an element in the 3D view and creates a task for Wendy.
  const m = maria.page;
  await open3D(m, projectId);
  await expect(m.getByTestId("tasks-panel")).toContainText("Task progress in this model");
  await expect(m.getByTestId("tasks-panel")).toContainText("No tasks in this model yet");
  const { x, y } = await viewCentre(m);
  await m.mouse.click(x, y);
  await expect.poll(() => m.evaluate(() => window.__bim1.selected())).not.toBeNull();
  const gid = (await m.evaluate(() => window.__bim1.selected()))!;
  const section = m.getByTestId("element-tasks");
  await expect(section).toContainText("No tasks on this element.");
  await section.getByText("New task on this element").click();
  const form = m.getByTestId("new-task-form");
  await form.getByLabel("Title").fill("Plaster and paint");
  await form.getByLabel("Instructions").fill("Two coats, white.");
  await form.getByLabel("Assign to worker").selectOption({ label: wendy.username });
  await form.getByLabel("Deadline").fill("2030-06-30");
  await form.getByLabel("Priority").selectOption("high");
  await form.getByRole("button", { name: "Create task" }).click();
  await expect(section.locator(".task-item")).toContainText("Plaster and paint");
  await expect(section.locator(".task-item")).toContainText("Not started");
  await expect.poll(() => taskColors(m)).toEqual({ [gid]: RED });
  // A second task elsewhere, for Walt (Wendy must never see it).
  const other = ALL_IDS.find((g) => g !== gid)!;
  const versionId = (await m.evaluate(() => window.__bim1.source().versionId))!;
  const waltTask = await call<{ id: string }>(m, "POST", `/api/projects/${projectId}/tasks/`, {
    version_id: versionId, global_id: other, title: "Fix the column base", assignee_id: walt.id,
  });

  // Worker: the whole building, with only her element coloured.
  const w = wendy.page;
  const listResponses: unknown[] = [];
  w.on("response", async (r) => {
    if (/\/api\/projects\/[^/]+\/tasks\/(\?.*)?$/.test(new URL(r.url()).pathname + new URL(r.url()).search) && r.request().method() === "GET") {
      listResponses.push(await r.json().catch(() => null));
    }
  });
  await open3D(w, projectId);
  await expect(w.getByTestId("tasks-panel")).toContainText("My tasks in this model");
  await expect.poll(() => taskColors(w)).toEqual({ [gid]: RED });
  expect(Object.values(await visibility(w)).every(Boolean), "the whole building is shown").toBe(true);
  await expect.poll(() => centreHue(w)).toBe("red");
  await expect(w.getByTestId("task-legend").locator('li[data-status="not_started"]')).toContainText("1");

  // Optional isolation of her elements, and back.
  await w.getByRole("button", { name: "Isolate my tasks" }).click();
  await expect.poll(() => visibility(w)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, id === gid])));
  await w.getByRole("button", { name: "Show whole building" }).click();
  await expect.poll(async () => Object.values(await visibility(w)).every(Boolean)).toBe(true);

  // She updates the status from the element panel in 3D.
  await w.mouse.click(x, y);
  const mine = w.getByTestId("element-tasks");
  await expect(mine.locator(".task-item")).toContainText("Plaster and paint");
  await mine.getByRole("button", { name: "Start work" }).click();
  await expect(mine.locator(".task-item")).toContainText("In progress");
  await expect.poll(() => taskColors(w)).toEqual({ [gid]: AMBER });
  await w.keyboard.press("Escape"); // deselect: the task colour shows again under the former selection
  await expect.poll(() => centreHue(w)).toBe("amber");

  // Her task list holds only her own task, and Walt's task does not exist for her.
  await w.goto(`/#/projects/${projectId}/tasks`);
  await expect(w.getByTestId("my-tasks").locator(".task-card")).toHaveCount(1);
  await expect(w.getByTestId("my-tasks")).toContainText("Plaster and paint");
  for (const body of listResponses) {
    for (const t of (body as { results?: { title: string }[] } | null)?.results ?? []) expect(t.title).not.toBe("Fix the column base");
  }
  expect((await w.request.get(`/api/tasks/${waltTask.id}/`)).status()).toBe(404);
  expect((await w.request.get(`/api/projects/${projectId}/tasks/summary/`)).status()).toBe(403);

  // Manager: after the refresh, the dashboard and the 3D view show the worker's update.
  await m.evaluate(() => window.__bim1.pollNow());
  await expect.poll(() => taskColors(m)).toEqual({ [gid]: AMBER, [other]: RED });
  await m.keyboard.press("Escape");
  await expect.poll(() => centreHue(m)).toBe("amber");
  await m.goto(`/#/projects/${projectId}/tasks`);
  await expect(m.getByTestId("summary-in_progress")).toContainText("1");
  await expect(m.getByTestId("summary-completion")).toContainText("0 %");
  const row = m.locator(`tr[data-task-id]`, { hasText: "Plaster and paint" });
  await expect(row).toContainText("In progress");
  await row.getByRole("button", { name: "Plaster and paint" }).click();
  await expect(m.getByTestId("task-history")).toContainText(`${wendy.username} changed the status: status: Not started → In progress`);

  // Several tasks on one element: the most urgent status colours it. Walt gets a second task on the same element
  // and reports it blocked; the manager sees purple, Wendy (her own tasks only) still sees amber.
  const second = await call<{ id: string }>(m, "POST", `/api/projects/${projectId}/tasks/`, {
    version_id: versionId, global_id: gid, title: "Seal the joints", assignee_id: walt.id,
  });
  await call(walt.page, "POST", `/api/tasks/${second.id}/status/`, { row_version: 1, status: "blocked", comment: "Sealant not delivered" });
  await m.evaluate(() => window.__bim1.pollNow());
  await m.getByRole("link", { name: "3D model" }).first().click();
  await expect.poll(() => taskColors(m)).toEqual({ [gid]: PURPLE, [other]: RED });
  await expect.poll(() => centreHue(m)).toBe("purple");
  await w.evaluate(() => window.__bim1.pollNow());
  await w.getByRole("link", { name: "3D model" }).first().click();
  await expect.poll(() => taskColors(w)).toEqual({ [gid]: AMBER });

  // Wendy completes hers; Walt's blocked task still keeps the element purple. When Walt completes his, it turns green.
  const hers = (await call<{ results: { id: string; row_version: number }[] }>(w, "GET", `/api/projects/${projectId}/tasks/`)).results[0];
  await call(w, "POST", `/api/tasks/${hers.id}/status/`, { row_version: hers.row_version, status: "completed" });
  await call(walt.page, "POST", `/api/tasks/${second.id}/status/`, { row_version: 2, status: "completed" });
  await m.evaluate(() => window.__bim1.pollNow());
  await expect.poll(() => taskColors(m)).toEqual({ [gid]: GREEN, [other]: RED });
  await expect.poll(() => centreHue(m)).toBe("green");
  await m.goto(`/#/projects/${projectId}/tasks`);
  await expect(m.getByTestId("summary-completed")).toContainText("2");
  await expect(m.getByTestId("summary-completion")).toContainText("66.7 %");

  await closeAll(owner, maria, wendy, walt);
});
