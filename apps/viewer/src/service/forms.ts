/** Service forms: asset fields, work order fields with a checklist editor, completion, requests. */
import type { Priority } from "../api/client";
import type {
  AssetDetail,
  AssetFields,
  ChecklistItem,
  ChecklistResult,
  Condition,
  Criticality,
  ObservedCondition,
  OrderFields,
  OrderKind,
  PersonRef,
  ServicePeople,
  Submission,
  WorkOrderDetail,
} from "../api/service";
import { t } from "../i18n";
import { button, el, labelled, select } from "../ui/dom";
import { checklistProblems, reviewIsOptional, today } from "./model";
import { DRAFT } from "./page";

/** A form whose input survives a refresh (page.ts); `submit` gets the button and the error line. */
export function draftForm(testid: string, submitText: string, fields: HTMLElement[], onSubmit: (b: HTMLButtonElement, err: HTMLElement) => unknown): HTMLFormElement {
  const form = el("form", undefined, "task-form svc-form");
  form.dataset.testid = testid;
  form.setAttribute(DRAFT, "");
  const b = el("button", submitText, "btn primary");
  b.type = "submit";
  const err = el("p", undefined, "form-error");
  err.setAttribute("role", "alert");
  form.append(...fields, b, err);
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    void onSubmit(b, err);
  });
  return form;
}

export function textInput(value = "", opts: { required?: boolean; max?: number; placeholder?: string } = {}): HTMLInputElement {
  const i = el("input");
  i.value = value;
  i.required = opts.required ?? false;
  i.maxLength = opts.max ?? 200;
  if (opts.placeholder) i.placeholder = opts.placeholder;
  return i;
}

export function textArea(value = "", opts: { required?: boolean; rows?: number; max?: number; placeholder?: string } = {}): HTMLTextAreaElement {
  const a = el("textarea");
  a.value = value;
  a.required = opts.required ?? false;
  a.rows = opts.rows ?? 2;
  a.maxLength = opts.max ?? 10_000;
  if (opts.placeholder) a.placeholder = opts.placeholder;
  return a;
}

function dateInput(value: string | null = null): HTMLInputElement {
  const i = el("input");
  i.type = "date";
  i.value = value ?? "";
  return i;
}

export function checkbox(text: string, checked: boolean): { label: HTMLLabelElement; input: HTMLInputElement } {
  const input = el("input");
  input.type = "checkbox";
  input.checked = checked;
  const label = labelled(` ${text}`, input, "check");
  label.prepend(input);
  return { label, input };
}

const PRIORITIES = (): [Priority, string][] => [["normal", t("svc.priority.normal")], ["high", t("svc.priority.high")], ["low", t("svc.priority.low")]];

function personSelect(people: (PersonRef & { active_orders?: number })[], current: PersonRef | null, none: string): HTMLSelectElement {
  const s = select<string>([
    ["", none],
    ...people.map((p): [string, string] => [String(p.id), p.active_orders === undefined ? p.username : t("svc.person.load", { name: p.username, n: p.active_orders })]),
  ]);
  if (current && !people.some((p) => p.id === current.id)) {
    const o = el("option", current.username);
    o.value = String(current.id);
    s.append(o);
  }
  s.value = current ? String(current.id) : "";
  return s;
}

const idOf = (s: HTMLSelectElement) => (s.value ? Number(s.value) : null);

// --- assets -------------------------------------------------------------------------------------------------------

/** Every field of an asset. `identity`: with code and name; `condition` is stated here, later also by accepted work. */
export function assetFields(people: ServicePeople, a: Partial<AssetDetail> = {}): { nodes: HTMLElement[]; value: () => AssetFields } {
  const code = textInput(a.code, { required: true, max: 32, placeholder: "DOOR-001" });
  const name = textInput(a.name, { required: true });
  const status = select<"in_service" | "out_of_service">(
    [["in_service", t("svc.asset.in_service")], ["out_of_service", t("svc.asset.out_of_service")]],
    a.status === "out_of_service" ? "out_of_service" : "in_service",
  );
  const condition = select<Condition>(
    (["unknown", "good", "fair", "poor"] as const).map((c): [Condition, string] => [c, t(`svc.condition.${c}`)]),
    a.condition ?? "unknown",
  );
  const criticality = select<Criticality>([["normal", t("svc.criticality.normal")], ["high", t("svc.criticality.high")]], a.criticality ?? "normal");
  const responsible = personSelect(people.responsible, a.responsible ?? null, t("svc.nobody"));
  const manufacturer = textInput(a.manufacturer);
  const model = textInput(a.model_number);
  const serial = textInput(a.serial_number);
  const installed = dateInput(a.installed_on);
  const commissioned = dateInput(a.commissioned_on);
  const warranty = dateInput(a.warranty_until);
  const notes = textArea(a.notes);
  const grid = el("div", undefined, "svc-grid");
  grid.append(
    labelled(t("svc.f.code"), code),
    labelled(t("svc.f.name"), name),
    labelled(t("svc.f.status"), status),
    labelled(t("svc.f.condition"), condition),
    labelled(t("svc.f.criticality"), criticality),
    labelled(t("svc.f.responsible"), responsible),
    labelled(t("svc.f.manufacturer"), manufacturer),
    labelled(t("svc.f.modelNumber"), model),
    labelled(t("svc.f.serialNumber"), serial),
    labelled(t("svc.f.installedOn"), installed),
    labelled(t("svc.f.commissionedOn"), commissioned),
    labelled(t("svc.f.warrantyUntil"), warranty),
  );
  return {
    nodes: [grid, labelled(t("svc.f.notes"), notes)],
    value: () => ({
      code: code.value.trim().toUpperCase(),
      name: name.value.trim(),
      status: status.value as "in_service" | "out_of_service",
      condition: condition.value as Condition,
      criticality: criticality.value as Criticality,
      responsible_id: idOf(responsible),
      manufacturer: manufacturer.value.trim(),
      model_number: model.value.trim(),
      serial_number: serial.value.trim(),
      installed_on: installed.value || null,
      commissioned_on: commissioned.value || null,
      warranty_until: warranty.value || null,
      notes: notes.value.trim(),
    }),
  };
}

// --- work orders --------------------------------------------------------------------------------------------------

/** Checklist rows: text, "required" and remove. Empty rows are ignored. */
export function checklistEditor(items: { text: string; mandatory: boolean }[]): { node: HTMLElement; value: () => { text: string; mandatory: boolean }[] } {
  const box = el("fieldset", undefined, "svc-checklist-editor");
  box.dataset.testid = "checklist-editor";
  box.append(el("legend", t("svc.f.checklist")));
  const list = el("div");
  const add = (text = "", mandatory = true, focus = false) => {
    const line = el("div", undefined, "line");
    const input = textInput(text, { max: 300, placeholder: t("svc.checklist.item") });
    input.setAttribute("aria-label", t("svc.checklist.item"));
    const req = checkbox(t("svc.checklist.required"), mandatory);
    line.append(input, req.label, button(t("svc.remove"), () => {
      line.remove();
      box.dispatchEvent(new Event("change", { bubbles: true }));
    }, "btn small"));
    list.append(line);
    if (focus) input.focus();
  };
  for (const i of items) add(i.text, i.mandatory);
  box.append(list, button(t("svc.checklist.add"), () => add("", true, true), "btn small"));
  return {
    node: box,
    value: () =>
      [...list.querySelectorAll<HTMLElement>(".line")]
        .map((l) => ({ text: l.querySelector<HTMLInputElement>("input:not([type=checkbox])")!.value.trim(), mandatory: l.querySelector<HTMLInputElement>("[type=checkbox]")!.checked }))
        .filter((i) => i.text),
  };
}

/** The planning fields of an order. A started order keeps its checklist, so that part is left out then. */
export function orderFields(
  people: ServicePeople,
  o: Partial<Pick<WorkOrderDetail, "title" | "instructions" | "checklist" | "priority" | "due_date" | "assignee" | "review_required" | "status" | "kind">> = {},
  opts: { kind?: OrderKind | "choose" } = {},
): { nodes: HTMLElement[]; value: () => OrderFields; kind: () => OrderKind } {
  const kind = select<OrderKind>((["inspection", "corrective", "preventive"] as const).map((k): [OrderKind, string] => [k, t(`svc.kind.${k}`)]), o.kind ?? "inspection");
  const title = textInput(o.title, { required: true });
  const instructions = textArea(o.instructions);
  const started = o.status === "in_progress" || o.status === "blocked";
  const checks = checklistEditor(o.checklist ?? []);
  const assignee = personSelect(people.technicians, o.assignee ?? null, t("svc.unassigned"));
  const due = dateInput(o.due_date);
  const priority = select<Priority>(PRIORITIES(), o.priority ?? "normal");
  const review = checkbox(t("svc.reviewRequired"), o.review_required ?? true);
  const reviewNote = el("p", t("svc.reviewRule"), "muted small");
  const fixed = opts.kind !== "choose";
  const current = (): OrderKind => (fixed ? ((opts.kind as OrderKind | undefined) ?? o.kind ?? "corrective") : (kind.value as OrderKind));
  const sync = () => {
    const optional = reviewIsOptional(current());
    review.label.hidden = !optional;
    if (!optional) review.input.checked = true;
    reviewNote.hidden = !review.input.checked;
  };
  kind.addEventListener("change", sync);
  review.input.addEventListener("change", sync);
  sync();
  const grid = el("div", undefined, "svc-grid");
  if (!fixed) grid.append(labelled(t("svc.f.kind"), kind));
  grid.append(labelled(t("svc.f.assignee"), assignee), labelled(t("svc.f.due"), due), labelled(t("svc.f.priority"), priority));
  const nodes: HTMLElement[] = [labelled(t("svc.f.title"), title), grid, labelled(t("svc.f.instructions"), instructions)];
  nodes.push(started ? el("p", t("svc.checklist.fixed"), "muted small") : checks.node);
  if (!people.technicians.length) nodes.push(el("p", t("svc.noTechnicians"), "task-warning"));
  nodes.push(review.label, reviewNote);
  return {
    nodes,
    kind: current,
    value: () => ({
      title: title.value.trim(),
      instructions: instructions.value.trim(),
      ...(started ? {} : { checklist: checks.value() }),
      priority: priority.value as Priority,
      due_date: due.value || null,
      assignee_id: idOf(assignee),
      ...(reviewIsOptional(current()) ? { review_required: review.input.checked } : {}),
    }),
  };
}

// --- completion ---------------------------------------------------------------------------------------------------

function checklistAnswers(items: ChecklistItem[]): { node: HTMLElement | null; problems: () => string | null; value: () => Submission["checklist"] } {
  if (!items.length) return { node: null, problems: () => null, value: () => [] };
  const box = el("fieldset", undefined, "svc-answers");
  box.dataset.testid = "checklist-answers";
  box.append(el("legend", t("svc.f.checklist")));
  const inputs = new Map<number, { result: HTMLSelectElement; note: HTMLInputElement }>();
  for (const i of items) {
    const line = el("div", undefined, "line");
    line.dataset.itemId = String(i.id);
    const text = `${i.text}${i.mandatory ? " *" : ""}`;
    const result = select<string>([["", t("svc.result.choose")], ["ok", t("svc.result.ok")], ["not_ok", t("svc.result.not_ok")], ["na", t("svc.result.na")]], "", text);
    const note = textInput("", { max: 1000, placeholder: t("svc.result.note") });
    note.setAttribute("aria-label", t("svc.result.noteFor", { item: i.text }));
    inputs.set(i.id, { result, note });
    line.append(el("span", text), result, note);
    box.append(line);
  }
  box.append(el("p", t("svc.checklist.rule"), "muted small"));
  const answers = () => new Map([...inputs].map(([id, i]) => [id, { result: i.result.value, note: i.note.value }]));
  const names = (ids: number[]) => ids.map((id) => items.find((i) => i.id === id)!.text).join("; ");
  return {
    node: box,
    problems: () => {
      const p = checklistProblems(items, answers());
      if (p.unanswered.length) return t("svc.checklist.unanswered", { items: names(p.unanswered) });
      return p.noteMissing.length ? t("svc.checklist.noteMissing", { items: names(p.noteMissing) }) : null;
    },
    value: () => [...answers()].filter(([, a]) => a.result).map(([id, a]) => ({ id, result: a.result as ChecklistResult, note: a.note.trim() })),
  };
}

/** What was done and found. `previous`: the rejected submission, as a starting point (it stays in the history). */
export function completionForm(
  o: WorkOrderDetail,
  onSubmit: (b: HTMLButtonElement, err: HTMLElement, body: Submission) => unknown,
): HTMLFormElement {
  const last = o.records.at(-1);
  const previous = last?.review === "rejected" ? last : null;
  const performed = dateInput(today());
  performed.required = true;
  performed.max = today();
  const work = textArea(previous?.work_done, { required: true, rows: 3 });
  const condition = select<string>([["", t("svc.result.choose")], ["good", t("svc.condition.good")], ["fair", t("svc.condition.fair")], ["poor", t("svc.condition.poor")]], "");
  condition.required = true;
  const checks = checklistAnswers(o.checklist);
  const defects = textArea(previous?.defects);
  const parts = textArea(previous?.parts_text, { placeholder: t("svc.parts.hint") });
  const minutes = el("input");
  minutes.type = "number";
  minutes.min = "1";
  minutes.max = "14400";
  minutes.step = "1";
  minutes.value = previous?.minutes ? String(previous.minutes) : "";
  const follow = textArea(previous?.follow_up);
  const grid = el("div", undefined, "svc-grid");
  grid.append(labelled(t("svc.f.performedOn"), performed), labelled(t("svc.f.conditionFound"), condition), labelled(t("svc.f.minutesInput"), minutes));
  return draftForm(
    "completion-form",
    o.review_required ? t("svc.submit") : t("svc.submitNoReview"),
    [
      grid,
      labelled(t("svc.f.workDone"), work),
      ...(checks.node ? [checks.node] : []),
      labelled(t("svc.f.defects"), defects),
      labelled(t("svc.f.parts"), parts),
      labelled(t("svc.f.followUp"), follow),
      el("p", o.review_required ? t("svc.submit.review") : t("svc.submit.final"), "muted small"),
    ],
    (b, err) => {
      const problem = checks.problems();
      if (problem) {
        err.textContent = problem;
        return;
      }
      return onSubmit(b, err, {
        performed_on: performed.value,
        work_done: work.value.trim(),
        condition: condition.value as ObservedCondition,
        checklist: checks.value(),
        defects: defects.value.trim(),
        parts_text: parts.value.trim(),
        minutes: minutes.value ? Number(minutes.value) : null,
        follow_up: follow.value.trim(),
      });
    },
  );
}

/** A button that first asks for a text ("What is blocking the work?"), then acts. */
export function askThen(text: string, question: string, opts: { testid: string; required: boolean; cls?: string; confirmText?: string }, onOk: (b: HTMLButtonElement, err: HTMLElement, answer: string) => unknown): HTMLElement {
  const wrap = el("div", undefined, "svc-ask");
  wrap.dataset.testid = opts.testid;
  const open = button(text, () => {
    const area = textArea("", { max: 2000 });
    area.setAttribute("aria-label", question);
    const err = el("p", undefined, "form-error");
    err.setAttribute("role", "alert");
    const ok = button(opts.confirmText ?? text, () => {
      if (opts.required && !area.value.trim()) {
        err.textContent = t("svc.textRequired");
        return;
      }
      return onOk(ok, err, area.value.trim()) as void;
    }, "btn primary small");
    const box = el("div", undefined, "status-comment");
    box.setAttribute(DRAFT, "");
    box.append(el("span", question, "small"), area, ok, button(t("svc.cancel"), () => wrap.replaceChildren(open), "btn small"), err);
    wrap.replaceChildren(box);
    area.focus();
  }, opts.cls ?? "btn");
  wrap.append(open);
  return wrap;
}
