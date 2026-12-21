import { expect, test, type Page } from "@playwright/test";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { call, manage, open3D, signIn } from "./team";

// Pictures of recurring maintenance and the 3D overlay switch (v0.6.0 CP2) on the synthetic Harbour Workshop demo.
// Not part of a normal run: it needs SERVICE_CP2_SCREENSHOTS=<folder> and the local e2e backend, writes to that
// folder only, and changes the demo in the e2e database (it confirms one location and approves one order).
const OUT = process.env.SERVICE_CP2_SCREENSHOTS;
test.skip(!OUT, "set SERVICE_CP2_SCREENSHOTS=<folder> to write the pictures");
test.use({ viewport: { width: 1440, height: 900 } });

const STORAGE = process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`;
const ACCOUNTS = `${STORAGE}/harbour-accounts.txt`;
const shot = (page: Page, name: string) => page.screenshot({ path: join(OUT!, `${name}.png`) });

test("service CP2 screenshots", async ({ browser }) => {
  test.setTimeout(420_000);
  mkdirSync(OUT!, { recursive: true });
  if (!existsSync(ACCOUNTS)) manage("seed_harbour_demo", "--credentials-file", ACCOUNTS);
  const password = Object.fromEntries([...readFileSync(ACCOUNTS, "utf8").matchAll(/^ {2}\S+\s+(harbour\.\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
  const enter = async (user: string) => {
    const p = await signIn(browser, user, password[user]);
    await p.page.setViewportSize({ width: 1440, height: 900 });
    return p.page;
  };
  const owner = await enter("harbour.owner");
  const project = (await call<{ id: string; name: string }[]>(owner, "GET", "/api/projects/")).find((p) => p.name === "Harbour Workshop (demo)")!.id;
  const go = async (page: Page, rest: string, ready: string) => {
    await page.goto("/#/projects");
    await page.goto(`/#/projects/${project}/service${rest}`);
    await expect(page.getByTestId(ready).first()).toBeVisible();
    await page.waitForTimeout(400);
  };
  const settle = (page: Page) => page.waitForTimeout(1500);

  // --- the owner's three layers on the same building, same camera ---
  await open3D(owner, project);
  const mode = owner.getByTestId("task-mode");
  await expect(owner.getByTestId("task-legend")).toBeVisible();
  await settle(owner);
  await shot(owner, "01-owner-construction-layer");
  await mode.selectOption("service");
  await expect(owner.getByTestId("service-legend")).toBeVisible();
  await settle(owner);
  await shot(owner, "02-owner-service-layer");
  await mode.selectOption("none");
  await expect.poll(() => owner.evaluate(() => window.__bim1.taskColors())).toEqual({});
  await settle(owner);
  await shot(owner, "03-owner-no-colours");
  await mode.selectOption("service");
  await expect(owner.getByTestId("service-legend")).toBeVisible();
  await owner.locator(".tree summary", { hasText: "IFCUNITARYEQUIPMENT" }).first().click();
  await owner.locator(".tree .node", { hasText: /AHU-01/ }).first().click();
  await expect(owner.getByTestId("element-service")).toContainText("AHU-01");
  await settle(owner);
  await shot(owner, "04-owner-service-selection");

  // --- the facility manager: due list, plans, a plan, the form ---
  const fm = await enter("harbour.facility");
  await go(fm, "/due", "due-table");
  await shot(fm, "05-manager-due-list");
  await go(fm, "/due/skipped", "due-table");
  await shot(fm, "06-manager-due-missed-dates");
  await go(fm, "/plans", "plan-table");
  await fm.locator(".svc-filters select").first().selectOption(""); // all plans, retired too
  await expect(fm.getByTestId("plan-table")).toContainText("Retired");
  await fm.waitForTimeout(400);
  await shot(fm, "07-manager-plans");
  await fm.getByTestId("plan-table").getByRole("link", { name: /Quarterly AHU service/ }).click();
  await expect(fm.getByTestId("plan-head")).toBeVisible();
  await shot(fm, "08-manager-plan");
  await go(fm, "/assets", "asset-table");
  await fm.getByTestId("asset-table").getByRole("link", { name: "DB-01" }).click();
  await fm.getByTestId("new-plan").locator("summary").click();
  const form = fm.getByTestId("new-plan-form");
  await form.getByLabel("Title").fill("Annual breaker test");
  await form.locator("select").first().selectOption("inspection");
  await form.getByLabel("Unit").selectOption("year");
  await form.getByRole("button", { name: "Check dates" }).click();
  await expect(fm.getByTestId("plan-preview").locator("li").first()).toBeVisible();
  await fm.getByTestId("new-plan").scrollIntoViewIfNeeded();
  await shot(fm, "09-manager-plan-form-preview");

  // --- a generated order: manager view, technician view, focus in 3D ---
  await go(fm, "/plans", "plan-table");
  await fm.getByTestId("plan-table").getByRole("link", { name: /Monthly emergency light test/ }).first().click();
  await fm.getByTestId("plan-order-table").getByRole("link").first().click();
  await expect(fm.getByTestId("order-head")).toBeVisible();
  await shot(fm, "10-manager-generated-order");
  const tech = await enter("harbour.technician-a");
  await go(tech, "", "my-orders");
  await shot(tech, "11-technician-my-work");
  await tech.getByTestId("my-orders").getByRole("link", { name: /Pump inspection/ }).click();
  await tech.getByRole("button", { name: "Show in 3D" }).click();
  await expect(tech.getByTestId("xray-note")).toBeVisible({ timeout: 45_000 });
  await settle(tech);
  await shot(tech, "12-technician-focus-3d");
  await tech.getByTestId("task-mode").selectOption("service");
  await tech.getByTestId("xray-note").getByRole("button", { name: "Show normally" }).click();
  await tech.evaluate(() => window.__bim1.selectElement(null));
  await tech.evaluate(() => window.__bim1.engine!.fit());
  await expect(tech.getByTestId("service-legend")).toBeVisible();
  await settle(tech);
  await shot(tech, "13-technician-own-overlay");

  // --- approved completion: the filter plan moved on from the work's date ---
  await go(fm, "/plans", "plan-table");
  await fm.getByTestId("plan-table").getByRole("link", { name: /Filter change/ }).click();
  await expect(fm.getByTestId("plan-head")).toBeVisible();
  await shot(fm, "14-manager-completion-plan-moved");

  // --- location: SD-02 back but held; confirmed by the facility manager; EL-02 waits for an identity review ---
  await go(fm, "/assets", "asset-table");
  await fm.getByTestId("asset-table").getByRole("link", { name: "EL-02" }).click();
  await expect(fm.getByTestId("asset-location")).toBeVisible();
  await shot(fm, "15-manager-identity-review-first");
  await go(fm, "/assets", "asset-table");
  await fm.getByTestId("asset-table").getByRole("link", { name: "SD-02" }).click();
  await expect(fm.getByTestId("asset-location")).toBeVisible();
  await fm.getByTestId("confirm-location").getByRole("button", { name: "Confirm location" }).click();
  await fm.getByTestId("confirm-location").getByRole("textbox").fill("Checked on site: same detector in the store ceiling.");
  await fm.getByTestId("asset-head").scrollIntoViewIfNeeded();
  await shot(fm, "16-manager-held-location-confirm");
  await fm.getByTestId("confirm-location").getByRole("button", { name: "Confirm location" }).click();
  await expect(fm.getByTestId("asset-location")).toHaveCount(0);
  await fm.getByTestId("asset-events").locator("summary").click();
  await fm.getByTestId("asset-events").scrollIntoViewIfNeeded();
  await shot(fm, "17-manager-location-confirmed");

  // --- the construction worker: no Service anywhere ---
  const worker = await enter("harbour.worker");
  await open3D(worker, project);
  await expect(worker.getByTestId("task-legend")).toBeVisible();
  await settle(worker);
  await shot(worker, "18-worker-construction-only");

  // --- Finnish ---
  await fm.evaluate(() => localStorage.setItem("bim.lang", "fi"));
  await fm.reload();
  await go(fm, "/due", "due-table");
  await shot(fm, "19-manager-due-list-fi");
  await fm.evaluate(() => localStorage.setItem("bim.lang", "en"));
});
