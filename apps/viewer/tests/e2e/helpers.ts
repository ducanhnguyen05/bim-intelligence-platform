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
  const png = await page.screenshot({ clip: { x, y, width: 1, height: 1 } });
  const probe = await page.context().newPage();
  try {
    return await probe.evaluate(async (b64) => {
      const img = new Image();
      img.src = `data:image/png;base64,${b64}`;
      await img.decode();
      const c = document.createElement("canvas");
      c.width = c.height = 1;
      const ctx = c.getContext("2d")!;
      ctx.drawImage(img, 0, 0);
      const [r, g, b] = ctx.getImageData(0, 0, 1, 1).data;
      return [r, g, b] as [number, number, number];
    }, png.toString("base64"));
  } finally {
    await probe.close();
  }
}

// ---- v0.3.0: colours and multi-user setup ------------------------------------------------------

export type Hue = "red" | "amber" | "green" | "purple" | "cyan" | "other";

/** Hue class of a lit pixel: shading changes brightness, not these ratios. */
export function hue([r, g, b]: [number, number, number]): Hue {
  const max = Math.max(r, g, b);
  if (max < 40 || max - Math.min(r, g, b) < 40) return "other"; // dark or grey
  if (b > r + 40 && g > r + 40) return "cyan";
  if (g > r + 25 && g > b + 25) return "green";
  if (r > g + 40 && b > g + 40) return "purple";
  if (r > g + 60 && r > b + 60 && Math.abs(g - b) < 40) return "red";
  if (r > b + 80 && g > b + 40) return "amber";
  return "other";
}
