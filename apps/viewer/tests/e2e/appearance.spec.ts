import { expect, test, type Page } from "@playwright/test";
import { ALL_IDS, pixelAt, visibility } from "./helpers";
import { addMember, call, open3D, person, project, taskColors } from "./team";

// Users can always get the model's original IFC appearance back: "No task colours" removes every task colour
// (pixels identical to the model before any task existed), stays off across refreshes, and works together with
// isolation and selection. Checked for a manager and a worker.

type Rgb = [number, number, number];

/** Points on screen with an element under them (and 3 px around), spread over the default view. */
async function samplePoints(page: Page) {
  const box = (await page.locator("#viewport").boundingBox())!;
  const points: { x: number; y: number }[] = [];
  for (let fy = 0.3; fy <= 0.75; fy += 0.09) {
    for (let fx = 0.25; fx <= 0.75; fx += 0.09) {
      const x = Math.round(box.x + box.width * fx), y = Math.round(box.y + box.height * fy);
      const hits = await page.evaluate(
        ([px, py]) => Promise.all([[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]].map(([dx, dy]) => window.__bim1.engine!.pickAt(px + dx, py + dy))),
        [x, y],
      );
      if (hits[0] && hits.every((h) => h === hits[0])) points.push({ x, y });
    }
  }
  expect(points.length, "elements under the sample points").toBeGreaterThanOrEqual(4);
  return points;
}

async function pixels(page: Page, points: { x: number; y: number }[]): Promise<Rgb[]> {
  const out: Rgb[] = [];
  for (const p of points) out.push(await pixelAt(page, p.x, p.y));
  return out;
}

/** Largest per-channel difference between two renders of the same points. */
function maxDiff(a: Rgb[], b: Rgb[]) {
  return Math.max(...a.flatMap((p, i) => p.map((c, k) => Math.abs(c - b[i][k]))));
}

/** The pixels once the view has stopped changing (two identical reads in a row). */
async function settledPixels(page: Page, points: { x: number; y: number }[]): Promise<Rgb[]> {
  let last = await pixels(page, points);
  for (let i = 0; i < 20; i++) {
    await page.waitForTimeout(250);
    const now = await pixels(page, points);
    if (maxDiff(now, last) === 0) return now;
    last = now;
  }
  throw new Error("the 3D view did not settle");
}

const sameAs = (page: Page, points: { x: number; y: number }[], original: Rgb[]) =>
  expect.poll(async () => maxDiff(await pixels(page, points), original), { message: "pixels equal the original IFC appearance" }).toBeLessThanOrEqual(3);

async function checkRole(page: Page, original: Rgb[], points: { x: number; y: number }[], showLabel: string) {
  // Task colours are on: the sampled pixels differ from the original.
  await page.evaluate(() => window.__bim1.pollNow());
  await expect.poll(async () => Object.keys(await taskColors(page)).length).toBe(ALL_IDS.length);
  await expect.poll(async () => maxDiff(await pixels(page, points), original)).toBeGreaterThan(40);

  // "No task colours": the original appearance, and it stays off when the data refreshes.
  const mode = page.getByTestId("task-mode");
  await mode.selectOption("off");
  await expect.poll(() => taskColors(page)).toEqual({});
  await sameAs(page, points, original);
  await page.evaluate(() => window.__bim1.pollNow());
  await expect(page.getByTestId("tasks-panel")).toContainText("Updated");
  expect(await taskColors(page)).toEqual({});
  await sameAs(page, points, original);

  // A selection on top of the original appearance goes away completely.
  const { x, y } = points[0];
  await page.mouse.click(x, y);
  await expect.poll(() => page.evaluate(() => window.__bim1.selected())).not.toBeNull();
  await page.keyboard.press("Escape");
  await sameAs(page, points, original);

  // Isolation and "Show whole building" restore visibility without bringing colours back.
  await page.getByRole("button", { name: /^Isolate (my tasks|task elements)$/ }).click();
  await page.getByRole("button", { name: "Show whole building" }).click();
  await expect.poll(async () => Object.values(await visibility(page)).every(Boolean)).toBe(true);
  expect(await taskColors(page)).toEqual({});
  await sameAs(page, points, original);

  // And back to task colours.
  await mode.selectOption({ label: showLabel });
  await expect.poll(async () => Object.keys(await taskColors(page)).length).toBe(ALL_IDS.length);
}

test("'No task colours' restores the original IFC appearance for managers and workers", async ({ browser }) => {
  test.setTimeout(300_000);
  const owner = await person(browser, "owner");
  const maria = await person(browser, "maria");
  const wendy = await person(browser, "wendy");
  const { projectId, versionId } = await project(owner, "Appearance");
  await addMember(owner, projectId, maria, "manager");
  await addMember(owner, projectId, wendy, "worker");

  // The original appearance, recorded before any task exists.
  await open3D(maria.page, projectId);
  await open3D(wendy.page, projectId);
  await expect(maria.page.getByTestId("tasks-panel")).toContainText("No tasks in this model yet");
  const mPoints = await samplePoints(maria.page);
  const wPoints = await samplePoints(wendy.page);
  const mOriginal = await settledPixels(maria.page, mPoints);
  const wOriginal = await settledPixels(wendy.page, wPoints);

  // A task on every element, in all four statuses.
  const statuses = ["not_started", "in_progress", "blocked", "completed"];
  for (const [i, gid] of ALL_IDS.entries()) {
    const t = await call<{ id: string }>(maria.page, "POST", `/api/projects/${projectId}/tasks/`, {
      version_id: versionId, global_id: gid, title: `Task ${i + 1}`, assignee_id: wendy.id,
    });
    const status = statuses[i % statuses.length];
    if (status !== "not_started") {
      await call(maria.page, "POST", `/api/tasks/${t.id}/status/`, { row_version: 1, status, comment: status === "blocked" ? "Waiting for parts" : "" });
    }
  }

  await checkRole(maria.page, mOriginal, mPoints, "Show project progress");
  await checkRole(wendy.page, wOriginal, wPoints, "Show my tasks");

  for (const p of [owner, maria, wendy]) await p.context.close();
});
