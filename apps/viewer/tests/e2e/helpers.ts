import { expect, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

export const FIXTURE = fileURLToPath(new URL("../fixtures/demo-house.ifc", import.meta.url));
export const EXPECTED = JSON.parse(readFileSync(new URL("../fixtures/demo-house.expected.json", import.meta.url), "utf8")) as {
  schema: string;
  elements: { globalId: string; ifcClass: string; name: string; description: string | null; container: string; materials: string[] }[];
  storeys: { globalId: string; name: string; elements: string[] }[];
};
export const byName = (name: string) => EXPECTED.elements.find((e) => e.name === name)!;
export const ALL_IDS = EXPECTED.elements.map((e) => e.globalId);

/** Opens the app and waits until the 3D engine is initialised. */
export async function openApp(page: Page, query = "") {
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(`/${query}`);
  await page.waitForFunction(() => window.__bim1?.ready);
  return errors;
}

/** Loads a file through the real file input and waits for the result. */
export async function loadFile(page: Page, file: string | { name: string; mimeType: string; buffer: Buffer } = FIXTURE) {
  await page.evaluate(() => {
    window.__bim1.lastLoad = undefined;
    window.__bim1.lastError = undefined;
  });
  await page.setInputFiles("#file-input", file);
  await page.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError, null, { timeout: 45_000 });
}

export async function loadFixture(page: Page) {
  await loadFile(page);
  expect(await page.evaluate(() => window.__bim1.lastError ?? null)).toBeNull();
}

/** Selects an element through the spatial tree (opens its class group first). */
export async function selectInTree(page: Page, name: string, ifcClass: string) {
  const group = page.locator(".tree summary", { hasText: ifcClass }).first();
  if (!(await group.evaluate((s) => (s.parentElement as HTMLDetailsElement).open))) await group.click();
  await page.locator(".tree .node", { hasText: new RegExp(`^${name}$`) }).click();
  await expect(page.locator(".sel-title")).toContainText(name);
}

export async function visibility(page: Page): Promise<Record<string, boolean>> {
  return page.evaluate(async (ids) => {
    const v = await window.__bim1.engine!.isVisible(ids);
    return Object.fromEntries(ids.map((id, i) => [id, v[i]]));
  }, ALL_IDS);
}

/** RGB of a screen pixel, read from a real screenshot (the WebGL buffer itself is not readable). */
export async function pixelAt(page: Page, x: number, y: number): Promise<[number, number, number]> {
  return (await pixelsAt(page, [{ x, y }]))[0];
}

/**
 * RGB of several screen pixels, all read from one screenshot of the area that contains them, so every value comes
 * from the same rendered frame. (One screenshot per point took about 0.3 s each on the development VM, and longer
 * on CI runners: 25 points did not fit into one 15 s poll there.)
 */
export async function pixelsAt(page: Page, points: readonly { x: number; y: number }[]): Promise<[number, number, number][]> {
  const x0 = Math.min(...points.map((p) => p.x)), y0 = Math.min(...points.map((p) => p.y));
  const x1 = Math.max(...points.map((p) => p.x)), y1 = Math.max(...points.map((p) => p.y));
  const png = await page.screenshot({ clip: { x: x0, y: y0, width: x1 - x0 + 1, height: y1 - y0 + 1 } });
  const probe = await page.context().newPage();
  try {
    return await probe.evaluate(
      async ({ b64, at }) => {
        const img = new Image();
        img.src = `data:image/png;base64,${b64}`;
        await img.decode();
        const c = document.createElement("canvas");
        c.width = img.width;
        c.height = img.height;
        const ctx = c.getContext("2d", { willReadFrequently: true })!;
        ctx.drawImage(img, 0, 0);
        return at.map(([x, y]) => {
          const [r, g, b] = ctx.getImageData(x, y, 1, 1).data;
          return [r, g, b] as [number, number, number];
        });
      },
      { b64: png.toString("base64"), at: points.map((p) => [p.x - x0, p.y - y0]) },
    );
  } finally {
    await probe.close();
  }
}

// ---- v0.3.0: colours and multi-user setup ------------------------------------------------------

export type Hue = "red" | "amber" | "green" | "purple" | "cyan" | "indigo" | "other";

/** Hue class of a lit pixel: shading changes brightness, not these ratios. */
export function hue([r, g, b]: [number, number, number]): Hue {
  const max = Math.max(r, g, b);
  if (max < 40 || max - Math.min(r, g, b) < 40) return "other"; // dark or grey
  if (b > r + 40 && g > r + 40) return "cyan";
  if (b > r + 50 && b > g + 50 && Math.abs(r - g) < 45) return "indigo"; // the AI highlight (#4f46e5)
  if (g > r + 25 && g > b + 25) return "green";
  if (r > g + 40 && b > g + 40) return "purple";
  if (r > g + 60 && r > b + 60 && Math.abs(g - b) < 40) return "red";
  if (r > b + 80 && g > b + 40) return "amber";
  return "other";
}
