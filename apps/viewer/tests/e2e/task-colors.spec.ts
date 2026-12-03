import { expect, test, type Page } from "@playwright/test";
import { loadFixture, openApp, pixelAt } from "./helpers";

// Persistent task colours and the temporary selection highlight, checked on rendered pixels (That Open engine).

const COLORS = { red: "#d32f2f", amber: "#f59e0b", green: "#2e7d32", purple: "#7b1fa2" } as const;
type Hue = keyof typeof COLORS | "cyan" | "other";

/** Hue class of a lit pixel: shading changes brightness, not these ratios. */
function hue([r, g, b]: [number, number, number]): Hue {
  const max = Math.max(r, g, b);
  if (max < 40 || max - Math.min(r, g, b) < 40) return "other"; // dark or grey
  if (b > r + 40 && g > r + 40) return "cyan";
  if (g > r + 25 && g > b + 25) return "green";
  if (r > g + 40 && b > g + 40) return "purple";
  if (r > g + 60 && r > b + 60 && Math.abs(g - b) < 40) return "red";
  if (r > b + 80 && g > b + 40) return "amber";
  return "other";
}

/** Points on screen whose element is known: one per distinct element, found by picking a grid of points. */
async function elementPoints(page: Page, wanted: number): Promise<{ gid: string; x: number; y: number }[]> {
  const box = (await page.locator("#viewport").boundingBox())!;
  const found = new Map<string, { gid: string; x: number; y: number }>();
  for (let fy = 0.3; fy <= 0.75; fy += 0.05) {
    for (let fx = 0.25; fx <= 0.75; fx += 0.05) {
      const x = Math.round(box.x + box.width * fx);
      const y = Math.round(box.y + box.height * fy);
      // The same element under the point and 3 px around it, so the sampled pixel is well inside it.
      const gids = await page.evaluate(
        async ([px, py]) => {
          const e = window.__bim1.engine!;
          return Promise.all([[0, 0], [3, 0], [-3, 0], [0, 3], [0, -3]].map(([dx, dy]) => e.pickAt(px + dx, py + dy)));
        },
        [x, y],
      );
      const gid = gids[0];
      if (gid && gids.every((g) => g === gid) && !found.has(gid)) found.set(gid, { gid, x, y });
    }
  }
  const points = [...found.values()];
  expect(points.length, "distinct elements visible in the default view").toBeGreaterThanOrEqual(wanted);
  return points.slice(0, wanted);
}

async function hues(page: Page, points: { x: number; y: number }[]): Promise<Hue[]> {
  const out: Hue[] = [];
  for (const p of points) out.push(hue(await pixelAt(page, p.x, p.y)));
  return out;
}

const engineCall = (page: Page, fn: string, arg: unknown) =>
  page.evaluate(([f, a]) => (window.__bim1.engine as unknown as Record<string, (x: unknown) => Promise<void>>)[f as string](a), [fn, arg]);

test("task colours persist under a temporary selection and come back after it", async ({ page }) => {
  await openApp(page);
  await loadFixture(page);
  const points = await elementPoints(page, 4);
  expect(await hues(page, points), "no task colour before any is set").toEqual(["other", "other", "other", "other"]);

  const [a, b, c, d] = points;
  const colors = { [a.gid]: COLORS.red, [b.gid]: COLORS.amber, [c.gid]: COLORS.green, [d.gid]: COLORS.purple };
  await engineCall(page, "setTaskColors", colors);
  await expect.poll(() => hues(page, points)).toEqual(["red", "amber", "green", "purple"]);
  expect(await page.evaluate(() => window.__bim1.engine!.getTaskColors())).toEqual(colors);

  // Selecting a coloured element shows the selection colour on it only.
  await engineCall(page, "select", [a.gid]);
  await expect.poll(() => hues(page, points)).toEqual(["cyan", "amber", "green", "purple"]);
  // Moving the selection restores the first element's task colour.
  await engineCall(page, "select", [b.gid]);
  await expect.poll(() => hues(page, points)).toEqual(["red", "cyan", "green", "purple"]);
  await engineCall(page, "select", []);
  await expect.poll(() => hues(page, points)).toEqual(["red", "amber", "green", "purple"]);

  // A status change replaces one element's colour; the others are untouched.
  await engineCall(page, "setTaskColors", { ...colors, [a.gid]: COLORS.green });
  await expect.poll(() => hues(page, points)).toEqual(["green", "amber", "green", "purple"]);

  // Selection on an uncoloured element, then clearing all task colours while it is selected.
  await engineCall(page, "setTaskColors", { [b.gid]: COLORS.amber });
  await engineCall(page, "select", [c.gid]);
  await expect.poll(() => hues(page, points)).toEqual(["other", "amber", "cyan", "other"]);
  await engineCall(page, "setTaskColors", {});
  await expect.poll(() => hues(page, points)).toEqual(["other", "other", "cyan", "other"]);
  await engineCall(page, "select", []);
  await expect.poll(() => hues(page, points)).toEqual(["other", "other", "other", "other"]);
});

test("isolating coloured elements keeps their colours, and show all brings the building back", async ({ page }) => {
  await openApp(page);
  await loadFixture(page);
  const points = await elementPoints(page, 2);
  const [a, b] = points;
  await engineCall(page, "setTaskColors", { [a.gid]: COLORS.red });
  await engineCall(page, "isolate", [a.gid]);
  const visible = await page.evaluate((ids) => window.__bim1.engine!.isVisible(ids), [a.gid, b.gid]);
  expect(visible).toEqual([true, false]);
  await expect.poll(async () => hue(await pixelAt(page, a.x, a.y))).toBe("red");
  await engineCall(page, "showAll", null);
  await expect.poll(() => hues(page, points)).toEqual(["red", "other"]);
});

test("unloading the model forgets its task colours", async ({ page }) => {
  await openApp(page);
  await loadFixture(page);
  const [a] = await elementPoints(page, 1);
  await engineCall(page, "setTaskColors", { [a.gid]: COLORS.red });
  await page.evaluate(() => window.__bim1.engine!.unload());
  expect(await page.evaluate(() => window.__bim1.engine!.getTaskColors())).toEqual({});
});
