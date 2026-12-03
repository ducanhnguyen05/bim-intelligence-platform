import { expect, test } from "@playwright/test";
import { ALL_IDS, EXPECTED, byName, loadFile, loadFixture, openApp, pixelAt, selectInTree, visibility } from "./helpers";

test.describe("BIM Intelligence Platform viewer", () => {
  test("shows the empty state before a model is loaded", async ({ page }) => {
    await openApp(page);
    await expect(page.getByTestId("empty-state")).toBeVisible();
    await expect(page.locator("#status")).toHaveText("No model loaded");
    for (const id of ["#btn-fit", "#btn-hide", "#btn-isolate", "#btn-showall"]) await expect(page.locator(id)).toBeDisabled();
  });

  test("loads an IFC file locally and lists its spatial structure", async ({ page }) => {
    const errors = await openApp(page);
    await loadFixture(page);
    await expect(page.getByTestId("empty-state")).toBeHidden();
    await expect(page.getByTestId("loading-state")).toBeHidden();
    await expect(page.locator("#status")).toContainText(`demo-house.ifc · ${EXPECTED.schema} · ${ALL_IDS.length} elements`);
    for (const s of EXPECTED.storeys) await expect(page.locator(".tree .node", { hasText: s.name })).toBeVisible();
    expect((await page.evaluate(() => window.__bim1.engine!.listGlobalIds())).sort()).toEqual([...ALL_IDS].sort());
    expect(errors).toEqual([]);
  });

  test("click in the 3D view selects and highlights an element; clicking empty space clears it", async ({ page }) => {
    await openApp(page);
    await loadFixture(page);
    const box = (await page.locator("#viewport").boundingBox())!;
    const x = Math.round(box.x + box.width / 2), y = Math.round(box.y + box.height / 2);
    const before = await pixelAt(page, x, y);
    await page.mouse.click(x, y);
    await expect.poll(() => page.evaluate(() => window.__bim1.selected())).not.toBeNull();
    const gid = await page.evaluate(() => window.__bim1.selected());
    expect(ALL_IDS).toContain(gid);
    await expect(page.getByTestId("props")).toContainText(gid!);
    // The selection colour is cyan (#06b6d4), distinct from every task status colour: blue clearly above red.
    await expect.poll(async () => { const [r, , b] = await pixelAt(page, x, y); return b - r; }).toBeGreaterThan(80);
    expect(before[2] - before[0]).toBeLessThan(60); // it was not cyan before
    // Top-left corner of the view shows sky/grid only.
    await page.mouse.click(box.x + 15, box.y + 15);
    await expect.poll(() => page.evaluate(() => window.__bim1.selected())).toBeNull();
    await expect(page.getByTestId("props")).toContainText("Click an element");
  });

  test("shows IFC data from the file, including type-inherited sets and absent values", async ({ page }) => {
    await openApp(page);
    await loadFixture(page);
    const wall = byName("Wall South");
    await selectInTree(page, "Wall South", "IFCWALL");
    const props = page.getByTestId("props");
    await expect(props).toContainText(wall.globalId);
    await expect(props).toContainText("IFCWALL");
    await expect(props).toContainText("South facade wall");
    await expect(props).toContainText("Ground Floor · IFCBUILDINGSTOREY");
    await expect(props).toContainText("Concrete C30/37");
    const typeSet = props.locator("details.set", { hasText: "from type" });
    await expect(typeSet).toContainText("FireRating");
    await expect(typeSet).toContainText("REI 60");
    await expect(props.getByTestId("qtos")).toContainText("Qto_WallBaseQuantities");
    await expect(props.getByTestId("qtos")).toContainText("Length");

    await selectInTree(page, "Wall East", "IFCWALL");
    await expect(props.locator("dt:has-text('Description') + dd")).toHaveText("not present in file");

    await selectInTree(page, "Column C1", "IFCCOLUMN");
    await expect(props.getByTestId("psets")).toContainText("No property sets in file for this element.");
    await expect(props.getByTestId("qtos")).toContainText("No quantity sets in file for this element.");
    await expect(props).toContainText("Steel S355");
    await expect(props).toContainText("First Floor");
  });

  test("hide, isolate and show all", async ({ page }) => {
    await openApp(page);
    await loadFixture(page);
    const wall = byName("Wall South").globalId;
    await selectInTree(page, "Wall South", "IFCWALL");

    await page.locator("#btn-isolate").click();
    await expect.poll(() => visibility(page)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, id === wall])));

    await page.locator("#btn-showall").click();
    await expect.poll(() => visibility(page)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, true])));

    await page.locator("#btn-hide").click();
    await expect.poll(() => visibility(page)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, id !== wall])));
    await expect(page.locator("#btn-hide")).toBeDisabled(); // hiding clears the selection

    await page.keyboard.press("s");
    await expect.poll(() => visibility(page)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, true])));
  });

  test("selecting a storey in the tree isolates everything it contains", async ({ page }) => {
    await openApp(page);
    await loadFixture(page);
    const storey = EXPECTED.storeys.find((s) => s.name === "First Floor")!;
    await page.locator(".tree .node", { hasText: "First Floor" }).click();
    await expect(page.getByTestId("props")).toContainText(`${storey.elements.length} elements`);
    await page.keyboard.press("i");
    await expect.poll(() => visibility(page)).toEqual(Object.fromEntries(ALL_IDS.map((id) => [id, storey.elements.includes(id)])));
    await page.keyboard.press("Escape");
    await expect.poll(() => page.evaluate(() => window.__bim1.selected())).toBeNull();
  });

  test("rejects files that are not IFC with a clear message and stays usable", async ({ page }) => {
    await openApp(page);
    await loadFile(page, { name: "notes.txt", mimeType: "text/plain", buffer: Buffer.from("hello, not a model") });
    await expect(page.getByTestId("error-state")).toContainText("not an IFC file");
    await expect(page.getByTestId("empty-state")).toBeVisible();

    await loadFile(page, { name: "model.ifczip", mimeType: "application/zip", buffer: Buffer.from([0x50, 0x4b, 0x03, 0x04, 0, 0, 0, 0]) });
    await expect(page.getByTestId("error-state")).toContainText("Unzip it");

    await loadFixture(page);
    await expect(page.getByTestId("error-state")).toBeHidden();
    await expect(page.locator("#status")).toContainText("7 elements");
  });

  test("demo model button loads the bundled sample", async ({ page }) => {
    await openApp(page);
    await page.locator("#btn-demo").click();
    await page.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError);
    await expect(page.locator("#status")).toContainText("demo-house.ifc · IFC4 · 7 elements");
  });
});
