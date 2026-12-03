// Tests for the privacy test: they prove its two detectors actually fire on a deliberate leak.
// Without these, "no foreign requests observed" could also mean "the detector never sees anything".
import { expect, test } from "@playwright/test";

type CspWindow = Window & { __csp: string[] };

test.describe("privacy test detectors", () => {
  test("request interception records a foreign request (CSP bypassed on purpose)", async ({ browser, baseURL }) => {
    const ctx = await browser.newContext({ bypassCSP: true });
    const page = await ctx.newPage();
    const foreign: string[] = [];
    await page.route("**/*", (route) => {
      const url = route.request().url();
      if (url.startsWith(new URL(baseURL!).origin)) return route.continue();
      foreign.push(url);
      return route.abort("blockedbyclient");
    });
    await page.goto("/");
    await page.evaluate(() => fetch("https://example.com/leak", { method: "POST", body: "x" }).catch(() => undefined));
    expect(foreign).toEqual(["https://example.com/leak"]);
    await ctx.close();
  });

  test("CSP violation listener records a blocked attempt", async ({ page }) => {
    await page.addInitScript(() => {
      (window as unknown as CspWindow).__csp = [];
      document.addEventListener("securitypolicyviolation", (e) => (window as unknown as CspWindow).__csp.push(e.blockedURI));
    });
    await page.goto("/");
    await page.evaluate(() => fetch("https://example.com/leak").catch(() => undefined));
    await expect.poll(() => page.evaluate(() => (window as unknown as CspWindow).__csp)).toEqual(["https://example.com/leak"]);
  });
});
