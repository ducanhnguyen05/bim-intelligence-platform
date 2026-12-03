import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { byName } from "./helpers";
import { addMember, call, person, project } from "./team";

// The Excel import through the Logistics workspace: template download, upload → preview (nothing applied yet),
// confirmation → applied; the same file again is refused; a workbook with errors is rejected with located errors.
// Workbooks are generated with the backend's openpyxl, so this needs the local backend's Python.
test.skip(!!process.env.E2E_BASE_URL, "builds workbooks with the local backend's Python");

const backend = fileURLToPath(new URL("../../../../backend/", import.meta.url));
const python = process.env.PYTHON ?? (existsSync(`${backend}.venv/bin/python`) ? `${backend}.venv/bin/python` : "python");

/** Writes a workbook with the template's sheets. `bad` adds a negative quantity (an error located at row 2). */
function workbook(path: string, codes: [string, string][], bad = false) {
  const script = `
import sys, json, datetime
from openpyxl import Workbook
path, codes, bad = sys.argv[1], json.loads(sys.argv[2]), sys.argv[3] == "1"
wb = Workbook(); ws = wb.active; ws.title = "Materials"
ws.append(["ProductCode", "MaterialName", "Unit", "Category"])
for code, name in codes: ws.append([code, name, "pcs", "E2E"])
ws = wb.create_sheet("OpeningStock"); ws.append(["ProductCode", "Quantity"])
ws.append([codes[0][0], -5 if bad else 12])
ws = wb.create_sheet("Deliveries")
ws.append(["DeliveryReference", "Supplier", "ProductCode", "OrderedQuantity", "ExpectedArrival", "UnitPrice"])
ws.append(["E2E-" + codes[0][0], "E2E Supplier", codes[1][0], 8, datetime.date.today() + datetime.timedelta(days=5), 2.5])
wb.save(path)
`;
  execFileSync(python, ["-I", "-c", script, path, JSON.stringify(codes), bad ? "1" : "0"]);
}

test("Logistics imports a catalog, opening stock and a delivery from Excel: preview, confirm, duplicate refused", async ({ browser }) => {
  test.setTimeout(180_000);
  const owner = await person(browser, "owner");
  const lena = await person(browser, "lena");
  const maria = await person(browser, "maria");
  const { projectId, versionId } = await project(owner, "Import site");
  await addMember(owner, projectId, lena, "logistics");
  await addMember(owner, projectId, maria, "manager");
  const l = lena.page;
  const dir = mkdtempSync(join(tmpdir(), "bim-e2e-import-"));
  const tag = Date.now().toString(36).toUpperCase();
  const codes: [string, string][] = [[`E2E-BOLT-${tag}`, "Anchor bolt"], [`E2E-PLATE-${tag}`, "Base plate"]];
  const good = join(dir, "catalog.xlsx");
  workbook(good, codes);

  await l.goto(`/#/projects/${projectId}/logistics/import`);
  // The template is served as a download.
  const [download] = await Promise.all([l.waitForEvent("download"), l.getByTestId("import-template").click()]);
  expect(download.suggestedFilename()).toBe("logistics-import-template.xlsx");

  // Upload → preview: nothing is applied yet.
  await l.getByTestId("import-file").setInputFiles(good);
  await expect(l.getByTestId("import-status")).toHaveAttribute("data-status", "preview");
  await expect(l.getByTestId("import-materials")).toContainText(codes[0][0]);
  await expect(l.getByTestId("import-materials")).toContainText("Create");
  await expect(l.getByTestId("import-opening")).toContainText("12");
  await expect(l.getByTestId("import-deliveries")).toContainText("E2E Supplier (new)");
  await expect(l.getByTestId("import-errors-count")).toContainText("0");
  const before = await call<{ count: number }>(l, "GET", `/api/projects/${projectId}/materials/?q=${codes[0][0]}`);
  expect(before.count).toBe(0);
  if (process.env.SCREENSHOTS) await l.screenshot({ path: fileURLToPath(new URL("../../../../docs/screenshots/18-logistics-import-preview.png", import.meta.url)) });

  // Confirm: applied all at once.
  await l.getByTestId("import-confirm").click();
  await expect(l.getByTestId("import-status")).toHaveAttribute("data-status", "applied");
  await l.goto(`/#/projects/${projectId}/logistics/materials`);
  const bolt = l.getByTestId("material-table").locator(`tr[data-code="${codes[0][0]}"]`);
  await expect(bolt).toContainText("12"); // opening stock on hand
  const plate = l.getByTestId("material-table").locator(`tr[data-code="${codes[1][0]}"]`);
  await expect(plate).toContainText("8"); // incoming, not stock
  await l.goto(`/#/projects/${projectId}/logistics/deliveries`);
  await expect(l.getByTestId("delivery-table")).toContainText(`E2E-${codes[0][0]}`);

  // A delivery entered in the app: new supplier, one line; a partial receipt, then the rest closed.
  await l.getByTestId("new-delivery").locator("summary").click();
  const nd = l.getByTestId("new-delivery");
  await nd.getByLabel("New supplier").fill("E2E Hardware");
  await nd.getByLabel("Delivery reference").fill(`PO-${tag}`);
  await nd.getByLabel("Product code").fill(codes[0][0]);
  await nd.getByLabel("Ordered quantity").fill("5");
  await nd.getByLabel("Expected date").fill(new Date(Date.now() + 7 * 86_400_000).toISOString().slice(0, 10));
  await nd.getByRole("button", { name: "Create delivery" }).click();
  const dl = l.getByTestId("delivery-lines").locator(`[data-code="${codes[0][0]}"]`);
  await expect(dl.locator(".line-status")).toHaveText("Expected");
  await dl.locator('[data-action="receive"]').click();
  await dl.getByLabel("Quantity").fill("3");
  await dl.getByRole("button", { name: "Record receipt" }).click();
  await expect(l.getByTestId("delivery-lines").locator(`[data-code="${codes[0][0]}"] .line-status`)).toHaveText("Partly received");
  await expect(l.getByTestId("delivery-lines").getByTestId("line-figures")).toContainText("received 3 pcs · remaining 2 pcs");
  await l.getByTestId("delivery-lines").getByRole("button", { name: "Close remainder…" }).click();
  await l.getByTestId("delivery-lines").getByLabel("Reason").fill("Supplier cancelled the rest");
  await l.getByTestId("delivery-lines").getByRole("button", { name: "Close line" }).click();
  await expect(l.getByTestId("delivery-lines").locator(".line-status")).toHaveText("Closed");
  const boltNow = await call<{ results: { on_hand: string; incoming: string }[] }>(l, "GET", `/api/projects/${projectId}/materials/?q=${codes[0][0]}`);
  expect(boltNow.results[0]).toMatchObject({ on_hand: "15", incoming: "0" }); // 12 opening + 3 received; nothing incoming

  // The same file again is refused; the history lists the applied import.
  await l.goto(`/#/projects/${projectId}/logistics/import`);
  await l.getByTestId("import-file").setInputFiles(good);
  await expect(l.getByTestId("import-error")).toContainText(/already/i);
  await expect(l.getByTestId("import-history")).toContainText("Applied");

  // A workbook with an error: rejected, the error located by sheet, row and column, nothing to confirm.
  const bad = join(dir, "bad.xlsx");
  workbook(bad, [[`E2E-NUT-${tag}`, "Nut"], [`E2E-WASHER-${tag}`, "Washer"]], true);
  await l.getByTestId("import-file").setInputFiles(bad);
  await expect(l.getByTestId("import-status")).toHaveAttribute("data-status", "rejected");
  const errors = l.getByTestId("import-errors");
  await expect(errors).toContainText("OpeningStock");
  await expect(errors).toContainText("Quantity");
  await expect(l.getByTestId("import-confirm")).toHaveCount(0);

  // A manager has no Logistics tab, and the import endpoints refuse them (before reading any upload).
  await maria.page.goto(`/#/projects/${projectId}`);
  await expect(maria.page.locator(".page-head .workspace-tabs a")).toHaveText(["Overview", "3D model", "Tasks", "Members"]);
  const refused = await maria.page.request.get(`/api/projects/${projectId}/imports/`);
  expect(refused.status()).toBe(403);

  // The manager's Materials section on a new task: "No materials needed", then a requirement from the imported
  // catalog (which clears the flag and waits for Logistics' review).
  const t = await call<{ id: string }>(maria.page, "POST", `/api/projects/${projectId}/tasks/`, {
    version_id: versionId,
    global_id: byName("Wall North").globalId,
    title: "Fix base plates",
  });
  const mp = maria.page;
  await mp.goto(`/#/projects/${projectId}/tasks/${t.id}`);
  const section = mp.getByTestId("task-materials");
  await expect(section.getByTestId("readiness")).toHaveText(/Materials not defined/);
  await section.getByTestId("no-materials").check();
  await expect(mp.getByTestId("task-materials").getByTestId("readiness")).toHaveText(/No materials needed/);
  await expect(mp.locator(`tr[data-task-id="${t.id}"]`).getByTestId("readiness")).toHaveText(/No materials needed/);
  await mp.getByTestId("add-requirement").locator("summary").click();
  await mp.getByTestId("add-requirement").getByLabel("Material").fill(codes[1][0]);
  await expect(mp.getByTestId("add-requirement").locator("p.muted")).toContainText("8 pcs on order");
  await mp.getByTestId("add-requirement").getByLabel("Quantity").fill("2");
  await mp.getByTestId("add-requirement").getByRole("button", { name: "Add material" }).click();
  await expect(mp.getByTestId("task-materials").getByTestId("readiness")).toHaveText(/Materials awaiting review/);
  await expect(mp.getByTestId("task-materials").getByTestId("estimate")).toContainText("Estimate (if approved): expected by");

  for (const p of [owner, lena, maria]) await p.context.close();
});
