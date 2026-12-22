import { expect, test } from "@playwright/test";
import { byName } from "./helpers";
import { addMember, call, DEMO, open3D, person, project, taskColors, uploadVersion } from "./team";

// Model revisions and access changes: nothing is coloured or offered that would mislead about where work is.

const RED = "#d32f2f";
const SOUTH = byName("Wall South").globalId;
const EAST = byName("Wall East").globalId;
const COLUMN = byName("Column C1").globalId;

/** The demo house where Wall East now carries Wall South's GlobalId: Wall South becomes ambiguous, Wall East disappears. */
const AMBIGUOUS = Buffer.from(DEMO.toString("latin1").replaceAll(`'${EAST}'`, `'${SOUTH}'`), "latin1");

test("revisions: historical versions, removed elements and ambiguous identities", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "owner");
  const wendy = await person(browser, "wendy");
  const { projectId, modelId, versionId: v1 } = await project(owner, "Revisions");
  await addMember(owner, projectId, wendy, "worker");
  for (const [gid, title] of [[SOUTH, "South wall"], [EAST, "East wall"], [COLUMN, "Column"]]) {
    await call(owner.page, "POST", `/api/projects/${projectId}/tasks/`, { version_id: v1, global_id: gid, title, assignee_id: wendy.id });
  }
  await uploadVersion(owner.page, modelId, AMBIGUOUS, "house-rev2.ifc");

  // Current version 2: only the column is coloured; the ambiguous and the removed element are listed, not drawn.
  const o = owner.page;
  await open3D(o, projectId);
  await expect.poll(() => taskColors(o)).toEqual({ [COLUMN]: RED });
  await expect(o.getByTestId("suppressed-notice")).toContainText("1 element(s)");
  await expect(o.getByTestId("removed-notice")).toContainText("1 task(s)");
  await o.evaluate((g) => window.__bim1.selectElement(g), SOUTH);
  const section = o.getByTestId("element-tasks");
  await expect(section.getByTestId("element-needs-review")).toBeVisible();
  await expect(section.getByTestId("new-task-form")).toHaveCount(0);
  await expect(section.locator(".task-item")).toContainText("South wall");
  await expect(section.getByTestId("task-element-warning")).toContainText("identity needs review");
  // Still duplicated in this version: confirming is refused with the reason.
  await section.getByText("Confirm identity…").click();
  await section.getByLabel("Review note").fill("Checked the drawings: this is the south wall.");
  await section.getByRole("button", { name: "Confirm it is the same element" }).click();
  await expect(section.getByTestId("confirm-identity")).toContainText("share this GlobalId");

  // The task list flags both, and the removed element cannot be shown in 3D.
  await o.goto(`/#/projects/${projectId}/tasks`);
  await expect(o.getByTestId("needs-attention")).toBeVisible();
  await expect(o.getByTestId("summary-verified")).toContainText("0 %"); // only the column task is verifiable; it is open
  const east = o.locator("tr[data-task-id]", { hasText: "East wall" });
  await expect(east).toContainText("⚠ removed");
  await expect(east.getByRole("button", { name: "Show in 3D" })).toBeDisabled();
  await expect(o.locator("tr[data-task-id]", { hasText: "South wall" })).toContainText("⚠ needs review");

  // A historical version: no colours, a notice, and no task creation.
  await o.goto(`/#/versions/${v1}`);
  await o.waitForFunction((v) => window.__bim1.source().versionId === v && window.__bim1.workspace().projectId, v1);
  await expect(o.getByTestId("historical-notice")).toContainText("historical version v1");
  await expect.poll(() => taskColors(o)).toEqual({});
  await o.evaluate((g) => window.__bim1.selectElement(g), COLUMN);
  await expect(o.getByTestId("element-historical")).toBeVisible();
  await expect(o.getByTestId("element-tasks").locator(".task-item")).toContainText("Column");
  await expect(o.getByTestId("new-task-form")).toHaveCount(0);

  // Version 3 is clean again; Wall South stays flagged until a person confirms it. Then tasks can be created.
  await uploadVersion(owner.page, modelId, Buffer.concat([DEMO, Buffer.from("\n")]), "house-rev3.ifc");
  await open3D(o, projectId);
  await expect.poll(() => taskColors(o)).toEqual({ [COLUMN]: RED, [EAST]: RED });
  await o.evaluate((g) => window.__bim1.selectElement(g), SOUTH);
  const again = o.getByTestId("element-tasks");
  await again.getByText("Confirm identity…").click();
  await again.getByLabel("Review note").fill("Checked on site against the drawings: same south wall.");
  await again.getByRole("button", { name: "Confirm it is the same element" }).click();
  await expect(again.getByText("New task on this element")).toBeVisible();
  await expect(again.getByTestId("element-needs-review")).toHaveCount(0);
  await expect.poll(() => taskColors(o)).toEqual({ [COLUMN]: RED, [EAST]: RED, [SOUTH]: RED });

  await owner.context.close();
  await wendy.context.close();
});

test("access changes while the project is open: demoted to viewer, then removed", async ({ browser }) => {
  test.setTimeout(240_000);
  const owner = await person(browser, "owner");
  const wendy = await person(browser, "wendy");
  const { projectId, versionId } = await project(owner, "Revocation");
  await addMember(owner, projectId, wendy, "worker");
  await call(owner.page, "POST", `/api/projects/${projectId}/tasks/`, { version_id: versionId, global_id: COLUMN, title: "Column", assignee_id: wendy.id });

  const w = wendy.page;
  await open3D(w, projectId);
  await expect.poll(() => taskColors(w)).toEqual({ [COLUMN]: RED });
  await w.evaluate((g) => window.__bim1.selectElement(g), COLUMN);
  await expect(w.getByTestId("element-tasks").locator(".task-item")).toContainText("Column");

  // Demoted to viewer: task colours, panel and element tasks go; the model (still readable) stays open.
  const users = await call<{ user_id: number; username: string }[]>(owner.page, "GET", `/api/projects/${projectId}/members/`);
  const id = users.find((u) => u.username === wendy.username)!.user_id;
  await call(owner.page, "PATCH", `/api/projects/${projectId}/members/${id}/`, { role: "viewer" });
  await w.evaluate(() => window.__bim1.pollNow());
  await expect.poll(() => taskColors(w)).toEqual({});
  await expect(w.getByTestId("tasks-panel")).toBeHidden();
  await expect(w.getByTestId("element-tasks")).toHaveCount(0);
  expect(await w.evaluate(() => window.__bim1.workspace().role)).toBe("viewer");
  expect(await w.evaluate(() => window.__bim1.source().kind)).toBe("saved");

  // Worker again, on her task page; then removed from the project: everything from it is cleared.
  await call(owner.page, "PATCH", `/api/projects/${projectId}/members/${id}/`, { role: "worker" });
  await call(owner.page, "PATCH", `/api/tasks/${(await call<{ results: { id: string }[] }>(owner.page, "GET", `/api/projects/${projectId}/tasks/`)).results[0].id}/`, {
    row_version: 2, assignee_id: id,
  });
  await w.evaluate(() => window.__bim1.pollNow());
  await w.goto(`/#/projects/${projectId}/tasks`);
  await expect(w.getByTestId("my-tasks").locator(".task-card")).toHaveCount(1);
  await call(owner.page, "DELETE", `/api/projects/${projectId}/members/${id}/`);
  await w.evaluate(() => window.__bim1.pollNow());
  await expect(w).toHaveURL(/#\/projects$/);
  await expect(w.getByTestId("my-tasks")).toHaveCount(0);
  await expect(w.locator("#error-text")).toContainText("You no longer have access to “Revocation”");
  await expect.poll(() => w.evaluate(() => window.__bim1.state())).toBe("empty");
  expect(await w.evaluate(() => window.__bim1.workspace())).toEqual({ projectId: null, role: null });
  await expect(w.getByTestId("project-list")).not.toContainText("Revocation");

  await owner.context.close();
  await wendy.context.close();
});

test("Show in 3D frames the task's element, and signing out clears every task view", async ({ browser }) => {
  test.setTimeout(180_000);
  const owner = await person(browser, "owner");
  const wendy = await person(browser, "wendy");
  const { projectId, versionId } = await project(owner, "Focus");
  await addMember(owner, projectId, wendy, "worker");
  await call(owner.page, "POST", `/api/projects/${projectId}/tasks/`, { version_id: versionId, global_id: COLUMN, title: "Column", assignee_id: wendy.id });

  const w = wendy.page;
  await w.goto(`/#/projects/${projectId}/tasks`);
  await w.getByTestId("my-tasks").getByRole("button", { name: "Show in 3D" }).click();
  await expect(w.locator("#app-overlay")).toBeHidden();
  await expect.poll(() => w.evaluate(() => window.__bim1.selected()), { timeout: 45_000 }).toBe(COLUMN);
  await expect.poll(() => taskColors(w)).toEqual({ [COLUMN]: RED });
  await expect(w.getByTestId("element-tasks").locator(".task-item")).toContainText("Column");
  await expect(w.locator("#workspace-nav")).toContainText("Focus");

  await w.locator("#workspace-nav").getByRole("link", { name: "My tasks" }).click();
  await w.getByRole("button", { name: "Sign out" }).click();
  await expect(w.locator("#btn-account")).toHaveText("Sign in");
  await expect.poll(() => w.evaluate(() => window.__bim1.state())).toBe("empty");
  expect(await taskColors(w)).toEqual({});
  await expect(w.getByTestId("tasks-panel")).toBeHidden();
  await expect(w.locator("#workspace-nav")).toBeHidden();
  expect(await w.evaluate(() => window.__bim1.workspace())).toEqual({ projectId: null, role: null });

  await owner.context.close();
  await wendy.context.close();
});

test("'Show normally' pressed while the see-through is still being drawn leaves the model drawn normally", async ({ browser }) => {
  test.setTimeout(180_000);
  const owner = await person(browser, "owner");
  const wendy = await person(browser, "wendy");
  const { projectId, versionId } = await project(owner, "Focus race");
  await addMember(owner, projectId, wendy, "worker");
  await call(owner.page, "POST", `/api/projects/${projectId}/tasks/`, { version_id: versionId, global_id: COLUMN, title: "Column", assignee_id: wendy.id });

  const w = wendy.page;
  await w.goto(`/#/projects/${projectId}/tasks`);
  // Press "Show normally" the moment its note appears: the see-through has only just started drawing then.
  await w.evaluate(() => {
    const flag = window as unknown as { earlyClick?: { xrayWhenClicked: string[]; busy: boolean } };
    new MutationObserver((_, observer) => {
      const off = document.querySelector<HTMLButtonElement>("[data-testid=xray-note] button");
      if (!off) return;
      observer.disconnect();
      flag.earlyClick = { xrayWhenClicked: window.__bim1.xray(), busy: window.__bim1.xrayBusy() };
      off.click();
    }).observe(document.body, { childList: true, subtree: true });
  });
  await w.getByTestId("my-tasks").getByRole("button", { name: "Show in 3D" }).click();
  await expect.poll(() => w.evaluate(() => window.__bim1.selected()), { timeout: 45_000 }).toBe(COLUMN);
  const early = await w.waitForFunction(() => (window as unknown as { earlyClick?: unknown }).earlyClick ?? null);
  expect(await early.jsonValue()).toEqual({ xrayWhenClicked: [], busy: true }); // clicked before it was drawn
  await expect.poll(() => w.evaluate(() => window.__bim1.xrayBusy())).toBe(false);
  expect(await w.evaluate(() => window.__bim1.xray())).toEqual([]); // not left see-through without a note
  await expect(w.getByTestId("xray-note")).toHaveCount(0);
  expect(await w.evaluate(() => window.__bim1.selected())).toBe(COLUMN);

  await owner.context.close();
  await wendy.context.close();
});
