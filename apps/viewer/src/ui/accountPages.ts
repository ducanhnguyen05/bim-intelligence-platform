/**
 * Signed-in pages, shown in an overlay above the viewer: sign in, projects, one project's models and versions.
 * Built with DOM APIs + textContent only (names come from users and IFC files: untrusted).
 */
import { t } from "../i18n";
import { api, ApiError, USABLE, type IfcModelDto, type Me, type Project, type Version } from "../api/client";
import { STATUS_LABEL, STATUSES } from "../tasks/colors";
import { formatDate, isManager } from "../tasks/model";
import { summaryCards } from "../tasks/taskViews";
import { logistics } from "../api/logistics";
import { hasService } from "../service/model";
import { serviceOverview } from "../service/pages";
import { roleLabel, workspaceTabs, type Tab } from "./workspacePages";

export type Route =
  | { kind: "viewer" }
  | { kind: "login" }
  | { kind: "projects" }
  | { kind: "project"; id: string; tab: Tab; taskId?: string; path?: string[] }
  | { kind: "version"; id: string };

const TABS: Tab[] = ["overview", "model", "tasks", "logistics", "service", "members"];

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, "").split("/").filter(Boolean);
  if (parts[0] === "login") return { kind: "login" };
  if (parts[0] === "projects" && parts[1]) {
    const tab = TABS.includes(parts[2] as Tab) ? (parts[2] as Tab) : "overview";
    if (tab === "logistics" || tab === "service") return { kind: "project", id: parts[1], tab, path: parts.slice(3) };
    return tab === "tasks" && parts[3] ? { kind: "project", id: parts[1], tab, taskId: parts[3] } : { kind: "project", id: parts[1], tab };
  }
  if (parts[0] === "projects") return { kind: "projects" };
  if (parts[0] === "versions" && parts[1]) return { kind: "version", id: parts[1] };
  return { kind: "viewer" };
}

export interface PageContext {
  me: Me;
  setMe(me: Me): void;
  navigate(hash: string): void;
  /** The local file currently open in the viewer, offered for "Save to project". */
  openFile: { bytes: Uint8Array; name: string } | null;
  /** Closes the open model, then ends the session (the model is closed even if the request fails). */
  signOut(): Promise<void>;
}

const POLL_MS = 2000;
const STATUS_TEXT: Record<string, string> = {
  queued: "Queued",
  processing: "Processing…",
  ready: "Ready",
  ready_with_warnings: "Ready (with warnings)",
  failed: "Failed",
};

function el<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, cls?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function button(text: string, onClick: () => void | Promise<void>, cls = "btn"): HTMLButtonElement {
  const b = el("button", text, cls);
  b.type = "button";
  b.addEventListener("click", () => void onClick());
  return b;
}

function link(text: string, hash: string): HTMLAnchorElement {
  const a = el("a", text);
  a.href = hash;
  return a;
}

function message(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : String(e);
}

export function header(title: string, ctx: PageContext, back?: { text: string; hash: string }): HTMLElement {
  const h = el("div", undefined, "page-head");
  if (back) h.append(link(`← ${back.text}`, back.hash));
  h.append(el("h2", title));
  const right = el("div", undefined, "page-actions");
  if (ctx.me.authenticated) {
    right.append(el("span", `Signed in as ${ctx.me.username}`, "muted"));
    right.append(
      button(t("nav.signOut"), async () => {
        await ctx.signOut();
        ctx.navigate("#/");
      }),
    );
  }
  right.append(button("Close", () => ctx.navigate("#/"), "btn close"));
  h.append(right);
  return h;
}

function errorLine(): HTMLParagraphElement {
  const p = el("p", undefined, "form-error");
  p.setAttribute("role", "alert");
  p.dataset.testid = "page-error";
  return p;
}

// ---- sign in --------------------------------------------------------------------------------

export function renderLogin(root: HTMLElement, ctx: PageContext): void {
  let mode: "login" | "register" = "login";
  const form = el("form", undefined, "auth-form");
  const user = el("input");
  user.name = "username";
  user.autocomplete = "username";
  user.required = true;
  const pass = el("input");
  pass.name = "password";
  pass.type = "password";
  pass.required = true;
  const submit = el("button", "Sign in", "btn primary");
  submit.type = "submit";
  const err = errorLine();
  const toggle = el("p", undefined, "muted");
  const labelled = (text: string, input: HTMLInputElement) => {
    const l = el("label", text);
    l.append(input);
    return l;
  };
  const sync = () => {
    submit.textContent = mode === "login" ? "Sign in" : "Create account";
    pass.autocomplete = mode === "login" ? "current-password" : "new-password";
    toggle.replaceChildren();
    if (!ctx.me.signup_enabled) return;
    toggle.append(
      mode === "login" ? "No account yet? " : "Have an account? ",
      button(mode === "login" ? "Create one" : "Sign in", () => {
        mode = mode === "login" ? "register" : "login";
        err.textContent = "";
        sync();
      }, "btn link"),
    );
  };
  form.append(labelled("Username", user), labelled("Password", pass), submit, err);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    err.textContent = "";
    submit.disabled = true;
    try {
      const me = mode === "login" ? await api.login(user.value, pass.value) : await api.register(user.value, pass.value);
      ctx.setMe({ ...me, signup_enabled: ctx.me.signup_enabled });
      ctx.navigate("#/projects");
    } catch (ex) {
      err.textContent = message(ex);
    } finally {
      submit.disabled = false;
    }
  });
  sync();
  const intro = el(
    "p",
    "Sign in to save IFC models to projects. Viewing a file without an account stays fully local.",
    "muted",
  );
  root.replaceChildren(header("Sign in", ctx), intro, form, toggle);
  user.focus();
}

// ---- projects -------------------------------------------------------------------------------

export async function renderProjects(root: HTMLElement, ctx: PageContext): Promise<void> {
  const list = el("ul", undefined, "project-list");
  list.dataset.testid = "project-list";
  const err = errorLine();
  const form = el("form", undefined, "inline-form");
  const name = el("input");
  name.placeholder = "New project name";
  name.required = true;
  name.maxLength = 200;
  name.setAttribute("aria-label", "New project name");
  const create = el("button", "Create project", "btn primary");
  create.type = "submit";
  form.append(name, create);
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      const p = await api.createProject(name.value);
      ctx.navigate(`#/projects/${p.id}`);
    } catch (ex) {
      err.textContent = message(ex);
    }
  });
  root.replaceChildren(header("Projects", ctx), saveBanner(ctx), form, err, list);
  try {
    const projects = await api.projects();
    if (!projects.length) list.append(el("li", "No projects yet. Create one above.", "muted"));
    for (const p of projects) {
      const li = el("li");
      li.append(link(p.name, `#/projects/${p.id}`), el("span", `${p.model_count} model(s) · ${p.role?.replace("_", " ") ?? ""}`, "muted"));
      list.append(li);
    }
  } catch (ex) {
    err.textContent = message(ex);
  }
}

function saveBanner(ctx: PageContext): HTMLElement {
  const b = el("p", undefined, "save-banner");
  if (ctx.openFile) {
    b.textContent = `Saving “${ctx.openFile.name}”: choose a project, then “Save open file here” on a model.`;
  } else b.hidden = true;
  return b;
}

// ---- one project ----------------------------------------------------------------------------

/** Renders a project page. Returns a cleanup function that stops status polling. */
export async function renderProject(root: HTMLElement, ctx: PageContext, projectId: string): Promise<() => void> {
  let stopped = false;
  let timer: number | undefined;
  const err = errorLine();
  const modelsEl = el("div", undefined, "models");
  const form = el("form", undefined, "inline-form");
  const name = el("input");
  name.placeholder = "New model name, e.g. Architecture";
  name.required = true;
  name.maxLength = 200;
  name.setAttribute("aria-label", "New model name");
  const create = el("button", "Add model", "btn");
  create.type = "submit";
  form.append(name, create);

  const project = await api.project(projectId).catch((ex) => {
    root.replaceChildren(header("Project", ctx, { text: "Projects", hash: "#/projects" }), el("p", message(ex), "form-error"));
    return null;
  });
  if (!project) return () => {};
  const canWrite = isManager(project.role);
  const summaryEl = el("div");
  root.replaceChildren(projectHeader(project, ctx, "overview"), saveBanner(ctx), summaryEl);
  if (canWrite) root.append(form);
  root.append(err, modelsEl);
  void overviewSummary(project).then((s) => s && summaryEl.replaceChildren(s), () => undefined);

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await api.createModel(projectId, name.value);
      name.value = "";
      await refresh();
    } catch (ex) {
      err.textContent = message(ex);
    }
  });

  const uploadTo = async (model: IfcModelDto, bytes: Uint8Array, fileName: string) => {
    err.textContent = "";
    try {
      await api.upload(model.id, bytes, fileName);
      if (ctx.openFile && bytes === ctx.openFile.bytes) ctx.openFile = null; // saved
      await refresh();
    } catch (ex) {
      err.textContent = `Upload failed: ${message(ex)}`;
    }
  };

  const versionRow = (v: Version): HTMLTableRowElement => {
    const tr = el("tr");
    tr.dataset.versionId = v.id;
    tr.dataset.status = v.status;
    const status = el("td");
    status.append(el("span", STATUS_TEXT[v.status] ?? v.status, `chip ${v.status}`));
    if (v.is_current) status.append(el("span", "current", "tag"));
    if (v.error) status.append(el("div", v.error.message, "form-error small"));
    for (const w of v.warnings) status.append(el("div", w.message ?? w.code, "muted small"));
    const actions = el("td");
    if (USABLE.includes(v.status)) actions.append(link("Open", `#/versions/${v.id}`));
    if (v.status === "failed" && canWrite) actions.append(button("Retry", async () => (await api.retry(v.id), refresh())));
    const elements = v.stats?.elements;
    tr.append(
      el("td", `v${v.number}`),
      el("td", v.original_filename),
      el("td", `${(v.size_bytes / 1e6).toFixed(1)} MB${elements !== undefined ? ` · ${elements} elements` : ""}`),
      status,
      actions,
    );
    return tr;
  };

  const modelCard = (m: IfcModelDto, versions: Version[]): HTMLElement => {
    const card = el("section", undefined, "model-card");
    card.dataset.modelId = m.id;
    card.append(el("h3", m.name));
    const table = el("table", undefined, "versions");
    for (const v of versions) table.append(versionRow(v));
    if (versions.length) card.append(table);
    else card.append(el("p", "No versions yet. Upload an IFC file.", "muted"));
    if (canWrite) {
      const actions = el("div", undefined, "card-actions");
      const input = el("input");
      input.type = "file";
      input.accept = ".ifc,.IFC";
      input.setAttribute("aria-label", `Upload IFC to ${m.name}`);
      input.addEventListener("change", async () => {
        const f = input.files?.[0];
        input.value = "";
        if (f) await uploadTo(m, new Uint8Array(await f.arrayBuffer()), f.name);
      });
      const pick = el("label", "Upload IFC…", "btn");
      pick.append(input);
      input.hidden = true;
      actions.append(pick);
      if (ctx.openFile) {
        const file = ctx.openFile;
        actions.append(button(`Save open file here`, () => uploadTo(m, file.bytes, file.name), "btn primary"));
      }
      card.append(actions);
    }
    return card;
  };

  async function refresh() {
    if (stopped) return;
    window.clearTimeout(timer);
    try {
      const models = await api.models(projectId);
      const withVersions = await Promise.all(models.map(async (m) => [m, await api.versions(m.id)] as const));
      if (stopped) return;
      modelsEl.replaceChildren(...withVersions.map(([m, vs]) => modelCard(m, vs)));
      if (!models.length) modelsEl.append(el("p", "No models yet. Add one above.", "muted"));
      // Refresh the root banner (the open file may have been saved).
      root.querySelector(".save-banner")?.replaceWith(saveBanner(ctx));
      const busy = withVersions.some(([, vs]) => vs.some((v) => v.status === "queued" || v.status === "processing"));
      if (busy) timer = window.setTimeout(() => void refresh(), POLL_MS);
    } catch (ex) {
      err.textContent = message(ex);
    }
  }
  await refresh();
  return () => {
    stopped = true;
    window.clearTimeout(timer);
  };
}

/** Page header for a project: title, role, and the project's tabs. */
export function projectHeader(project: Project, ctx: PageContext, active: Tab): HTMLElement {
  const h = header(project.name, ctx, { text: "Projects", hash: "#/projects" });
  const role = el("span", `Your role: ${roleLabel(project.role)}`, "role-chip");
  role.dataset.testid = "project-role";
  h.querySelector("h2")?.after(role);
  h.append(workspaceTabs(project, active));
  return h;
}

/** Overview for Logistics members: what waits for them, with a link to the Logistics workspace. */
async function logisticsOverview(project: Project): Promise<HTMLElement> {
  const s = await logistics.summary(project.id);
  const wrap = el("section", undefined, "summary");
  wrap.dataset.testid = "logistics-overview";
  wrap.append(
    el("p", `${s.pending_reviews} requirement(s) awaiting your review · ${s.shortages} material(s) short of approved demand · ${s.overdue_lines} overdue delivery line(s) · ${s.tasks.by_state.ready} task(s) materially ready`),
    link("Open the Logistics workspace", `#/projects/${project.id}/logistics`),
  );
  return wrap;
}

/** Overview: project progress (owners, managers) or the worker's own tasks. */
async function overviewSummary(project: Project): Promise<HTMLElement | null> {
  if (isManager(project.role)) return summaryCards(await api.summary(project.id));
  if (project.role === "logistics") return logisticsOverview(project);
  if (hasService(project.role)) return serviceOverview(project); // owners had the project summary above
  if (project.role !== "worker") return null;
  const s = await api.mySummary(project.id);
  const wrap = el("section", undefined, "summary");
  wrap.dataset.testid = "my-summary";
  wrap.append(
    el("p", `${s.total} task(s) assigned to you: ${STATUSES.map((st) => `${s.by_status[st]} ${STATUS_LABEL[st].toLowerCase()}`).join(", ")}${s.overdue ? ` · ${s.overdue} overdue` : ""}`),
  );
  if (s.next_deadlines.length) {
    const ul = el("ul", undefined, "small");
    for (const d of s.next_deadlines) ul.append(el("li", `${formatDate(d.deadline)}: ${d.title} (${STATUS_LABEL[d.status]})`));
    wrap.append(el("h3", "Next deadlines"), ul);
  }
  wrap.append(link("Open my tasks", `#/projects/${project.id}/tasks`));
  return wrap;
}
