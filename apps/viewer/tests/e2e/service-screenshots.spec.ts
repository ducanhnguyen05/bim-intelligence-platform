import { expect, test, type Page } from "@playwright/test";
import { mkdirSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { selectInTree } from "./helpers";
import { call, manage, open3D, signIn } from "./team";

// Pictures of the service screens (v0.6.0 CP1) on the synthetic service demo. Not part of a normal run: it needs
// SERVICE_SCREENSHOTS=<folder> and the local e2e backend, and it writes to that folder only.
const OUT = process.env.SERVICE_SCREENSHOTS;
test.skip(!OUT, "set SERVICE_SCREENSHOTS=<folder> to write the pictures");
test.use({ viewport: { width: 1440, height: 900 } });

const shot = (page: Page, name: string) => page.screenshot({ path: join(OUT!, `${name}.png`) });

test("service screenshots", async ({ browser }) => {
  test.setTimeout(240_000);
  mkdirSync(OUT!, { recursive: true });
  manage("seed_service_demo", "--remove"); // left by an earlier run on this e2e database
  const dir = mkdtempSync(join(tmpdir(), "service-demo-"));
  const file = join(dir, "accounts.txt");
  manage("seed_service_demo", "--credentials-file", file);
  const password = Object.fromEntries([...readFileSync(file, "utf8").matchAll(/^ {2}\S+\s+(service\.\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
  rmSync(dir, { recursive: true });
  const enter = async (user: string) => {
    const p = await signIn(browser, user, password[user]);
    await p.page.setViewportSize({ width: 1440, height: 900 });
    return p.page;
  };

  const m = await enter("service.manager");
  const project = (await call<{ id: string }[]>(m, "GET", "/api/projects/"))[0].id;
  const go = async (page: Page, rest: string, ready: string) => {
    await page.goto("/#/projects");
    await page.goto(`/#/projects/${project}/service${rest}`);
    await expect(page.getByTestId(ready).first()).toBeVisible();
    await page.waitForTimeout(300);
  };
  await go(m, "", "asset-table");
  await expect(m.getByTestId("service-summary")).toBeVisible();
  await shot(m, "01-manager-assets");
  await go(m, "/orders", "order-table");
  await shot(m, "02-manager-work-orders");
  await go(m, "/requests", "request-board");
  await shot(m, "03-manager-request-board");
  await m.getByTestId("col-submitted").getByRole("link").first().click();
  await m.getByText("Accept and create a corrective order").click();
  await shot(m, "04-manager-defect-to-order");
  await go(m, "/orders/review", "order-table");
  await m.getByTestId("order-table").getByRole("link").first().click();
  await expect(m.getByTestId("review-panel")).toBeVisible();
  await shot(m, "05-manager-review");
  await go(m, "/history", "record-table");
  await m.getByTestId("record-table").getByRole("link", { name: /Refasten/ }).click();
  await expect(m.getByTestId("amendments")).toBeVisible();
  await shot(m, "06-record-with-correction");
  await go(m, "", "asset-table");
  await m.getByTestId("asset-table").getByRole("link", { name: "DOOR-G01" }).click();
  await expect(m.getByTestId("asset-head")).toBeVisible();
  await shot(m, "07-manager-asset");

  await open3D(m, project);
  await selectInTree(m, "Door G-01", "IFCDOOR");
  await m.locator("#btn-fit").click();
  await expect(m.getByTestId("element-asset")).toBeVisible();
  await m.locator(".sel-title").scrollIntoViewIfNeeded();
  await m.waitForTimeout(1500);
  await shot(m, "08-manager-3d-service-tab");
  await selectInTree(m, "Window G-02", "IFCWINDOW"); // not registered by the seed
  await m.getByText("Register this element as an asset").click();
  await m.waitForTimeout(800);
  await shot(m, "09-manager-3d-register");

  const t = await enter("service.technician-a");
  await go(t, "", "my-orders");
  await shot(t, "10-technician-my-work");
  const b = await enter("service.technician-b");
  await go(b, "", "my-orders");
  await b.getByTestId("my-orders").getByRole("link", { name: /complaint/ }).first().click();
  await b.getByText("Complete and submit the work").click();
  await shot(b, "11-technician-submission");

  const o = await enter("service.owner");
  await open3D(o, project);
  await selectInTree(o, "Door G-01", "IFCDOOR");
  await expect(o.getByTestId("property-tabs").getByRole("tab", { name: /Service/ })).toContainText("1");
  await o.locator(".sel-title").scrollIntoViewIfNeeded();
  await o.waitForTimeout(800);
  await shot(o, "12-owner-all-tabs");
  const w = await enter("service.worker");
  await open3D(w, project);
  await selectInTree(w, "Door G-01", "IFCDOOR");
  await w.locator(".sel-title").scrollIntoViewIfNeeded();
  await w.waitForTimeout(800);
  await shot(w, "13-worker-no-service");
});
