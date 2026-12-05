import { expect, test, type Page } from "@playwright/test";
import { existsSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { call, manage, open3D, seedDemo, signIn, type Person } from "./team";

// Assistant proposals (v0.5.0 CP3), the CP3.1 rows per requested change and drafts, and the collapsible panels, with
// the scripted test provider (AI_PROVIDER=fake in e2e-server.sh; its extraction patterns take quoted task titles).
// Every outcome is checked against the API, not only on the page: nothing changes until Confirm, and the card then
// shows what the server committed.
//
// The demo is shared with the other specs of the run (one database), so this spec only changes tasks and materials
// they do not check (ceiling light G-02, washbasin G-01, window 1-01, WIN-1200), and puts back what it changed.
test.skip(!!process.env.E2E_BASE_URL, "seeds the demo and sets the assistant policy through the local backend");

const PROJECT = "Riverside Clinic (demo)";
// SCREENSHOTS=1: the two CP3 documentation screenshots the real-model demo could not produce (docs/screenshots,
// "-scripted": the scripted test provider, labelled "not AI" in the panel).
const OUT = fileURLToPath(new URL("../../../../docs/screenshots/", import.meta.url));
async function shot(page: Page, name: string) {
  // Evidence of an earlier checkpoint is never overwritten by a later run.
  if (!process.env.SCREENSHOTS || existsSync(`${OUT}${name}.png`)) return;
  await page.waitForTimeout(500);
  await page.screenshot({ path: `${OUT}${name}.png` });
}
const panel = (page: Page) => page.getByTestId("assistant-panel");
const lastTurn = (page: Page) => panel(page).getByTestId("ai-turn").last();
const camera = (page: Page) => page.evaluate(async () => (await window.__bim1.engine!.captureView()).camera);

interface TaskRow {
  id: string;
  title: string;
  status: string;
  priority: string;
  row_version: number;
}

let demo: Record<string, string>;
let projectId: string;

test.beforeAll(() => {
  demo = seedDemo();
  manage("ai_policy", "--project", PROJECT, "--mode", "local");
});

test.afterAll(async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const pending = await call<{ proposals: { id: string }[] }>(m.page, "GET", `/api/projects/${projectId}/assistant/proposals/`);
  for (const p of pending.proposals) await call(m.page, "POST", `/api/assistant/proposals/${p.id}/reject/`, {});
  for (const [title, priority] of [["Mount ceiling light G-02", "normal"], ["Install washbasin G-01", "low"]]) {
    const t = await task(m.page, title);
    if (t.priority !== priority) await call(m.page, "PATCH", `/api/tasks/${t.id}/`, { row_version: t.row_version, priority });
  }
  await m.context.close();
});

async function enter(p: Person) {
  const projects = await call<{ id: string; name: string }[]>(p.page, "GET", "/api/projects/");
  projectId = projects.find((x) => x.name === PROJECT)!.id;
  await open3D(p.page, projectId);
  await expect(p.page.locator("#btn-assistant")).toBeVisible();
}

async function openPanel(page: Page) {
  if (await panel(page).isHidden()) await page.locator("#btn-assistant").click();
  await expect(panel(page)).toBeVisible();
}

async function ask(page: Page, question: string) {
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/") && r.request().method() === "POST");
  await panel(page).getByTestId("ai-input").fill(question);
  await panel(page).getByTestId("ai-send").click();
  const r = await response;
  expect(r.ok(), `ask → ${r.status()}`).toBeTruthy();
  await expect(lastTurn(page).getByTestId("ai-answer")).toBeVisible();
  return (await r.json()) as { status: string; proposals: { id: string; kind: string }[] };
}

async function task(page: Page, title: string): Promise<TaskRow> {
  const all = await call<{ results: TaskRow[] }>(page, "GET", `/api/projects/${projectId}/tasks/?page_size=200`);
  return all.results.find((x) => x.title === title)!;
}

const width = (page: Page) => page.locator("#viewport").evaluate((e) => e.getBoundingClientRect().width);
const canvasWidth = (page: Page) => page.locator("#viewport canvas").first().evaluate((c) => c.getBoundingClientRect().width);

test("panels collapse independently; the 3D view resizes without reloading the model", async ({ browser }) => {
  test.setTimeout(180_000);
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  await enter(m);
  const loads = await page.evaluate(() => window.__bim1.lastLoad);
  const side = page.getByTestId("side-panel");
  await expect(side).toBeVisible();
  const withProps = await width(page);
  const cam = await camera(page);
  await page.evaluate(() => window.__bim1.selectElement(null));

  // Opening the assistant collapses the properties column.
  await openPanel(page);
  await expect(side).toBeHidden();
  await expect(page.getByTestId("btn-props")).toHaveAttribute("aria-expanded", "false");
  // Properties again, with the assistant open.
  await page.getByTestId("btn-props").click();
  await expect(side).toBeVisible();
  await expect(panel(page)).toBeVisible();
  const both = await width(page);
  expect(both).toBeLessThan(withProps);
  // Both closed: the 3D view takes the whole width, and its canvas follows.
  await page.getByTestId("btn-props-hide").click();
  await panel(page).getByTestId("ai-collapse").click();
  await expect(side).toBeHidden();
  await expect(panel(page)).toBeHidden();
  const full = await width(page);
  expect(full).toBeGreaterThan(withProps);
  await expect.poll(() => canvasWidth(page)).toBeGreaterThan(withProps - 1);
  // The model was not reloaded and the camera did not move.
  expect(await page.evaluate(() => window.__bim1.lastLoad)).toEqual(loads);
  expect(await camera(page)).toEqual(cam);

  // Hiding the assistant keeps the conversation and the typed question.
  await openPanel(page);
  await ask(page, "Which tasks are overdue?");
  await expect(lastTurn(page).getByTestId("ai-prepared")).toHaveCount(0); // a question, not a change request
  await expect(panel(page).locator(".ai-suggestions .chip-btn")).toHaveCount(0); // starters only while empty
  await panel(page).getByTestId("ai-input").fill("half-typed question");
  await panel(page).getByTestId("ai-collapse").click();
  await page.locator("#btn-assistant").click();
  await expect(panel(page).getByTestId("ai-turn")).toHaveCount(1);
  await expect(panel(page).getByTestId("ai-input")).toHaveValue("half-typed question");
  // Closing the assistant brings back the properties it collapsed (the user hid them before: they stay hidden).
  await panel(page).getByTestId("ai-collapse").click();
  await expect(side).toBeHidden();
  await page.getByTestId("btn-props").click();
  await openPanel(page);
  await expect(side).toBeHidden();
  await panel(page).getByTestId("ai-collapse").click();
  await expect(side).toBeVisible();
  await m.context.close();
});

test("manager: two proposals, confirm one (once), reject the other, stale and recovered proposals", async ({ browser }) => {
  test.setTimeout(240_000);
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  await enter(m);
  await openPanel(page);
  const light = await task(page, "Mount ceiling light G-02");
  const basin = await task(page, "Install washbasin G-01");
  // A read-only answer with reference cards first (CP3.1: answers to change requests are composed by the server and
  // carry no reference cards; the proposal cards show the server's values).
  await ask(page, "Which tasks are overdue?");
  const readTurn = panel(page).getByTestId("ai-turn").first();
  await expect(readTurn.locator(".ai-cards")).toBeVisible();

  const a = await ask(page, 'Change the priority of "Mount ceiling light G-02" and "Install washbasin G-01" to high');
  expect(a.proposals.map((p) => p.kind)).toEqual(["update_task", "update_task"]);
  const cards = lastTurn(page).getByTestId("ai-proposal");
  await expect(cards).toHaveCount(2);
  await expect(lastTurn(page).getByTestId("ai-prepared")).toHaveText("Prepared in this answer: 2 proposal(s), shown above. Nothing changes until you confirm a card.");
  await shot(page, "42-cp3-multiple-proposals-scripted");
  await expect(cards.first()).toContainText("Change task");
  await expect(cards.first()).toContainText("Mount ceiling light G-02");
  await expect(cards.first()).toContainText("normal → high");
  await expect(cards.first()).toContainText(/Expires in 1[45]:\d\d/);
  await expect(cards.first()).toHaveAttribute("data-state", "pending");
  // Nothing changed yet.
  expect((await task(page, "Mount ceiling light G-02")).row_version).toBe(light.row_version);

  // Confirm, clicked twice quickly: one request, one change, the committed result on the card.
  let confirms = 0;
  page.on("request", (r) => {
    if (r.url().includes("/confirm/")) confirms++;
  });
  const confirmed = page.waitForResponse((r) => r.url().includes("/confirm/"));
  await cards.first().getByTestId("ai-proposal-confirm").dblclick();
  expect((await confirmed).status()).toBe(200);
  await expect(cards.first()).toHaveAttribute("data-state", "confirmed");
  await expect(cards.first().getByTestId("ai-proposal-result")).toContainText("Saved: Mount ceiling light G-02 · Not started · priority high");
  expect(confirms).toBe(1);
  const after = await task(page, "Mount ceiling light G-02");
  expect([after.priority, after.row_version]).toEqual(["high", light.row_version + 1]);
  // The history names the assistant; the actor is the manager.
  const detail = await call<{ history: { actor: string; via_assistant: boolean }[] }>(page, "GET", `/api/tasks/${light.id}/`);
  expect(detail.history.some((e) => e.via_assistant && e.actor === "demo.manager")).toBeTruthy();
  // Older reference cards are marked as read before the change.
  await expect(readTurn.locator(".ai-cards")).toContainText("Read before a change you confirmed");

  // Reject the second: nothing changes.
  await cards.nth(1).getByTestId("ai-proposal-reject").click();
  await expect(cards.nth(1)).toHaveAttribute("data-state", "rejected");
  expect((await task(page, "Install washbasin G-01")).row_version).toBe(basin.row_version);

  // Stale: the task changes natively after the proposal; Confirm is refused and nothing is applied.
  await ask(page, 'Change the priority of "Install washbasin G-01" to high');
  const stale = lastTurn(page).getByTestId("ai-proposal");
  const fresh = await task(page, "Install washbasin G-01");
  await call(page, "PATCH", `/api/tasks/${fresh.id}/`, { row_version: fresh.row_version, title: "Install washbasin G-01", instructions: "Check the bracket height." });
  await stale.getByTestId("ai-proposal-confirm").click();
  await expect(stale).toHaveAttribute("data-state", "stale");
  await expect(stale.getByTestId("ai-proposal-message")).toContainText("nothing was changed");
  expect((await task(page, "Install washbasin G-01")).priority).toBe("low");

  // Recovery: a proposal survives a reload, in its own section, with the time it has left; confirming it works.
  await ask(page, 'Change the priority of "Install washbasin G-01" to normal');
  await page.reload();
  await page.waitForFunction(() => window.__bim1?.ready);
  await enter(m);
  await openPanel(page);
  const pending = panel(page).getByTestId("ai-pending");
  await expect(pending).toContainText("Waiting for your confirmation (1)");
  await expect(pending.getByTestId("ai-proposal")).toContainText("low → normal");
  await expect(pending.getByTestId("ai-proposal")).toContainText(/Expires in 1[0-4]:\d\d/);
  await pending.getByTestId("ai-proposal-confirm").click();
  await expect(pending.getByTestId("ai-proposal")).toHaveAttribute("data-state", "confirmed");
  expect((await task(page, "Install washbasin G-01")).priority).toBe("normal");

  // Signing out clears everything the panel showed.
  await ask(page, 'Change the priority of "Install washbasin G-01" to low');
  await page.locator("#btn-account").click();
  await page.getByRole("button", { name: "Sign out" }).click();
  await expect(page.locator("#btn-account")).toHaveText("Sign in");
  await expect(page.getByTestId("ai-proposal")).toHaveCount(0);
  await m.context.close();
});

test("a card whose time runs out stops offering Confirm", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  // The pending list says 2 seconds are left (the server's figure, which the countdown uses).
  await page.route("**/assistant/proposals/", async (route) => {
    const r = await route.fetch();
    const body = (await r.json()) as { proposals: { seconds_left: number }[] };
    body.proposals.forEach((p) => (p.seconds_left = 2));
    await route.fulfill({ response: r, json: body });
  });
  await enter(m);
  await openPanel(page);
  await ask(page, 'Change the priority of "Mount ceiling light G-02" to low');
  await page.reload();
  await page.waitForFunction(() => window.__bim1?.ready);
  await enter(m);
  await openPanel(page);
  const card = panel(page).getByTestId("ai-pending").getByTestId("ai-proposal").first();
  await expect(card).toHaveAttribute("data-state", "expired", { timeout: 10_000 });
  await expect(card.getByTestId("ai-proposal-confirm")).toHaveCount(0);
  await expect(card).toContainText("expired");
  await m.context.close();
});

test("worker in Finnish: a status change with the worker's comment", async ({ browser }) => {
  const w = await signIn(browser, "demo.installer", demo["demo.installer"]);
  const page = w.page;
  await page.getByTestId("lang-switch").selectOption("fi");
  await enter(w);
  await openPanel(page);
  await expect(panel(page)).toContainText("mikään ei muutu ennen kuin painat sen kortissa Vahvista");
  const window = await task(page, "Install window 1-01");
  await ask(page, 'Mark "Install window 1-01" as blocked because the frame is missing');
  const card = lastTurn(page).getByTestId("ai-proposal");
  await expect(card).toContainText("Tehtävän muutos");
  await expect(card).toContainText("Käynnissä → Estetty");
  await expect(card).toContainText("the frame is missing"); // the worker's own words, untranslated
  await expect(card).toContainText("Odottaa vahvistustasi");
  await expect(lastTurn(page).getByTestId("ai-prepared")).toContainText("Tässä vastauksessa valmisteltu: 1 ehdotus");
  await shot(page, "47-cp3-finnish-proposal-scripted");
  await card.getByRole("button", { name: "Vahvista" }).click();
  await expect(card).toHaveAttribute("data-state", "confirmed");
  await expect(card.getByTestId("ai-proposal-result")).toContainText("Tallennettu: Install window 1-01 · Estetty");
  const blocked = await task(page, "Install window 1-01");
  expect([blocked.status, blocked.row_version]).toEqual(["blocked", window.row_version + 1]);
  await call(page, "POST", `/api/tasks/${blocked.id}/status/`, { row_version: blocked.row_version, status: "in_progress" });
  await page.getByTestId("lang-switch").selectOption("en");
  await w.context.close();
});

test("logistics: a reservation previews stock and confirms through the ledger", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const l = await signIn(browser, "demo.logistics", demo["demo.logistics"]);
  await enter(m);
  // An approved requirement with stock available (the demo has none): one window on the washbasin task, a task no
  // other spec reads. Cancelled at the end, which releases the reservation.
  const basin = await task(m.page, "Install washbasin G-01");
  const materials = await call<{ results: { id: string; code: string }[] }>(m.page, "GET", `/api/projects/${projectId}/materials/?page_size=200`);
  const win = materials.results.find((x) => x.code === "WIN-1200")!;
  type Reqs = { requirements: { id: string; row_version: number; status: string; material: { code: string } }[] };
  const ofBasin = async () =>
    (await call<Reqs>(m.page, "GET", `/api/tasks/${basin.id}/materials/`)).requirements.find((r) => r.material.code === "WIN-1200")!;
  await call<Reqs>(m.page, "POST", `/api/tasks/${basin.id}/materials/`, { material_id: win.id, quantity: "1" });
  try {
    const req = await ofBasin();
    await call(l.page, "POST", `/api/requirements/${req.id}/review/`, { row_version: req.row_version, decision: "approve" });
    const page = l.page;
    await enter(l);
    await openPanel(page);
    await ask(page, 'Reserve 1 WIN-1200 for "Install washbasin G-01"');
    const card = lastTurn(page).getByTestId("ai-proposal");
    await expect(card).toContainText("Reserve material");
    await expect(card).toContainText("WIN-1200 · Window 1200 x 1200, triple glazed");
    await expect(card).toContainText("1 pcs");
    await expect(card).toContainText("stock, versions and permissions are checked again");
    const onHand = (await card.locator("dt", { hasText: "On hand" }).locator("xpath=following-sibling::dd[1]").textContent())!;
    const [before, afterOnHand] = onHand.replace(" pcs", "").split(" → ");
    expect(afterOnHand).toBe(before); // a reservation never changes on-hand stock
    await card.getByTestId("ai-proposal-confirm").click();
    await expect(card).toHaveAttribute("data-state", "confirmed");
    await expect(card.getByTestId("ai-proposal-result")).toContainText(`Reserved 1 pcs. Stock now: on hand ${before}`);
  } finally {
    const req = await ofBasin();
    await call(m.page, "POST", `/api/requirements/${req.id}/cancel/`, { row_version: req.row_version });
  }
  await m.context.close();
  await l.context.close();
});

test("a disabled assistant or a changed role refuses confirmation; nothing is changed", async ({ browser }) => {
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const o = await signIn(browser, "demo.owner", demo["demo.owner"]);
  const page = m.page;
  await enter(m);
  await openPanel(page);
  await ask(page, 'Change the priority of "Install window 1-01" to low');
  const card = lastTurn(page).getByTestId("ai-proposal");
  manage("ai_policy", "--project", PROJECT, "--mode", "disabled");
  try {
    await card.getByTestId("ai-proposal-confirm").click();
    await expect(card.getByTestId("ai-proposal-message")).toContainText("disabled for this project");
    await expect(card).toHaveAttribute("data-state", "pending"); // still pending: it can be rejected
  } finally {
    manage("ai_policy", "--project", PROJECT, "--mode", "local");
  }
  const me = await call<{ id: number }>(page, "GET", "/api/auth/me");
  await call(o.page, "PATCH", `/api/projects/${projectId}/members/${me.id}/`, { role: "logistics" });
  try {
    const refused = page.waitForResponse((r) => r.url().includes("/confirm/"));
    await card.getByTestId("ai-proposal-confirm").click();
    expect((await refused).status()).toBe(403);
    // The workspace re-checks the role and the panel drops everything it showed for the old role.
    await expect(panel(page).getByTestId("ai-proposal")).toHaveCount(0);
    expect((await task(o.page, "Install window 1-01")).priority).toBe("high");
  } finally {
    await call(o.page, "PATCH", `/api/projects/${projectId}/members/${me.id}/`, { role: "manager" });
  }
  await m.context.close();
  await o.context.close();
});

// ---- CP3.1: one row per requested change, and drafts for changes that still need information. The scripted
// provider's title suggestion stands in for a model's; the panel labels it "AI-generated" like any suggestion, and the
// provider badge says "not AI". Nothing here confirms anything: every card is rejected again.

interface Outcome {
  state: string;
  missing: string[];
  suggestions: { field: string; text: string; ai_generated: boolean }[];
  candidates: { ref: string; label: string }[];
}
interface Asked {
  status: string;
  workflow: string;
  operations: Outcome[];
  proposals: { id: string; kind: string }[];
}

/** The newest turn, pinned (lastTurn() follows the conversation as it grows). */
async function pinned(page: Page) {
  const turns = panel(page).getByTestId("ai-turn");
  return turns.nth((await turns.count()) - 1);
}

async function asked(page: Page, question: string): Promise<Asked> {
  return (await ask(page, question)) as unknown as Asked;
}

/** Clicks a draft control and returns the server's answer to the draft action (a new turn, no model call). */
async function act(page: Page, click: () => Promise<void>): Promise<Asked> {
  const response = page.waitForResponse((r) => r.url().includes("/assistant/ask/") && r.request().method() === "POST");
  await click();
  const r = await response;
  expect(r.ok(), `draft action → ${r.status()}`).toBeTruthy();
  const sent = r.request().postDataJSON() as { question: string; draft_action?: unknown };
  expect(sent.question).toBe(""); // only the control's action is sent, never typed chat text
  expect(sent.draft_action).toBeTruthy();
  await expect(lastTurn(page).getByTestId("ai-answer")).toBeVisible();
  return (await r.json()) as Asked;
}

const pendingIds = async (page: Page) =>
  (await call<{ proposals: { id: string }[] }>(page, "GET", `/api/projects/${projectId}/assistant/proposals/`)).proposals.map((p) => p.id);

async function rejectAll(page: Page) {
  for (const id of await pendingIds(page)) await call(page, "POST", `/api/assistant/proposals/${id}/reject/`, {});
}

/** Selects a wall of the open version that has no task, so a new task needs no "add another task?" answer. */
async function selectFreeWall(page: Page): Promise<string> {
  const { versionId } = await page.evaluate(() => window.__bim1.source());
  const walls = await call<{ results: { global_id: string }[] }>(page, "GET", `/api/versions/${versionId}/elements/?ifc_class=IFCWALL`);
  for (const w of walls.results) {
    const tasks = await call<{ results: unknown[] }>(page, "GET", `/api/projects/${projectId}/tasks/?global_id=${encodeURIComponent(w.global_id)}`);
    if (!tasks.results.length) {
      await page.evaluate((g) => window.__bim1.selectElement(g), w.global_id);
      return w.global_id;
    }
  }
  throw new Error("every wall has a task");
}

test("drafts: a missing title is asked for; the AI-generated suggestion is used only when accepted or edited", async ({ browser }) => {
  test.setTimeout(180_000);
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  await enter(m);
  await rejectAll(page);
  await openPanel(page);
  await selectFreeWall(page);

  // No title: a draft asks for it. The suggestion is labelled as AI-generated; no card, nothing stored.
  const a = await asked(page, "Create a task for the selected wall");
  expect([a.status, a.workflow]).toEqual(["needs_clarification", "operational"]);
  expect(a.operations.map((o) => [o.state, o.missing])).toEqual([["needs_input", ["title"]]]);
  expect(a.operations[0].suggestions).toEqual([{ field: "title", text: "Inspect the element", ai_generated: true }]);
  expect(a.proposals).toEqual([]);
  const first = await pinned(page);
  const draft = first.getByTestId("ai-draft");
  await expect(first.getByTestId("ai-op")).toHaveAttribute("data-state", "needs_input");
  await expect(first.getByTestId("ai-op")).toContainText("Needs information");
  await expect(draft).toContainText("Not a proposal: nothing can be confirmed until the missing information is given.");
  await expect(draft.getByTestId("ai-suggestion")).toContainText("AI-generated suggestion “Inspect the element”");
  await expect(draft.getByTestId("ai-suggestion")).toContainText("Check it before you use it.");
  await expect(draft.getByTestId("ai-proposal-confirm")).toHaveCount(0);
  await expect(first.getByTestId("ai-proposal")).toHaveCount(0);
  await expect(first.getByTestId("ai-prepared")).toHaveText("No proposal was prepared in this answer: nothing will change.");
  expect(await pendingIds(page)).toEqual([]);

  // Edit the suggestion, then use it: the card has the user's edited title. The old draft closes.
  await draft.getByTestId("ai-suggestion-edit").click();
  const input = draft.getByTestId("ai-draft-input");
  await expect(input).toHaveValue("Inspect the element");
  await expect(input).toBeFocused();
  await input.pressSequentially(" for cracks");
  const edited = await act(page, () => draft.getByTestId("ai-draft-use").click());
  expect([edited.workflow, edited.proposals.map((p) => p.kind)]).toEqual(["draft_action", ["create_task"]]);
  const second = await pinned(page);
  await expect(second.locator(".ai-q")).toContainText("Title: Inspect the element for cracks");
  const card = second.getByTestId("ai-proposal");
  await expect(card).toContainText("Inspect the element for cracks");
  await expect(card).toHaveAttribute("data-state", "pending");
  await expect(draft).toHaveAttribute("data-open", "false");
  await expect(draft).toContainText("This draft is no longer open.");
  await expect(draft.getByTestId("ai-draft-use")).toHaveCount(0);
  await card.getByTestId("ai-proposal-reject").click();
  await expect(card).toHaveAttribute("data-state", "rejected");

  // Accept the suggestion as it is.
  await asked(page, "Create a task for the selected wall");
  const third = await pinned(page);
  const accepted = await act(page, () => third.getByTestId("ai-suggestion-accept").click());
  expect(accepted.proposals.map((p) => p.kind)).toEqual(["create_task"]);
  const fourth = await pinned(page);
  await expect(fourth.locator(".ai-q")).toContainText("Accept the AI-generated suggestion (title): “Inspect the element”");
  await expect(fourth.getByTestId("ai-proposal")).toContainText("Inspect the element");
  await fourth.getByTestId("ai-proposal-reject").click();
  await expect(fourth.getByTestId("ai-proposal")).toHaveAttribute("data-state", "rejected");

  // Cancel: nothing is prepared, and nothing waits.
  await asked(page, "Create a task for the selected wall");
  const fifth = await pinned(page);
  const cancelled = await act(page, () => fifth.getByTestId("ai-draft-cancel").click());
  expect([cancelled.operations.map((o) => o.state), cancelled.proposals]).toEqual([["cancelled"], []]);
  await expect(lastTurn(page).getByTestId("ai-answer")).toContainText("The draft was cancelled. Nothing was prepared.");
  expect(await pendingIds(page)).toEqual([]);
  await m.context.close();
});

test("requested changes: one row per change, and a choice when a name matches several tasks", async ({ browser }) => {
  test.setTimeout(180_000);
  const m = await signIn(browser, "demo.manager", demo["demo.manager"]);
  const page = m.page;
  await enter(m);
  await rejectAll(page);
  await openPanel(page);
  const light = await task(page, "Mount ceiling light G-02");
  const basin = await task(page, "Install washbasin G-01");
  const to = ["low", "normal", "high"].find((p) => p !== light.priority && p !== basin.priority)!;

  // Three changes: two proposals and one refusal, each with its own row; the cards stay the only way to confirm.
  const a = await asked(page, `Change the priority of "Mount ceiling light G-02", "Install washbasin G-01" and "Paint the moon" to ${to}`);
  expect(a.operations.map((o) => o.state)).toEqual(["prepared", "prepared", "not_found"]);
  const turn = await pinned(page);
  const rows = turn.getByTestId("ai-op");
  await expect(rows).toHaveCount(3);
  await expect(rows.nth(0)).toContainText("Proposal ready");
  await expect(rows.nth(0)).toContainText("Confirm or reject it on its card.");
  await expect(rows.nth(2)).toHaveAttribute("data-state", "not_found");
  await expect(rows.nth(2)).toContainText("Not found");
  await expect(turn.getByTestId("ai-proposal")).toHaveCount(2);
  await expect(turn.getByTestId("ai-draft")).toHaveCount(0);
  for (const id of a.proposals.map((p) => p.id)) await call(page, "POST", `/api/assistant/proposals/${id}/reject/`, {});

  // "Mount ceiling light" names two tasks: the user chooses; nothing is prepared before that.
  const g02 = await task(page, "Mount ceiling light G-02");
  const to2 = ["low", "normal", "high"].find((p) => p !== g02.priority)!;
  const c = await asked(page, `Change the priority of "Mount ceiling light" to ${to2}`);
  expect(c.operations[0].state).toBe("choose");
  expect(c.operations[0].candidates.map((x) => x.label).sort()).toEqual(["Mount ceiling light G-01", "Mount ceiling light G-02"]);
  expect(c.proposals).toEqual([]);
  const choose = await pinned(page);
  await expect(choose.getByTestId("ai-draft-choice")).toHaveCount(2);
  const chosen = await act(page, () => choose.getByTestId("ai-draft-choice").filter({ hasText: "G-02" }).click());
  expect(chosen.proposals.length).toBe(1);
  const card = (await pinned(page)).getByTestId("ai-proposal");
  await expect(card).toContainText("Mount ceiling light G-02");
  await expect(card).toContainText(`→ ${to2}`);
  await card.getByTestId("ai-proposal-reject").click();
  await expect(card).toHaveAttribute("data-state", "rejected");
  expect((await task(page, "Mount ceiling light G-02")).row_version).toBe(g02.row_version);
  await m.context.close();
});

test("worker in Finnish: a missing comment is asked for, never invented; a priority change is refused alone", async ({ browser }) => {
  const w = await signIn(browser, "demo.installer", demo["demo.installer"]);
  const page = w.page;
  await page.getByTestId("lang-switch").selectOption("fi");
  await enter(w);
  await openPanel(page);
  const window = await task(page, "Install window 1-01");

  const a = await asked(page, 'Mark "Install window 1-01" as blocked');
  expect(a.operations.map((o) => [o.state, o.missing])).toEqual([["needs_input", ["comment"]]]);
  expect(a.operations[0].suggestions).toEqual([]); // no reason is made up for the worker
  const turn = await pinned(page);
  const draft = turn.getByTestId("ai-draft");
  await expect(draft).toContainText("Luonnos");
  await expect(draft).toContainText("Ei ehdotus");
  await expect(draft.getByTestId("ai-suggestion")).toHaveCount(0);
  await draft.getByTestId("ai-draft-input").fill("Karmi puuttuu työmaalta");
  const set = await act(page, () => draft.getByTestId("ai-draft-use").click());
  expect(set.proposals.map((p) => p.kind)).toEqual(["update_task"]);
  const card = (await pinned(page)).getByTestId("ai-proposal");
  await expect(card).toContainText("Käynnissä → Estetty");
  await expect(card).toContainText("Karmi puuttuu työmaalta");
  await card.getByRole("button", { name: "Hylkää" }).click();
  await expect(card).toHaveAttribute("data-state", "rejected");

  // A worker cannot change priorities: refused, and no other change (such as a status) is offered instead.
  const p = await asked(page, 'Change the priority of "Install window 1-01" to low');
  expect([p.status, p.operations.map((o) => o.state), p.proposals]).toEqual(["not_permitted", ["not_permitted"], []]);
  await expect(lastTurn(page).locator(".ai-status")).toHaveText("Roolisi ei salli tätä muutosta."); // not "ei sisällä tätä tietoa"
  await expect(lastTurn(page).getByTestId("ai-proposal")).toHaveCount(0);
  await expect(lastTurn(page).getByTestId("ai-draft")).toHaveCount(0);
  expect((await task(page, "Install window 1-01")).row_version).toBe(window.row_version);
  await page.getByTestId("lang-switch").selectOption("en");
  await w.context.close();
});
