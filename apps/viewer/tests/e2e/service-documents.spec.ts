import { expect, test, type Browser, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { call, manage, signIn } from "./team";

// Service documents (v0.6.0 CP3.1), full stack, through the browser, on the synthetic Harbour Workshop only:
// 1. the owner's library, search with highlighted words and page text, the secured file, the unsupported copy;
// 2. the facility manager uploads a PDF, links it to an asset and publishes it after confirming what it applies to;
//    the technician with unfinished work on that asset finds it, another technician does not; removing the link
//    ends access at once;
// 3. warranty evidence: the asset's warranty points to a certificate; withdrawing it asks for a review and keeps
//    the dates;
// 4. construction, logistics and viewer roles get no document surface; a technician cannot reach managers' documents;
// 5. the asset page shows the verified type and documents; Finnish labels; nothing overflows a phone-width screen.

const BACKEND = fileURLToPath(new URL("../../../../backend/", import.meta.url));
const STORAGE = process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`;
const ACCOUNTS = `${STORAGE}/harbour-accounts.txt`;

const SEEDED = `${STORAGE}/harbour-documents.seeded`;

/** Seeds Harbour Workshop and its demonstration documents once per e2e database; username → password. The first
 * upload in these tests makes the project private (ADR-005: an upload may be real data), after which the seed
 * rightly refuses to touch it, so it runs only once. */
function harbourAccounts(): Record<string, string> {
  if (!existsSync(ACCOUNTS)) manage("seed_harbour_demo", "--credentials-file", ACCOUNTS);
  if (!existsSync(SEEDED)) {
    manage("seed_harbour_documents");
    writeFileSync(SEEDED, "");
  }
  return Object.fromEntries([...readFileSync(ACCOUNTS, "utf8").matchAll(/^ {2}\S+\s+(harbour\.\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
}
async function harbour(browser: Browser, username: string) {
  const who = await signIn(browser, username, harbourAccounts()[username]);
  const projects = await call<{ id: string; name: string }[]>(who.page, "GET", "/api/projects/");
  return { who, projectId: projects.find((p) => p.name === "Harbour Workshop (demo)")!.id };
}

/** A synthetic one-page PDF from the backend's generator (documents/synthetic.py): original text only. */
function leaflet(heading: string, lines: string[]): Buffer {
  const venv = `${BACKEND}.venv/bin/python`;
  const python = process.env.PYTHON ?? (existsSync(venv) ? venv : "python");
  const code = "import json,sys\nfrom documents import synthetic as s\nh,l=json.loads(sys.argv[1])\nsys.stdout.buffer.write(s.leaflet(h,l))";
  return execFileSync(python, ["-c", code, JSON.stringify([heading, lines])], { cwd: BACKEND });
}

const docsUrl = (projectId: string, rest = "") => `/#/projects/${projectId}/service/documents${rest}`;
async function open(page: Page, hash: string) {
  await page.goto("/#/projects");
  await page.goto(hash);
}
const status = async (page: Page, url: string) => (await page.request.get(url)).status();
const unique = (s: string) => `${s} ${Date.now().toString(36)}`;

interface Doc {
  id: string;
  title: string;
  row_version: number;
  current_revision: { id: string; number: number } | null;
}
async function findDoc(page: Page, projectId: string, title: string): Promise<Doc> {
  const r = await call<{ results: Doc[] }>(page, "GET", `/api/projects/${projectId}/documents/?status=all&q=${encodeURIComponent(title)}`);
  const d = r.results.find((x) => x.title === title);
  expect(d, title).toBeTruthy();
  return d!;
}
async function assetId(page: Page, projectId: string, code: string): Promise<string> {
  const r = await call<{ results: { id: string; code: string }[] }>(page, "GET", `/api/projects/${projectId}/assets/?q=${code}`);
  return r.results.find((a) => a.code === code)!.id;
}

/** Uploads a PDF through the upload page and waits until its text is read; returns the document id. */
async function uploadThroughPage(page: Page, projectId: string, title: string, pdf: Buffer, audience: "managers" | "technicians", category = "manual") {
  await open(page, docsUrl(projectId, "/upload"));
  const form = page.getByTestId("doc-upload-form");
  await form.getByTestId("doc-file").setInputFiles({ name: "synthetic.pdf", mimeType: "application/pdf", buffer: pdf });
  await form.getByLabel("Title", { exact: true }).fill(title);
  await form.getByLabel("Category").selectOption(category);
  await form.getByLabel("Language").selectOption("en");
  await form.getByLabel("Who may see it").selectOption(audience);
  await form.getByRole("button", { name: "Upload" }).click();
  await expect(page.getByTestId("doc-head")).toContainText(title);
  // The worker reads the text in the background; the page follows on its own.
  await expect(page.getByTestId("doc-pending").getByTestId("doc-extraction")).toHaveAttribute("data-value", "ready", { timeout: 60_000 });
  return page.url().split("/").at(-1)!;
}

async function addLink(page: Page, kind: string, targetText: string, reason?: string) {
  const fold = page.getByTestId("doc-add-link");
  if (!(await fold.evaluate((d: HTMLDetailsElement) => d.open))) await fold.locator("summary").click();
  const form = page.getByTestId("doc-link-form");
  await form.getByLabel("Link to").selectOption(kind);
  const target = form.getByTestId("doc-link-target");
  const value = await target.locator("option", { hasText: targetText }).first().getAttribute("value");
  await target.selectOption(value!);
  if (reason) {
    await form.getByRole("checkbox").check();
    await form.getByLabel("Why").fill(reason);
  }
  await form.getByRole("button", { name: "Add a link" }).click();
  await expect(page.getByTestId("doc-link-table")).toContainText(targetText);
}

async function publish(page: Page) {
  const fold = page.getByTestId("doc-publish");
  if (!(await fold.evaluate((d: HTMLDetailsElement) => d.open))) await fold.locator("summary").click();
  const form = page.getByTestId("doc-publish-form");
  await form.getByTestId("doc-applies").check();
  await form.getByRole("button", { name: "Publish" }).click();
  await expect(page.getByTestId("doc-unpublished")).toHaveCount(0);
  await expect(page.getByTestId("doc-current")).toContainText("rev. 1");
}

test.describe.configure({ mode: "serial" });

test("the owner's library: summary, search with highlights and page text, a secured file, an unsupported copy", async ({ browser }) => {
  const { who, projectId } = await harbour(browser, "harbour.owner");
  const page = who.page;
  await open(page, docsUrl(projectId));
  await expect(page.getByTestId("doc-summary")).toBeVisible();
  const table = page.getByTestId("doc-table");
  for (const title of ["Air handling unit AHU-01: operation and maintenance", "AHU-01 warranty certificate", "Emergency exit light EXIT-DEMO-3H: testing", "Handover inspection record (scanned)"]) {
    await expect(table).toContainText(title);
  }
  await expect(page.getByTestId("doc-usage")).toContainText("GB");

  // Search: every word must match; the code matches with or without its hyphen.
  const search = page.getByTestId("doc-search");
  await search.getByRole("searchbox").fill("filter AHU01");
  await search.getByRole("button", { name: "Search" }).click();
  const hits = page.getByTestId("doc-hits");
  await expect(hits.locator("li").first()).toBeVisible();
  await expect(hits.locator("mark").first()).toBeVisible();
  await expect(hits).toContainText("Air handling unit AHU-01");
  await hits.locator("li").first().getByRole("button", { name: "Show the text" }).click();
  await expect(page.getByTestId("doc-page-text").first()).toContainText(/filter/i);
  // A word that occurs in no published text: nothing, and no error.
  await search.getByRole("searchbox").fill("xylophone");
  await search.getByRole("button", { name: "Search" }).click();
  await expect(page.getByTestId("doc-hit-count")).toContainText("0");

  // The file: served inline as a PDF, never cached, never sniffed; only through the session.
  const manual = await findDoc(page, projectId, "Air handling unit AHU-01: operation and maintenance");
  expect(manual.current_revision!.number).toBe(2);
  const file = await page.request.get(`/api/document-revisions/${manual.current_revision!.id}/file`);
  expect(file.status()).toBe(200);
  expect(file.headers()["content-type"]).toContain("application/pdf");
  expect(file.headers()["cache-control"]).toContain("no-store");
  expect(file.headers()["x-content-type-options"]).toBe("nosniff");
  expect((await file.body()).subarray(0, 5).toString()).toBe("%PDF-");
  const anonymous = await browser.newContext();
  expect((await anonymous.request.get(`${page.url().split("/#")[0]}/api/document-revisions/${manual.current_revision!.id}/file`)).status()).toBeGreaterThanOrEqual(401);
  await anonymous.close();

  // The protected copy is refused, not opened: it waits in "needs attention" with the reason.
  await open(page, docsUrl(projectId, "/attention"));
  const row = page.getByTestId("doc-table").locator("tr", { hasText: "Fire door certificate (protected copy)" });
  await expect(row.getByTestId("doc-extraction")).toHaveAttribute("data-value", "unsupported");

  // The manual's history: revision 1 superseded by 2.
  await open(page, docsUrl(projectId, `/${manual.id}`));
  await expect(page.getByTestId("doc-current")).toContainText("2");
  await page.getByTestId("doc-revisions").locator("summary").click();
  await expect(page.getByTestId("doc-revision-table").locator("[data-testid=doc-review][data-value=superseded]")).toHaveCount(1);
  await who.context.close();
});

test("upload, link and publish; only the technician with unfinished work on the asset sees it, until the link goes", async ({ browser }) => {
  // Three users, an upload, text extraction (allowed 60 s by itself) and a publication: 35-45 s here, 2-2.5 times
  // that on CI's software renderer, where the default 60 s was exceeded (CI run 51186689829).
  test.setTimeout(240_000);
  const fm = await harbour(browser, "harbour.facility");
  const title = unique("Pump P-01 seal replacement");
  const id = await uploadThroughPage(fm.who.page, fm.projectId, title, leaflet("Pump P-01 seal replacement", ["Replace the zephyrine gasket every 3 years.", "Tighten the flange bolts crosswise."]), "technicians");
  // An upload may be real data: the synthetic demo project is private from now on (ADR-005).
  const provenance = manage("shell", "-c", `from projects.models import Project; print(Project.objects.get(pk="${fm.projectId}").data_provenance)`);
  expect(provenance.trim().split("\n").at(-1)).toBe("private");
  // Not visible to anyone else while it is a draft.
  const techA = await harbour(browser, "harbour.technician-a");
  expect(await status(techA.who.page, `/api/documents/${id}/`)).toBe(404);

  await addLink(fm.who.page, "asset", "P-01");
  await publish(fm.who.page);

  // Technician A has the blocked pump inspection on P-01: the document is in their list, their order and search.
  await open(techA.who.page, docsUrl(techA.projectId));
  await expect(techA.who.page.getByTestId("doc-table")).toContainText(title);
  await expect(techA.who.page.getByTestId("doc-table")).not.toContainText("AHU-01 warranty certificate");
  const search = techA.who.page.getByTestId("doc-search");
  await search.getByRole("searchbox").fill("zephyrine gasket");
  await search.getByRole("button", { name: "Search" }).click();
  await expect(techA.who.page.getByTestId("doc-hits")).toContainText(title);
  await techA.who.page.getByTestId("doc-table").getByRole("link", { name: title }).click();
  await expect(techA.who.page.getByTestId("doc-head")).toContainText(title); // the document's page, not the list
  await expect(techA.who.page.getByTestId("doc-current").getByTestId("doc-open")).toBeVisible();
  await expect(techA.who.page.getByTestId("doc-publish")).toHaveCount(0);
  const doc = await call<{ current_revision: { id: string } }>(techA.who.page, "GET", `/api/documents/${id}/`);
  expect(await status(techA.who.page, `/api/document-revisions/${doc.current_revision.id}/file`)).toBe(200);

  // Technician B has no work on the pump: nothing, not even through the address or the search.
  const techB = await harbour(browser, "harbour.technician-b");
  await open(techB.who.page, docsUrl(techB.projectId, `/${id}`));
  await expect(techB.who.page.getByTestId("not-available")).toBeVisible();
  expect(await status(techB.who.page, `/api/document-revisions/${doc.current_revision.id}/file`)).toBe(404);
  const found = await call<{ count: number }>(techB.who.page, "GET", `/api/projects/${techB.projectId}/documents/search/?q=zephyrine`);
  expect(found.count).toBe(0);

  // It was linked to the wrong equipment. A published document keeps at least one link, so the facility manager
  // links the right one (no technician has work on it) and removes the pump: access ends on the next request.
  await addLink(fm.who.page, "asset", "DB-01", "The document belongs to the distribution board.");
  const unlink = fm.who.page.getByTestId("doc-link-table").locator("tr[data-link-kind=asset]", { hasText: "P-01" }).getByTestId("doc-unlink");
  await unlink.getByRole("button", { name: "Remove" }).click();
  await unlink.getByRole("textbox").fill("Linked to the wrong pump.");
  await unlink.getByRole("button", { name: "Remove" }).click();
  await expect(fm.who.page.getByTestId("doc-link-table")).not.toContainText("P-01");
  expect(await status(techA.who.page, `/api/documents/${id}/`)).toBe(404);
  expect(await status(techA.who.page, `/api/document-revisions/${doc.current_revision.id}/file`)).toBe(404);
  for (const p of [fm, techA, techB]) await p.who.context.close();
});

test("warranty evidence: a withdrawn certificate asks for a review and the dates stay", async ({ browser }) => {
  // An upload, text extraction, publication and the warranty form: about 37 s here, so about 90 s on CI.
  test.setTimeout(180_000);
  const fm = await harbour(browser, "harbour.facility");
  const page = fm.who.page;
  const title = unique("P-01 warranty certificate");
  const id = await uploadThroughPage(page, fm.projectId, title, leaflet("Warranty certificate P-01", ["Valid from 1 May 2026 until 30 April 2028."]), "managers", "warranty");
  await addLink(page, "asset", "P-01");
  await publish(page);

  const pump = await assetId(page, fm.projectId, "P-01");
  await open(page, `/#/projects/${fm.projectId}/service/assets/${pump}`);
  const w = page.getByTestId("asset-warranty");
  await w.getByTestId("warranty-edit").locator("summary").click();
  const form = w.getByTestId("warranty-form");
  await form.getByLabel("Warranty from").fill("2026-05-01");
  await form.getByLabel("Warranty until").fill("2028-04-30");
  await form.getByTestId("warranty-source").selectOption({ label: `${title} · rev. 1` });
  await form.getByRole("button", { name: "Save changes" }).click();
  await expect(w.getByTestId("warranty-current")).toBeVisible();

  const doc = await findDoc(page, fm.projectId, title);
  await call(page, "POST", `/api/documents/${id}/withdraw/`, { row_version: doc.row_version, reason: "Issued for the wrong serial number." });
  await open(page, `/#/projects/${fm.projectId}/service/assets/${pump}`);
  await expect(w.getByTestId("warranty-needs-review")).toContainText("withdrawn");
  await expect(w).toContainText(/2028/);
  await fm.who.context.close();
});

test("roles without document access see no document surface", async ({ browser }) => {
  const owner = await harbour(browser, "harbour.owner");
  const warranty = await findDoc(owner.who.page, owner.projectId, "AHU-01 warranty certificate");
  const scan = await findDoc(owner.who.page, owner.projectId, "Handover inspection record (scanned)");
  for (const username of ["harbour.site-manager", "harbour.worker", "harbour.logistics", "harbour.viewer"]) {
    const { who, projectId } = await harbour(browser, username);
    expect(await status(who.page, `/api/projects/${projectId}/documents/`), username).toBe(403);
    expect(await status(who.page, `/api/projects/${projectId}/documents/search/?q=filter`), username).toBe(403);
    expect(await status(who.page, `/api/documents/${warranty.id}/`), username).toBe(403);
    expect(await status(who.page, `/api/document-revisions/${warranty.current_revision!.id}/file`), username).toBe(403);
    await open(who.page, docsUrl(projectId));
    await expect(who.page.getByTestId("doc-table")).toHaveCount(0);
    await who.context.close();
  }
  // A technician: managers' documents do not exist for them, even by address.
  const tech = await harbour(browser, "harbour.technician-a");
  for (const d of [warranty, scan]) {
    expect(await status(tech.who.page, `/api/documents/${d.id}/`)).toBe(404);
    expect(await status(tech.who.page, `/api/document-revisions/${d.current_revision!.id}/file`)).toBe(404);
  }
  await open(tech.who.page, docsUrl(tech.projectId));
  await expect(tech.who.page.getByTestId("doc-table")).not.toContainText("warranty");
  for (const p of [owner, tech]) await p.who.context.close();
});

test("the asset page: verified type, warranty and documents; Finnish labels; a phone-width screen", async ({ browser }) => {
  const { who, projectId } = await harbour(browser, "harbour.owner");
  const page = who.page;
  const ahu = await assetId(page, projectId, "AHU-01");
  await open(page, `/#/projects/${projectId}/service/assets/${ahu}`);
  await expect(page.getByTestId("asset-type")).toContainText("AHU-DEMO");
  await expect(page.getByTestId("asset-warranty").getByTestId("warranty-current")).toBeVisible();
  const docs = page.getByTestId("asset-documents");
  await expect(docs).toContainText("Air handling unit AHU-01: operation and maintenance");
  await expect(docs).toContainText("AHU-01 warranty certificate");

  await page.evaluate(() => localStorage.setItem("bim.lang", "fi"));
  await page.reload();
  await expect(page.getByTestId("asset-type").locator("h3")).toHaveText("Laitetyyppi");
  await expect(page.getByTestId("asset-warranty").locator("h3")).toHaveText("Takuu");
  await open(page, docsUrl(projectId));
  await expect(page.locator("nav.subtabs [data-view=documents]")).toHaveText("Dokumentit");
  await expect(page.getByTestId("doc-search").locator("h3")).toHaveText("Hae dokumenteista");
  await page.evaluate(() => localStorage.setItem("bim.lang", "en"));

  await page.setViewportSize({ width: 390, height: 800 });
  await page.reload();
  await expect(page.getByTestId("doc-table")).toBeVisible();
  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(overflow).toBeLessThanOrEqual(1);
  await who.context.close();
});
