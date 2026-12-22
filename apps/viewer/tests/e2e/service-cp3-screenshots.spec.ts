import { expect, test, type Page } from "@playwright/test";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { call, manage, open3D, signIn } from "./team";

// Pictures of service documents (v0.6.0 CP3.1) on the synthetic Harbour Workshop demo and its synthetic documents
// (seed_harbour_documents: generated PDFs, no real manual). Not part of a normal run: it needs
// SERVICE_CP3_SCREENSHOTS=<folder> and the local e2e backend, writes to that folder only, and changes the demo in the
// e2e database at the end (it withdraws the AHU-01 warranty certificate). It uploads nothing.
const OUT = process.env.SERVICE_CP3_SCREENSHOTS;
test.skip(!OUT, "set SERVICE_CP3_SCREENSHOTS=<folder> to write the pictures");
test.use({ viewport: { width: 1440, height: 900 } });

const STORAGE = process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`;
const ACCOUNTS = `${STORAGE}/harbour-accounts.txt`;
const SEEDED = `${STORAGE}/harbour-documents.seeded`;
const shot = (page: Page, name: string) => page.screenshot({ path: join(OUT!, `${name}.png`) });

test("service CP3.1 screenshots", async ({ browser }) => {
  test.setTimeout(420_000);
  mkdirSync(OUT!, { recursive: true });
  if (!existsSync(ACCOUNTS)) manage("seed_harbour_demo", "--credentials-file", ACCOUNTS);
  if (!existsSync(SEEDED)) {
    manage("seed_harbour_documents");
    writeFileSync(SEEDED, "");
  }
  const password = Object.fromEntries([...readFileSync(ACCOUNTS, "utf8").matchAll(/^ {2}\S+\s+(harbour\.\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
  const enter = async (user: string) => {
    const p = await signIn(browser, user, password[user]);
    await p.page.setViewportSize({ width: 1440, height: 900 });
    return p.page;
  };
  const fm = await enter("harbour.facility");
  const project = (await call<{ id: string; name: string }[]>(fm, "GET", "/api/projects/")).find((p) => p.name === "Harbour Workshop (demo)")!.id;
  const go = async (page: Page, rest: string, ready: string) => {
    await page.goto("/#/projects");
    await page.goto(`/#/projects/${project}/service${rest}`);
    await expect(page.getByTestId(ready).first()).toBeVisible();
    await page.waitForTimeout(400);
  };
  const top = (page: Page) => page.evaluate(() => window.scrollTo(0, 0));
  const assetOf = async (code: string) => (await call<{ results: { id: string; code: string }[] }>(fm, "GET", `/api/projects/${project}/assets/?q=${code}`)).results.find((a) => a.code === code)!.id;

  // --- the facility manager's library ---
  await go(fm, "/documents", "doc-table");
  await shot(fm, "01-manager-library");
  const search = fm.getByTestId("doc-search");
  await search.getByRole("searchbox").fill("filter AHU-01");
  await search.getByRole("button", { name: "Search" }).click();
  await expect(fm.getByTestId("doc-hits").locator("mark").first()).toBeVisible();
  await fm.getByTestId("doc-search").scrollIntoViewIfNeeded();
  await shot(fm, "02-manager-search-highlights");
  await fm.getByTestId("doc-hits").locator("li").first().getByRole("button", { name: "Show the text" }).click();
  await expect(fm.getByTestId("doc-page-text").first()).toBeVisible();
  await fm.getByTestId("doc-page-text").first().scrollIntoViewIfNeeded();
  await shot(fm, "03-manager-search-page-text");

  await fm.getByTestId("doc-table").getByRole("link", { name: "Air handling unit AHU-01: operation and maintenance" }).click();
  await expect(fm.getByTestId("doc-current")).toBeVisible();
  await fm.getByTestId("doc-revisions").locator("summary").click();
  await top(fm);
  await shot(fm, "04-manager-document-revisions");
  await fm.getByTestId("doc-revisions").scrollIntoViewIfNeeded();
  await shot(fm, "05-manager-document-links-history");

  await go(fm, "/documents/in_review", "doc-table");
  await fm.getByTestId("doc-table").getByRole("link", { name: /SMOKE-DEMO-OPT/ }).click();
  await expect(fm.getByTestId("doc-publish-form")).toBeVisible();
  await fm.getByTestId("doc-publish-form").scrollIntoViewIfNeeded();
  await shot(fm, "06-manager-review-publish-confirmation");

  await go(fm, "/documents/attention", "doc-table");
  await expect(fm.getByTestId("doc-table")).toContainText("Fire door certificate (protected copy)");
  await shot(fm, "07-manager-attention-unsupported");
  await fm.getByTestId("doc-table").getByRole("link", { name: "Fire door certificate (protected copy)" }).click();
  await expect(fm.getByTestId("doc-pending")).toContainText(/not supported|Not supported/i);
  await shot(fm, "08-manager-encrypted-refused");

  await go(fm, "/documents/upload", "doc-upload-form");
  await shot(fm, "09-manager-upload-form");

  await go(fm, "/types", "type-table");
  await shot(fm, "10-manager-equipment-types");
  await fm.getByTestId("type-table").getByRole("link", { name: "EXIT-DEMO" }).click();
  await expect(fm.getByTestId("type-head")).toBeVisible();
  await shot(fm, "11-manager-equipment-type");

  const ahu = await assetOf("AHU-01");
  await go(fm, `/assets/${ahu}`, "asset-head");
  await fm.getByTestId("asset-type").scrollIntoViewIfNeeded();
  await shot(fm, "12-manager-asset-type-warranty-documents");

  // --- the owner in 3D: the selected unit's documents in the Service tab ---
  const owner = await enter("harbour.owner");
  await open3D(owner, project);
  await owner.locator(".tree summary", { hasText: "IFCUNITARYEQUIPMENT" }).first().click();
  await owner.locator(".tree .node", { hasText: /AHU-01/ }).first().click();
  await owner.locator("[data-testid=property-tabs] [data-tab=service]").click();
  await expect(owner.getByTestId("element-docs")).toBeVisible();
  await expect(owner.getByTestId("element-docs")).toContainText("Air handling unit AHU-01");
  await owner.waitForTimeout(1500);
  await shot(owner, "13-owner-3d-element-documents");

  // --- technician B: the exit light leaflet through the type of the lights they test; nothing else ---
  const tech = await enter("harbour.technician-b");
  await go(tech, "/documents", "doc-table");
  await expect(tech.getByTestId("doc-table")).toContainText("Emergency exit light EXIT-DEMO-3H: testing");
  await shot(tech, "14-technician-documents");
  await tech.getByTestId("doc-table").getByRole("link", { name: "Emergency exit light EXIT-DEMO-3H: testing" }).click();
  await expect(tech.getByTestId("doc-head")).toContainText("EXIT-DEMO-3H");
  await expect(tech.getByTestId("doc-current").getByTestId("doc-open")).toBeVisible();
  await shot(tech, "15-technician-document");
  await go(tech, "/orders", "service-orders");
  await tech.locator("[data-testid=service-orders] a", { hasText: /emergency light/i }).first().click();
  await expect(tech.getByTestId("order-documents")).toContainText("EXIT-DEMO-3H");
  await tech.getByTestId("order-documents").scrollIntoViewIfNeeded();
  await shot(tech, "16-technician-order-documents");

  // --- warranty evidence after the certificate is withdrawn: review asked, dates kept ---
  const cert = (await call<{ results: { id: string; title: string; row_version: number }[] }>(fm, "GET", `/api/projects/${project}/documents/?q=warranty`)).results.find((d) => d.title === "AHU-01 warranty certificate")!;
  await call(fm, "POST", `/api/documents/${cert.id}/withdraw/`, { row_version: cert.row_version, reason: "Issued for another serial number (demo)." });
  await go(fm, `/assets/${ahu}`, "asset-head");
  await expect(fm.getByTestId("warranty-needs-review")).toBeVisible();
  await fm.getByTestId("asset-warranty").scrollIntoViewIfNeeded();
  await shot(fm, "17-manager-warranty-needs-review");

  // --- Finnish, and a phone-width screen ---
  await fm.evaluate(() => localStorage.setItem("bim.lang", "fi"));
  await fm.reload();
  await go(fm, "/documents", "doc-table");
  await shot(fm, "18-manager-library-fi");
  await fm.evaluate(() => localStorage.setItem("bim.lang", "en"));
  await tech.setViewportSize({ width: 390, height: 844 });
  await go(tech, "/documents", "doc-table");
  await shot(tech, "19-technician-documents-phone");
});
