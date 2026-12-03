/**
 * The project the user is working in, and their role in it.
 *
 * Every task view reads its data from the server, which filters by role; this object only tells the views when
 * to refresh and when access changed:
 * - "refresh": time to reload (30 s poll while the page is visible, and after every change the user makes);
 * - "role": the user's role in the project changed (views clear their task data and redraw for the new role);
 * - "revoked": the user is no longer a member (views clear everything they showed about the project).
 */
import { api, ApiError, type Project, type Role } from "../api/client";

export type WorkspaceEvent = "refresh" | "role" | "revoked" | "entered" | "left";
type Listener = (event: WorkspaceEvent, ws: Workspace) => void;

export const POLL_MS = 30_000;

export class Workspace {
  project: Project | null = null;
  /** The last project the user lost access to (for the notice and to close what it showed). */
  revoked: { id: string; name: string } | null = null;
  private listeners = new Set<Listener>();
  private timer: number | undefined;
  private seq = 0;

  get role(): Role | null {
    return this.project?.role ?? null;
  }

  subscribe(listener: Listener): () => void {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  }

  private emit(event: WorkspaceEvent) {
    for (const l of [...this.listeners]) l(event, this);
  }

  /** Makes the project current (fetching the caller's role). Returns null if it is not accessible. */
  async enter(projectId: string): Promise<Project | null> {
    if (this.project?.id === projectId) return this.project;
    const seq = ++this.seq;
    let project: Project;
    try {
      project = await api.project(projectId);
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }
    if (seq !== this.seq) return null;
    this.project = project;
    this.revoked = null;
    this.schedule();
    this.emit("entered");
    return project;
  }

  leave() {
    if (!this.project) return;
    this.seq++;
    this.project = null;
    window.clearTimeout(this.timer);
    this.emit("left");
  }

  /** Re-reads the role. Emits "revoked" or "role" when it changed, else "refresh". */
  async check(): Promise<void> {
    const current = this.project;
    if (!current) return;
    const seq = this.seq;
    let fresh: Project | null;
    try {
      fresh = await api.project(current.id);
    } catch (e) {
      if (!(e instanceof ApiError) || (e.status !== 404 && e.status !== 401)) return; // offline: try again later
      fresh = null;
    }
    if (seq !== this.seq || this.project !== current) return;
    if (!fresh || !fresh.role) {
      this.revoked = { id: current.id, name: current.name };
      this.seq++;
      this.project = null;
      window.clearTimeout(this.timer);
      this.emit("revoked");
      return;
    }
    this.project = fresh;
    this.schedule();
    this.emit(fresh.role !== current.role ? "role" : "refresh");
  }

  /** A task or overlay request was refused: the role may have changed. */
  async onRefused(e: unknown): Promise<boolean> {
    if (e instanceof ApiError && (e.status === 403 || e.status === 404)) {
      await this.check();
      return true;
    }
    return false;
  }

  /** After the user changed something: everything reloads now (and the role is re-checked). */
  changed(): Promise<void> {
    return this.check();
  }

  private schedule() {
    window.clearTimeout(this.timer);
    this.timer = window.setTimeout(() => {
      if (document.visibilityState === "visible") void this.check();
      else this.schedule();
    }, POLL_MS);
  }
}
