/**
 * English and Finnish texts for the assistant, the viewer controls, the main navigation (v0.5.0) and the service pages
 * (v0.6.0, in service.en.ts and service.fi.ts).
 *
 * - English is the default, so every page reads as before until the user switches.
 * - The choice is kept in localStorage ("bim.lang") and announced to subscribers, which redraw.
 * - Only interface texts are translated. Values from the server stay as they are: IFC classes, GlobalIds,
 *   material codes, delivery references, usernames, task titles and element names are never translated.
 * - The rest of the application (task, logistics and account pages) stays English for now, and so
 *   do the server's error messages.
 * - The Finnish texts have not been reviewed by a native speaker.
 */
import { en } from "./en";
import { fi } from "./fi";

export type Lang = "en" | "fi";
export type Key = keyof typeof en;
export const LANGS: Lang[] = ["en", "fi"];
const DICTS: Record<Lang, Record<Key, string>> = { en, fi };
const STORAGE_KEY = "bim.lang";

function initial(): Lang {
  try {
    const v = localStorage.getItem(STORAGE_KEY);
    return v === "fi" || v === "en" ? v : "en";
  } catch {
    return "en";
  }
}

let current: Lang = initial();
const listeners = new Set<(lang: Lang) => void>();

export function lang(): Lang {
  return current;
}

export function setLang(next: Lang): void {
  if (next === current || !LANGS.includes(next)) return;
  current = next;
  try {
    localStorage.setItem(STORAGE_KEY, next);
  } catch {
    // private mode: the choice lasts for this page only
  }
  if (typeof document !== "undefined") document.documentElement.lang = next;
  for (const l of [...listeners]) l(next);
}

export function onLangChange(listener: (lang: Lang) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The text for a key in the current language; {name} placeholders are filled from params. */
export function t(key: Key, params: Record<string, string | number> = {}): string {
  const text = DICTS[current][key] ?? en[key] ?? key;
  return text.replace(/\{(\w+)\}/g, (m, name: string) => (name in params ? String(params[name]) : m));
}

/** A key built at runtime (e.g. "status." + value); falls back to the raw value when there is no text for it. */
export function tv(prefix: string, value: string | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const key = `${prefix}${value}` as Key;
  return key in en ? t(key) : value;
}

/** Elements with data-i18n="key" (and data-i18n-title="key") in the static page get their text from here. */
export function translateStatic(root: ParentNode = document): void {
  root.querySelectorAll<HTMLElement>("[data-i18n]").forEach((e) => (e.textContent = t(e.dataset.i18n as Key)));
  root.querySelectorAll<HTMLElement>("[data-i18n-title]").forEach((e) => (e.title = t(e.dataset.i18nTitle as Key)));
}

if (typeof document !== "undefined") document.documentElement.lang = current;
