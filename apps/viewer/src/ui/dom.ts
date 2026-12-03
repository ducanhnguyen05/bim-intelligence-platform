/** Small DOM helpers. Text from users and IFC files is untrusted: textContent only, never innerHTML. */
import { ApiError } from "../api/client";

export function el<K extends keyof HTMLElementTagNameMap>(tag: K, text?: string, cls?: string): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

export function button(text: string, onClick: () => void | Promise<void>, cls = "btn"): HTMLButtonElement {
  const b = el("button", text, cls);
  b.type = "button";
  b.addEventListener("click", () => void onClick());
  return b;
}

export function link(text: string, hash: string, cls?: string): HTMLAnchorElement {
  const a = el("a", text, cls);
  a.href = hash;
  return a;
}

export function labelled(text: string, input: HTMLElement, cls?: string): HTMLLabelElement {
  const l = el("label", text, cls);
  l.append(input);
  return l;
}

export function select<T extends string>(options: [T, string][], value?: T, label?: string): HTMLSelectElement {
  const s = el("select");
  for (const [v, t] of options) {
    const o = el("option", t);
    o.value = v;
    s.append(o);
  }
  if (value !== undefined) s.value = value;
  if (label) s.setAttribute("aria-label", label);
  return s;
}

export function message(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : String(e);
}

export function errorLine(): HTMLParagraphElement {
  const p = el("p", undefined, "form-error");
  p.setAttribute("role", "alert");
  p.dataset.testid = "page-error";
  return p;
}

/** Runs an action with the button disabled, reporting failures in `err`. */
export async function busy(b: HTMLButtonElement, err: HTMLElement, fn: () => Promise<void>): Promise<void> {
  b.disabled = true;
  err.textContent = "";
  try {
    await fn();
  } catch (e) {
    err.textContent = message(e);
  } finally {
    b.disabled = false;
  }
}
