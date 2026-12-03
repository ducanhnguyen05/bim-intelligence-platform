/** Multi-user helpers for the construction-management tests: users, projects and models set up over the API. */
import { expect, type Browser, type BrowserContext, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { FIXTURE, openApp } from "./helpers";

export const PASSWORD = "e2e-long-passphrase-123";
export const unique = (prefix: string) => `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;

export interface Person {
  context: BrowserContext;
  page: Page;
  username: string;
  id: number;
}

/** A new account signed in, in its own browser context (its own cookies). */
export async function person(browser: Browser, prefix: string): Promise<Person> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await openApp(page);
  const username = unique(prefix);
  const me = await call<{ id: number }>(page, "POST", "/api/auth/register", { username, password: PASSWORD });
  await page.reload(); // the app reads the session at start-up
  await page.waitForFunction(() => window.__bim1?.ready);
  await expect(page.locator("#btn-account")).toHaveText("Projects");
  return { context, page, username, id: me.id };
}

/** A JSON API call with the context's session and CSRF token. */
export async function call<T = unknown>(page: Page, method: string, path: string, body?: unknown, raw?: { data: Buffer; name: string }): Promise<T> {
  if (!(await page.context().cookies()).some((c) => c.name === "csrftoken")) await page.request.get("/api/auth/csrf");
  const token = (await page.context().cookies()).find((c) => c.name === "csrftoken")?.value ?? "";
  // Browsers send Origin with every POST; over HTTPS, Django's CSRF check requires it (or a Referer).
  const headers: Record<string, string> = { "X-CSRFToken": token, Origin: new URL(page.url()).origin };
  const r = await page.request.fetch(path, {
    method,
    headers: raw ? { ...headers, "Content-Type": "application/octet-stream", "X-File-Name": raw.name } : headers,
    data: raw ? raw.data : body,
  });
  const text = await r.text();
  expect(r.ok(), `${method} ${path} → ${r.status()} ${text}`).toBeTruthy();
  return (text ? JSON.parse(text) : undefined) as T;
}

export async function uploadVersion(page: Page, modelId: string, data: Buffer, name = "house.ifc"): Promise<string> {
  const v = await call<{ id: string }>(page, "POST", `/api/models/${modelId}/versions/`, undefined, { data, name });
  await expect
    .poll(async () => (await call<{ status: string }>(page, "GET", `/api/versions/${v.id}/`)).status, { timeout: 60_000 })
    .toMatch(/^ready/);
  return v.id;
}

export const DEMO = readFileSync(FIXTURE);

/** A project with one model and the demo house as version 1, owned by `owner`. */
export async function project(owner: Person, name = "Site A") {
  const p = await call<{ id: string }>(owner.page, "POST", "/api/projects/", { name });
  const m = await call<{ id: string }>(owner.page, "POST", `/api/projects/${p.id}/models/`, { name: "Architecture" });
  const versionId = await uploadVersion(owner.page, m.id, DEMO);
  return { projectId: p.id, modelId: m.id, versionId };
}

export async function addMember(owner: Person, projectId: string, who: Person, role: string) {
  await call(owner.page, "POST", `/api/projects/${projectId}/members/`, { username: who.username, role });
}

/** Opens the project's 3D tab and waits until the model and its task layer are ready. */
export async function open3D(page: Page, projectId: string) {
  await page.goto(`/#/projects/${projectId}/model`);
  await page.waitForFunction(() => window.__bim1?.ready);
  await page.waitForFunction(
    (id) => window.__bim1.lastLoad && window.__bim1.source().kind === "saved" && window.__bim1.workspace().projectId === id,
    projectId,
    { timeout: 45_000 },
  );
}

export const taskColors = (page: Page) => page.evaluate(() => window.__bim1.taskColors());

/** Centre of the 3D view (an element of the demo house in the default camera). */
export async function viewCentre(page: Page) {
  const box = (await page.locator("#viewport").boundingBox())!;
  return { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) };
}

/** An existing account signed in, in its own browser context. */
export async function signIn(browser: Browser, username: string, password: string): Promise<Person> {
  const context = await browser.newContext();
  const page = await context.newPage();
  await openApp(page);
  const me = await call<{ id: number }>(page, "POST", "/api/auth/login", { username, password });
  await page.reload();
  await page.waitForFunction(() => window.__bim1?.ready);
  await expect(page.locator("#btn-account")).toHaveText("Projects");
  return { context, page, username, id: me.id };
}

/**
 * Runs a management command against the e2e backend's database (local backend only, as started by
 * backend/scripts/e2e-server.sh): the same Python and environment fallbacks as that script.
 */
export function manage(...args: string[]): string {
  const backend = fileURLToPath(new URL("../../../../backend/", import.meta.url));
  const env = {
    ...process.env,
    BIM_ENV: "test",
    ALLOW_DEMO_DATA: "true",
    POSTGRES_DB: process.env.E2E_POSTGRES_DB ?? "bim_platform_e2e",
    STORAGE_ROOT: process.env.E2E_STORAGE_ROOT ?? `${process.env.TMPDIR ?? "/tmp"}/bim-platform-e2e-storage`,
  };
  const venv = `${backend}.venv/bin/python`;
  const python = process.env.PYTHON ?? (existsSync(venv) ? venv : "python");
  return execFileSync(python, ["manage.py", ...args], { cwd: backend, env, encoding: "utf8" });
}

/** Seeds the synthetic Riverside Clinic demo (`manage.py seed_demo`) and returns username → password. */
export function seedDemo(): Record<string, string> {
  let out = manage("seed_demo");
  if (!out.includes("  ROLE")) out = manage("seed_demo", "--reset-passwords"); // seeded by an earlier spec
  return Object.fromEntries([...out.matchAll(/^ {2}(?:owner|manager|logistics|worker)\s+(\S+)\s+(\S+)/gm)].map((m) => [m[1], m[2]]));
}
