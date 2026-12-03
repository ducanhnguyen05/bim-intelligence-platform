// Regenerates the README screenshots in docs/images/ from a running build.
// Usage (from apps/viewer): npm run build && npx vite preview --port 4173 & node scripts/screenshots.mjs
// BASE_URL defaults to http://127.0.0.1:4173. The FZK-Haus shot is taken only if that corpus file is present;
// the signed-in screens only if the backend answers on /api (start backend/scripts/e2e-server.sh first).
import { chromium } from "@playwright/test";
import { existsSync, mkdirSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const repo = join(root, "..", "..");
const out = join(repo, "docs", "images");
const BASE = process.env.BASE_URL ?? "http://127.0.0.1:4173";
mkdirSync(out, { recursive: true });

const browser = await chromium.launch({ args: ["--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });

async function open(viewport, file = join(root, "tests/fixtures/demo-house.ifc")) {
  const page = await browser.newPage({ viewport, deviceScaleFactor: 1 });
  await page.goto(BASE);
  await page.waitForFunction(() => window.__bim1?.ready);
  if (file) {
    await page.setInputFiles("#file-input", file);
    await page.waitForFunction(() => window.__bim1.lastLoad || window.__bim1.lastError, null, { timeout: 120000 });
  }
  return page;
}
async function treeSelect(page, cls, name) {
  await page.locator(".tree summary", { hasText: cls }).first().click();
  const node = name ? page.locator(".tree .node", { hasText: name }) : page.locator(".tree ul .node").first();
  await node.first().click();
  await page.waitForTimeout(1200);
}
const shot = async (page, name) => {
  await page.screenshot({ path: join(out, name) });
  console.log(`docs/images/${name}`);
  await page.close();
};

let page = await open({ width: 1400, height: 860 });
await treeSelect(page, "IFCWALL", "Wall South");
await shot(page, "viewer-selection.png");

page = await open({ width: 1400, height: 860 });
await page.locator(".tree .node", { hasText: "First Floor" }).click();
await page.keyboard.press("i");
await page.waitForTimeout(500);
await page.keyboard.press("f");
await page.waitForTimeout(1500);
await shot(page, "viewer-storey-isolate.png");

page = await open({ width: 390, height: 844 });
await treeSelect(page, "IFCWALL", "Wall South");
await page.evaluate(() => window.scrollTo(0, 0)); // the tree click scrolls the stacked layout
await page.waitForTimeout(300);
await shot(page, "viewer-mobile.png");

page = await open({ width: 1400, height: 860 }, null);
await page.setInputFiles("#file-input", { name: "site-photo.jpg", mimeType: "image/jpeg", buffer: Buffer.from([0xff, 0xd8, 0xff, 0xe0, 0, 16]) });
await page.waitForSelector("[data-testid=error-state]:not([hidden])");
await shot(page, "viewer-error.png");

// Signed-in screens (v0.2.0): only when a backend is running (e.g. backend/scripts/e2e-server.sh).
const backendUp = await fetch(`${BASE}/api/health`).then((r) => r.ok).catch(() => false);
if (backendUp) {
  page = await open({ width: 1400, height: 860 }, null);
  await page.locator("#btn-account").click();
  await page.getByRole("button", { name: "Create one" }).click();
  await page.getByLabel("Username").fill(`demo-${Date.now().toString(36)}`);
  await page.getByLabel("Password").fill("screenshot-passphrase-123");
  await page.getByRole("button", { name: "Create account" }).click();
  await page.getByTestId("project-list").waitFor();
  await page.getByLabel("New project name").fill("Demo House project");
  await page.getByRole("button", { name: "Create project" }).click();
  await page.getByRole("heading", { name: "Demo House project" }).waitFor();
  await page.getByLabel("New model name").fill("Architecture");
  await page.getByRole("button", { name: "Add model" }).click();
  await page.getByLabel("Upload IFC to Architecture").setInputFiles(join(root, "tests/fixtures/demo-house.ifc"));
  await page.locator('tr[data-status="ready"]').waitFor({ timeout: 60000 });
  await page.waitForTimeout(300);
  await page.screenshot({ path: join(out, "platform-project.png") });
  console.log("docs/images/platform-project.png");
  await page.getByRole("link", { name: "Open" }).click();
  await page.waitForFunction(() => window.__bim1.lastLoad && window.__bim1.source().kind === "saved", null, {
    timeout: 60000,
  });
  await treeSelect(page, "IFCWALL", "Wall South");
  await page.getByTestId("stored-agreement").waitFor();
  await page.evaluate(() => document.querySelector("#props")?.scrollIntoView({ block: "start" }));
  await page.evaluate(() => {
    const side = document.querySelector(".side");
    const stored = document.querySelector("[data-testid=stored-section]");
    if (side && stored) side.scrollTop = stored.getBoundingClientRect().top - side.getBoundingClientRect().top + side.scrollTop - 380;
  });
  await page.waitForTimeout(300);
  await shot(page, "platform-saved-model.png");
}

const fzk = join(repo, "corpus/files/fzk_haus_ifc4.ifc");
if (existsSync(fzk)) {
  page = await open({ width: 1400, height: 860 }, fzk);
  await page.waitForTimeout(1500);
  await treeSelect(page, "IFCWINDOW");
  await shot(page, "viewer-fzk-haus.png");
}
await browser.close();
