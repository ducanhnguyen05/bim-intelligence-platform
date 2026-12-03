import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import { ALL_IDS, FIXTURE, byName, loadFixture, openApp, selectInTree } from "./helpers";

// Full stack: viewer (production build) + Django API + ingestion worker on a fresh *_e2e database.

const PASSWORD = "e2e-long-passphrase-123";
const unique = (prefix: string) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;

async function register(page: Page, username: string) {
  await page.locator("#btn-account").click();
  await page.getByRole("button", { name: "Create one" }).click();
  await page.getByLabel("Username").fill(username);
  await page.getByLabel("Password").fill(PASSWORD);
  await page.getByRole("button", { name: "Create account" }).click();
  await expect(page.getByTestId("project-list")).toBeVisible();
}

async function createProjectWithModel(page: Page, project: string, model = "Architecture") {
  await page.getByLabel("New project name").fill(project);
  await page.getByRole("button", { name: "Create project" }).click();
  await expect(page.getByRole("heading", { name: project })).toBeVisible();
  await page.getByLabel("New model name").fill(model);
  await page.getByRole("button", { name: "Add model" }).click();
  return page.locator(".model-card", { hasText: model });
}

async function waitForStatus(page: Page, status: string) {
  await expect(page.locator(`tr[data-status="${status}"]`).first()).toBeVisible({ timeout: 60_000 });
}

test.describe("projects, upload and stored data", () => {
  test("upload → ingestion → reopen → stored data agrees with the viewer for every element", async ({ page }) => {
    await openApp(page);
    await register(page, unique("owner"));
    const card = await createProjectWithModel(page, "E2E House");
    await card.getByLabel("Upload IFC to Architecture").setInputFiles(FIXTURE);
    await waitForStatus(page, "ready");
    await expect(page.locator("tr", { hasText: "demo-house.ifc" })).toContainText("7 elements");

    await page.getByRole("link", { name: "Open" }).click();
    await expect(page.locator("#app-overlay")).toBeHidden();
    await page.waitForFunction(() => window.__bim1.lastLoad && window.__bim1.source().kind === "saved", null, {
      timeout: 45_000,
    });
    await expect(page.locator("#privacy-badge")).toContainText("Saved in project");
    await expect(page.locator("#status")).toContainText("v1, saved");

    // Click path: the panel shows the stored reference and agreement with the local reading.
    await selectInTree(page, "Wall South", "IFCWALL");
    const stored = page.getByTestId("stored-section");
    await expect(stored).toContainText("Reference");
    await expect(page.getByTestId("stored-agreement")).toContainText("✓ All");

    // Every element of the demo model: IfcOpenShell (server) and web-ifc (browser) agree on every value.
    for (const gid of ALL_IDS) {
      const result = await page.evaluate(async (g) => {
        window.__bim1.lastStored = undefined;
        await window.__bim1.selectElement(g);
        return window.__bim1.lastStored as unknown as {
          globalId: string;
          comparison: { checked: number; differences: string[] };
        };
      }, gid);
      expect(result.globalId).toBe(gid);
      expect(result.comparison.differences, `differences for ${gid}`).toEqual([]);
      expect(result.comparison.checked).toBeGreaterThan(5);
    }
  });

  test("another user cannot see or open the project", async ({ browser }) => {
    const owner = await browser.newPage();
    await openApp(owner);
    await register(owner, unique("alice"));
    const card = await createProjectWithModel(owner, "Private project");
    await card.getByLabel("Upload IFC to Architecture").setInputFiles(FIXTURE);
    await waitForStatus(owner, "ready");
    const versionId = await owner.locator('tr[data-status="ready"]').first().getAttribute("data-version-id");
    const projectUrl = owner.url();

    const strangerContext = await browser.newContext();
    const stranger = await strangerContext.newPage();
    await openApp(stranger);
    await register(stranger, unique("mallory"));
    await expect(stranger.getByTestId("project-list")).not.toContainText("Private project");
    for (const path of [`/api/versions/${versionId}/`, `/api/versions/${versionId}/file`, `/api/versions/${versionId}/elements/`]) {
      expect((await stranger.request.get(path)).status(), path).toBe(404);
    }
    await stranger.goto(projectUrl.replace(/^https?:\/\/[^/]+/, ""));
    await expect(stranger.getByTestId("page-error").or(stranger.locator(".app-page .form-error"))).toContainText(
      /not found/i,
    );
    await strangerContext.close();
  });

  test("a signed-in user's local file is uploaded only after Save to project", async ({ page }) => {
    await openApp(page);
    await register(page, unique("saver"));
    await createProjectWithModel(page, "Save target");
    await page.getByRole("button", { name: "Close" }).click();

    const posts: string[] = [];
    page.on("request", (r) => {
      if (r.method() !== "GET") posts.push(`${r.method()} ${new URL(r.url()).pathname}`);
    });
    await loadFixture(page); // opened locally while signed in
    await selectInTree(page, "Wall South", "IFCWALL");
    expect(posts, "nothing is sent before Save to project").toEqual([]);
    await expect(page.getByTestId("stored-section")).toHaveCount(0);

    await page.locator("#btn-save").click();
    await page.getByRole("link", { name: "Save target" }).click();
    await expect(page.locator(".save-banner")).toContainText("demo-house.ifc");
    await page.getByRole("button", { name: "Save open file here" }).click();
    await waitForStatus(page, "ready");
    expect(posts.filter((p) => /\/api\/models\/[^/]+\/versions\/$/.test(p))).toHaveLength(1);
  });

  test("a truncated upload fails with a readable message", async ({ page }) => {
    await openApp(page);
    await register(page, unique("cut"));
    const card = await createProjectWithModel(page, "Broken upload");
    const data = readFileSync(FIXTURE);
    await card.getByLabel("Upload IFC to Architecture").setInputFiles({
      name: "cut.ifc",
      mimeType: "application/octet-stream",
      buffer: data.subarray(0, Math.floor(data.length / 2)),
    });
    await waitForStatus(page, "failed");
    await expect(page.locator('tr[data-status="failed"]')).toContainText("incomplete");
    await expect(page.getByRole("button", { name: "Retry" })).toBeVisible();
  });
});

test("the demo model's named wall is in the expected storey (fixture sanity)", () => {
  expect(byName("Wall South").container).toBe("Ground Floor");
});
