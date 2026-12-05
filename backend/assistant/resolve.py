"""Target resolution for operational drafts (v0.5.0 CP3.1, ADR-005 §10): which task, element, material or worker the
user's words name, decided by the server in the user's own authorized scope, never by the model.

Order for a task: a reference shown in the previous answer (T2) or a pronoun for it ("it", "sen"); an exact title
in the words (case-insensitive, whole words); then a word search with the Finnish aliases of terms.py, first with
every word, then without generic work words ("install", "asennus"). For an element: the selected element ("the
selected door", "valitulle ovelle"); an element reference; an exact element name; a word search on element names.

One match resolves; two to MAX_CANDIDATES give the user a bounded list to choose from (only records they may see);
more asks them to be more specific; none is "not found among what you can see". The model never chooses between
equally plausible targets, and nothing outside the user's scope is ever named, not even to explain a refusal.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.contrib.auth import get_user_model
from rest_framework.exceptions import PermissionDenied

from bim.models import ElementSnapshot
from logistics.models import TaskMaterialRequirement
from projects.models import ProjectMembership
from tasks.api import scope_for
from tasks.models import Task

from . import lexicon, terms
from .lexicon import norm
from .tools import RunContext

Role = ProjectMembership.Role
RS = TaskMaterialRequirement.Status
MAX_CANDIDATES = 5
MAX_SCAN = 2000  # titles or names compared in Python (exact-title matching); the word search runs in the database

OK, CHOOSE, NOT_FOUND, TOO_MANY, MISSING = "ok", "choose", "not_found", "too_many", "missing"

PRONOUNS = {"it", "its", "this", "that", "this task", "that task", "this one", "that one", "the task", "them",
            "these", "those", "they", "se", "sen", "sitä", "tämä", "tämän", "tätä", "tuo", "tuon", "tämä tehtävä",
            "tämän tehtävän", "ne", "niiden", "nämä", "noiden"}  # fmt: skip
SELECTED = re.compile(r"^selected$|\bselected\b|\bvalit\w*|\b(this|that) (door|window|element|wall|one|light|"
                      r"socket|column|slab|object)\b|\btä(mä|lle|hän|ssä|stä|män)\b|\bkyseise\w*")  # fmt: skip
NOISE = {"task", "tasks", "my", "the", "a", "an", "of", "for", "to", "on", "in", "own", "job", "jobs", "please",
         "tehtävä", "tehtävän", "tehtävää", "tehtäväni", "tehtävälle", "tehtävästä", "tehtävässä", "tehtävät",
         "minun", "oma", "omaa", "oman", "työ", "työtä", "työn", "element", "elementti", "elementin",
         "elementille"}  # fmt: skip
GENERIC = {
    "install",
    "installation",
    "installing",
    "mount",
    "mounting",
    "fit",
    "fitting",
    "work",
    "asennus",
    "asennuksen",
    "asennusta",
    "asennustehtävä",
    "asennustehtävän",
    "asenna",
    "asentaminen",
    "asennettava",
}


@dataclass
class Resolution:
    state: str
    pk: str | None = None
    source: str = "user"  # provenance of the target: user, selection, record
    candidates: list[str] = field(default_factory=list)  # database ids, in a stable order


def _clean_words(words: str | None) -> str:
    return norm(words)


def _contained(needle: str, hay: str) -> bool:
    """needle's tokens appear in hay's tokens, contiguous and in order."""
    n, h = needle.split(), hay.split()
    return bool(n) and any(h[i : i + len(n)] == n for i in range(len(h) - len(n) + 1))


def _code_with_ending(code: str, words: str) -> bool:
    """A product code with a Finnish case ending or a compound word attached by a hyphen or colon
    ("HINGE-EI30-saranaa", "BOLT-M12:ta")."""
    return (
        bool(code)
        and " " not in code
        and any(
            t.startswith(code) and len(t) > len(code) + 1 and t[len(code)] in "-:" and t[len(code) + 1 :].isalpha()
            for t in words.split()
        )
    )


def _exact(words: str, items: list[tuple[str, str]]) -> list[str]:
    """Ids whose name is contained in the words; only the longest such names (a title inside another loses)."""
    hits = [(pk, norm(name)) for pk, name in items if name and _contained(norm(name), words)]
    if not hits:
        return []
    longest = max(len(n.split()) for _, n in hits)
    return [pk for pk, n in hits if len(n.split()) == longest]


# How many, not which: the extraction may give the material with its quantity ("kuusi saranaa", "6 hinges").
QUANTITY_WORDS = {w for w in lexicon.NUMBER_WORDS if " " not in w} | {
    "pcs", "pc", "piece", "pieces", "kpl", "kappale", "kappaletta", "kappaleen", "x"}  # fmt: skip
_AMOUNT = re.compile(r"\d+(?:[.,]\d+)?(?:kpl|pcs|x)?")


def _singular(word: str) -> tuple[str, ...]:
    """An English plural also matches its singular here ("hinges" a "Certified fire door hinge")."""
    w = word.lower()
    if len(w) < 4 or not w.endswith("s") or w.endswith("ss"):
        return ()
    return (w[:-1], w[:-2]) if w.endswith("es") else (w[:-1],)


def _search_words(words: str, drop: set[str], numbers: bool = False) -> str:
    return " ".join(w for w in words.split() if w not in drop and not (numbers and _AMOUNT.fullmatch(w)))


def _pick(pks: list[str], source: str = "user") -> Resolution:
    pks = list(dict.fromkeys(pks))
    if len(pks) == 1:
        return Resolution(OK, pks[0], source)
    if not pks:
        return Resolution(NOT_FOUND)
    if len(pks) <= MAX_CANDIDATES:
        return Resolution(CHOOSE, candidates=pks)
    return Resolution(TOO_MANY, candidates=pks[:MAX_CANDIDATES])


# --- tasks --------------------------------------------------------------------------------------------------------


def task_scope(ctx: RunContext, kind: str):
    """The tasks this user may name for this kind of operation (an authorized queryset), or None."""
    if kind == "reserve_material":  # Logistics and owners: the tasks with an active material requirement
        return Task.objects.filter(
            project=ctx.project,
            pk__in=TaskMaterialRequirement.objects.exclude(status=RS.CANCELLED).values("task_id"),
        )
    try:
        _, scope = scope_for(ctx.user, ctx.project)  # a worker: own tasks only
    except PermissionDenied:
        return None
    return scope


def resolve_task(ctx: RunContext, words: str | None, scope, refs: list[str]) -> Resolution:
    w = _clean_words(words)
    if not w:
        return Resolution(MISSING)
    in_scope = set(map(str, scope.values_list("pk", flat=True)[:MAX_SCAN]))
    # A reference from the previous answer, or a pronoun for it.
    if re.fullmatch(r"t[1-9]\d{0,3}", w):
        pk = ctx.handles.resolve(w.upper(), "T")
        return Resolution(OK, pk, "user") if pk and pk in in_scope else Resolution(NOT_FOUND)
    if w in PRONOUNS:
        shown = [ctx.handles.resolve(r, "T") for r in refs if r.startswith("T")]
        shown = [pk for pk in shown if pk and pk in in_scope]
        res = _pick(shown, "user")
        return res if res.state != NOT_FOUND else Resolution(MISSING)
    items = [(str(pk), title) for pk, title in scope.order_by("created_at").values_list("pk", "title")[:MAX_SCAN]]
    exact = _exact(w, items)
    if exact:
        return _pick(exact)
    for drop in (NOISE, NOISE | GENERIC):
        query = _search_words(w, drop)
        if not query:
            continue
        groups = terms.word_groups(query)
        if not groups:
            continue
        found = [str(pk) for pk in scope.filter(terms.q_filter(groups, "title")).order_by("created_at")
                 .values_list("pk", flat=True)[: MAX_CANDIDATES + 1]]  # fmt: skip
        if found:
            return _pick(found)
    return Resolution(NOT_FOUND)


# --- elements -----------------------------------------------------------------------------------------------------


def _snapshots(ctx: RunContext):
    return ElementSnapshot.objects.filter(version__in=ctx.usable_versions(), is_spatial=False, is_opening=False)


def resolve_element(ctx: RunContext, words: str | None, viewer: dict | None) -> Resolution:
    w = _clean_words(words)
    if not w:
        return Resolution(MISSING)
    if SELECTED.search(w):
        selected = (viewer or {}).get("selected_element")
        if not selected:
            return Resolution(MISSING)  # "the selected door" with nothing selected: ask the user to select it
        return Resolution(OK, ctx.handles.resolve(selected["element"], "E"), "selection")
    if re.fullmatch(r"e[1-9]\d{0,3}", w):
        pk = ctx.handles.resolve(w.upper(), "E")
        return Resolution(OK, pk, "user") if pk else Resolution(NOT_FOUND)
    snaps = _snapshots(ctx)
    items = [(str(o), n) for o, n in snaps.order_by("name").values_list("bim_object_id", "name")[:MAX_SCAN]]
    exact = _exact(w, items)
    if exact:
        return _pick(exact)
    for drop in (NOISE, NOISE | GENERIC):
        query = _search_words(w, drop)
        groups = terms.word_groups(query) if query else []
        if groups:
            found = [str(o) for o in snaps.filter(terms.q_filter(groups, "name")).order_by("name")
                     .values_list("bim_object_id", flat=True)[: MAX_CANDIDATES + 1]]  # fmt: skip
            if found:
                return _pick(found)
    return Resolution(NOT_FOUND)


# --- materials (among the task's own active requirements) --------------------------------------------------------


def resolve_requirement(task_pk, words: str | None) -> Resolution:
    reqs = list(TaskMaterialRequirement.objects.filter(task_id=task_pk).exclude(status=RS.CANCELLED)
                .select_related("material").order_by("created_at"))  # fmt: skip
    if not reqs:
        return Resolution(NOT_FOUND)
    w = _clean_words(words)
    if w:
        by_code = [str(r.pk) for r in reqs if _contained(norm(r.material.code), w) or _code_with_ending(
            norm(r.material.code), w)]  # fmt: skip
        if by_code:
            return _pick(by_code)
        groups = [
            (*g, *_singular(g[0])) for g in terms.word_groups(_search_words(w, NOISE | QUANTITY_WORDS, numbers=True))
        ]
        if groups:
            named = [str(r.pk) for r in reqs if terms.matches(groups, r.material.name, r.material.code,
                                                                r.material.category)]  # fmt: skip
            if named:
                return _pick(named)
            return Resolution(NOT_FOUND)
    if len(reqs) == 1:
        return Resolution(OK, str(reqs[0].pk), "record")
    return _pick([str(r.pk) for r in reqs])


# --- workers -------------------------------------------------------------------------------------------------------


def resolve_worker(ctx: RunContext, words: str | None) -> Resolution:
    """A worker of this project named by username in the words; Finnish case endings are allowed
    ("demo.electricianille")."""
    w = _clean_words(words)
    workers = list(get_user_model().objects.filter(project_memberships__project=ctx.project,
                                                   project_memberships__role=Role.WORKER)
                   .order_by("username").values_list("pk", "username"))  # fmt: skip
    hits = []
    for token in w.split():
        for pk, username in workers:
            u = username.lower()
            if token == u or (token.startswith(u) and len(token) - len(u) <= 6 and token[len(u)].isalpha()):
                hits.append(str(pk))
    if not hits:
        return Resolution(NOT_FOUND if w else MISSING)
    return _pick(hits)


def workers(ctx: RunContext) -> list[tuple[str, str]]:
    return [(str(pk), u) for pk, u in get_user_model().objects.filter(
        project_memberships__project=ctx.project, project_memberships__role=Role.WORKER
    ).order_by("username").values_list("pk", "username")[:MAX_CANDIDATES]]  # fmt: skip
