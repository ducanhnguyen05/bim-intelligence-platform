/**
 * A service page that keeps itself up to date without losing what the user is typing.
 *
 * - It loads at once and again on every workspace refresh (30 s, and after each change), and redraws only when the
 *   answer differs from what is shown.
 * - While a form on it has input, a newer answer is not drawn over it: a notice offers to show the latest version.
 * - A refused change (409) keeps the input and offers the latest version in the same way.
 * - A row that is no longer visible to the user (404, e.g. after a reassignment) clears the page and says so.
 */
import { ApiError } from "../api/client";
import type { Workspace } from "../tasks/workspace";
import { t } from "../i18n";
import { button, el, errorLine, message } from "../ui/dom";

export interface Live {
  /** Runs a change from a button: disabled meanwhile, errors shown in `err`, everything reloaded afterwards. */
  act(b: HTMLButtonElement, err: HTMLElement, fn: () => Promise<unknown>, after?: () => void): Promise<void>;
  /** Loads again and redraws (filters, paging). Drops unsent input. */
  reload(): Promise<void>;
}

/** Inputs in an element with this attribute are a draft that a refresh must not throw away. */
export const DRAFT = "data-draft";

export async function livePage<T>(
  ws: Workspace,
  root: HTMLElement,
  load: () => Promise<T>,
  render: (data: T, live: Live) => HTMLElement[],
): Promise<() => void> {
  let stopped = false;
  let dirty = false;
  let shown: string | null = null;
  let seq = 0;
  const err = errorLine();
  const notice = el("div", undefined, "task-warning service-notice");
  notice.dataset.testid = "newer-version";
  notice.hidden = true;
  const content = el("div");
  content.append(Object.assign(el("p", t("svc.loading"), "muted"), { role: "status" }));
  root.replaceChildren(err, notice, content);

  const offerLatest = () => {
    notice.replaceChildren(el("span", `${t("svc.newer")} `), button(t("svc.showLatest"), () => live.reload(), "btn small"));
    notice.hidden = false;
  };

  async function run(opts: { fromRefresh?: boolean; keepError?: boolean } = {}): Promise<void> {
    if (stopped) return;
    const mine = ++seq;
    try {
      const data = await load();
      if (stopped || mine !== seq) return;
      if (!opts.keepError) err.replaceChildren();
      const stamp = JSON.stringify(data);
      if (stamp === shown) return;
      if (dirty) return offerLatest();
      shown = stamp;
      notice.hidden = true;
      content.replaceChildren(...render(data, live));
    } catch (e) {
      if (stopped || mine !== seq) return;
      const refused = e instanceof ApiError && (e.status === 403 || e.status === 404);
      // The role may have changed. The check ends in "refresh" (this page again), "role" or "revoked" (it is closed).
      if (refused && !opts.fromRefresh) return void (await ws.check());
      if (refused) {
        dirty = false;
        shown = null;
        notice.hidden = true;
        const gone = el("p", t("svc.gone"), "muted");
        gone.dataset.testid = "not-available";
        err.replaceChildren();
        content.replaceChildren(gone);
        return;
      }
      err.replaceChildren(`${t("svc.loadFailed", { error: message(e) })} `, button(t("svc.retry"), () => run(), "btn small"));
      if (shown === null) content.replaceChildren();
    }
  }

  const live: Live = {
    async reload() {
      dirty = false;
      shown = null;
      notice.hidden = true;
      await run();
    },
    async act(b, line, fn, after) {
      if (b.disabled) return;
      b.disabled = true;
      line.textContent = "";
      try {
        await fn();
        dirty = false;
        shown = null;
        after?.();
        await ws.changed();
      } catch (e) {
        const text = e instanceof ApiError && e.code === "stale" ? t("svc.stale") : message(e);
        if (e instanceof ApiError && e.status === 409 && !dirty) {
          err.textContent = text;
          shown = null;
          await run({ keepError: true });
        } else {
          line.textContent = text;
          if (e instanceof ApiError && e.status === 409) offerLatest();
          else if (e instanceof ApiError && (e.status === 403 || e.status === 404)) await ws.check();
        }
      } finally {
        b.disabled = false;
      }
    },
  };

  const onInput = (e: Event) => {
    if ((e.target as HTMLElement).closest(`[${DRAFT}]`)) dirty = true;
  };
  content.addEventListener("input", onInput);
  content.addEventListener("change", onInput);
  const unsubscribe = ws.subscribe((event) => {
    if (event === "refresh") void run({ fromRefresh: true });
  });
  await run();
  return () => {
    stopped = true;
    unsubscribe();
  };
}
