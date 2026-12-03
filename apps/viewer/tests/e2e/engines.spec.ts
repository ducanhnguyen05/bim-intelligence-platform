import { expect, test } from "@playwright/test";
import { ALL_IDS, loadFixture, openApp } from "./helpers";

// ifc-lite is kept only as the benchmark comparison engine; this guards that it still loads.
test("benchmark engine (ifc-lite) still loads the fixture", async ({ page }) => {
  const errors = await openApp(page, "?engine=ifclite");
  await loadFixture(page);
  expect((await page.evaluate(() => window.__bim1.engine!.listGlobalIds())).sort()).toEqual([...ALL_IDS].sort());
  expect(errors).toEqual([]);
});
