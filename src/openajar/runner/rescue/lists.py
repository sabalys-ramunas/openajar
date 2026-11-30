"""List fixes: when an extract's records stop passing its checks, the node finds the list again on its own.

A locator rescue answers "where is the element now?" with a brief and a rescuer. A list has its own proof: the
step's checks (runner.extracting): at least `min_items` records, every `required` field there, every value
fitting its field's `pattern` and `format`. So the node answers it itself, with no model and nobody asked
(docs/design/rescue.md 13, D6), in this order:

1. **A slower page.** No shape read any record (the list is not there yet): the shapes are read again for
   longer, up to LONGER_WAIT_MS more and never past MAX_EXTRACT_WAIT_MS in all. When they pass, the lesson is
   `set_extract_wait`: the step's `timeout_ms` raised to what the page took, rounded up, bounded.
2. **A list that changed.** The page's outline is read once, the shapes it repeats are found in pure Python
   (runner.siteapis.discover, the same reading site_api_discover does) and each of the step's fields is matched
   to one of a shape's (by name, role, kind and its values fitting the field's checks), or kept where it was. Up
   to MAX_TRIES shapes are read through the flow driver, as the step reads; the first whose records pass the
   checks is the lesson `add_list_alternate`. A single record (an article's page) is found again inside the
   element that holds it, field by field. A step that reads further pages also tries the page's own "next" link.
3. **A list that loads as the reader scrolls.** Every record fits, there are only too few: a step that reads only
   its first screen learns to scroll (`set_extract_scroll`), and a step whose next link is gone from its first
   page (paging stopped) learns its own shape scrolling in place of the link (`add_list_alternate` with the
   shape's `scroll`, at most as many loads as it read pages), so its `more` and its checks stay as they were.

What holds it to the rules (docs/design/rescue.md 2), each with a test in tests/unit/test_flow_lists.py:

- **Only a read.** A list is fixed only in a flow that publishes nothing (its effective effect is read: no
  input step anywhere, an interruption's included), so a fix cannot make anything happen twice or post
  anything. It never clicks, types or leaves the flow's site: it reads the page and the outline.
- **The checks are the proof, and a fix cannot touch them.** A lesson says where the records are (a shape:
  runner.listshape) or how long to wait, never what a record must be. `patch.check_fix_scope` refuses any other
  change to an extract step. A step without checks (`ExtractStep.checked`: at least one record, a field that must
  be there) is never fixed, because nothing would prove the fix. A repair is `proven` only when its run ends
  `succeeded_verified`, which for a read flow means every list it returns passed its checks.
- **Added next to the old.** A shape is an alternate after the step's own and the ones it has, so a page that
  shows the old markup again still reads (rescue.md 1, item 6), and at most MAX_LIST_ALTERNATES.
- **Bounded.** One lesson per step per run, LESSONS_PER_RUN per run, MAX_TRIES shapes each, the wait bounded.
- **Page text is data.** Shapes come from discover, which names fields and anchors only through plain labels.
  What a run shows names records and fields, never a value.
- **The run's own switch.** A run with rescue `off`, a try, a run on a challenge page (any signal) or a
  connector run learns nothing: it fails as before.

Every lesson reaches the run's patch and becomes a repair (`flow_repairs`, the flow's git file), accepted as a
new version on its own when proven, like any rescue's (rescue_accept).
"""

from __future__ import annotations

import logging
import math
import re
from typing import TYPE_CHECKING, Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

from pydantic import AfterValidator, Field

from openajar.core.locator import Locator, StrictModel
from openajar.core.models import Effect, Signal
from openajar.runner.listshape import (
    MAX_EXTRACT_WAIT_MS,
    MAX_LIST_ALTERNATES,
    MAX_SCROLLS,
    ListMore,
    ListShape,
    ShapeField,
    shape_of,
)
from openajar.runner.owner import TRY_SOURCE
from openajar.runner.steps import ExtractField, ExtractStep, static_path, steps_effect

if TYPE_CHECKING:
    from openajar.runner.execution import ExecState
    from openajar.runner.extracting import ListRead

log = logging.getLogger("openajar.runner")

LONGER_WAIT_MS = 12_000
LESSONS_PER_RUN = 3
MAX_TRIES = 6
CODE = "extract_check_failed"
_PATH_RE = re.compile(r"^\d{1,3}(?:\.(?:then|else|steps|before)\.\d{1,3})*$")
NEXT_WORDS = re.compile(r"^\W*(next|older|more|next page|older (posts|stories|entries)|load more|show more|"
                        r"kitas|toliau|weiter|suivant|siguiente)\b|^\W*[›»→>]+\W*$", re.IGNORECASE)
INLINE = ("link", "strong", "emphasis", "time", "status", "note", "text")
BLOCK = ("paragraph", "blockquote", "cell", "gridcell", "definition", "caption", "term", "heading")
TEXT_ROLES = ("heading", "paragraph", "time", "strong", "emphasis", "blockquote", "cell", "gridcell", "status",
              "note", "caption", "term", "definition", "text")


# ---------------------------------------------------------------- the operations (patch.py applies them)


def _step_path(value: str) -> str:
    path = static_path(value.strip())
    if not _PATH_RE.fullmatch(path):
        raise ValueError(f"{value!r} is not a step path like '3' or '4.steps.1'")
    return path


ListPath = Annotated[str, AfterValidator(_step_path)]


class AddListAlternate(StrictModel):
    """`shape` joins the extract's alternates, after its own shape and the ones there."""

    op: Literal["add_list_alternate"]
    path: ListPath
    shape: ListShape


class SetExtractWait(StrictModel):
    """The extract at `path` reads again for up to `timeout_ms` until its records pass (only ever longer)."""

    op: Literal["set_extract_wait"]
    path: ListPath
    timeout_ms: int = Field(ge=1, le=MAX_EXTRACT_WAIT_MS)


class SetExtractScroll(StrictModel):
    """The extract at `path`, which read no further than its first screen, scrolls its last record into view
    `scroll` times for the page to load more (`more: {"scroll": n}`)."""

    op: Literal["set_extract_scroll"]
    path: ListPath
    scroll: int = Field(ge=1, le=MAX_SCROLLS)


LIST_OPS = ("add_list_alternate", "set_extract_wait", "set_extract_scroll")
SCROLLS = 5


class ListOpRefused(Exception):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason, self.message = reason, message


def apply_list_op(step: dict[str, Any], op: AddListAlternate | SetExtractWait | SetExtractScroll, where: str) -> None:
    """Change the extract step `step` (a canonical dict) in place, or raise ListOpRefused."""
    if step.get("type") != "extract":
        raise ListOpRefused("wrong_step", f"{where}: step {op.path} is a {step.get('type')}, and a list fix changes "
                                          "only an extract")
    if isinstance(op, SetExtractScroll):
        if step.get("more"):
            raise ListOpRefused("duplicate", f"{where}: step {op.path} reads further pages already")
        step["more"] = {"scroll": op.scroll}
        return
    if isinstance(op, SetExtractWait):
        if op.timeout_ms <= int(step.get("timeout_ms") or 0):
            raise ListOpRefused("duplicate", f"{where}: step {op.path} waits that long already")
        step["timeout_ms"] = op.timeout_ms
        return
    shape = op.shape.model_dump(mode="json", by_alias=True, exclude_none=True)
    names = set(step.get("fields") or {})
    if set(shape["fields"]) != names:
        raise ListOpRefused("invalid", f"{where}: the shape names other fields than step {op.path} declares")
    alts = list(step.get("alternates") or [])
    if shape in alts or shape == _primary(step):
        raise ListOpRefused("duplicate", f"{where}: step {op.path} already reads its list this way")
    if len(alts) >= MAX_LIST_ALTERNATES:
        raise ListOpRefused("limit", f"{where}: step {op.path} already has {MAX_LIST_ALTERNATES} other shapes")
    step["alternates"] = [*alts, shape]


def _primary(step: dict[str, Any]) -> dict[str, Any]:
    return shape_of(ExtractStep.model_validate(step)).model_dump(mode="json", by_alias=True, exclude_none=True)


def same_extract(a: dict[str, Any], b: dict[str, Any], path: str) -> str | None:
    """Why `b` is more than a list fix of extract `a` (check_fix_scope), or None: only alternates added at the end
    and a longer timeout_ms, bounded. Every check (fields, min_items, max_items, save_as, more) stays."""
    loose = ("alternates", "timeout_ms", "before", *(("more",) if _scroll_added(a, b) else ()))
    rest_a = {k: v for k, v in a.items() if k not in loose}
    rest_b = {k: v for k, v in b.items() if k not in loose}
    if rest_a != rest_b:
        changed = sorted(k for k in set(rest_a) | set(rest_b) if rest_a.get(k) != rest_b.get(k))
        return f"a fix cannot change {', '.join(changed)} of step {path} (extract): its checks are its proof"
    had, has = a.get("alternates") or [], b.get("alternates") or []
    if has[:len(had)] != had:
        return f"a fix adds shapes after those of step {path} and never changes or removes one"
    if int(b.get("timeout_ms") or 0) < int(a.get("timeout_ms") or 0):
        return f"a fix never shortens the wait of step {path}"
    return None


def _scroll_added(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """A step that read only its first screen now scrolls for more, bounded: where to look, not what a record is."""
    more = b.get("more") or {}
    return not a.get("more") and set(more) == {"scroll"} and 1 <= int(more["scroll"]) <= MAX_SCROLLS


def describe(op: Any) -> str:
    if getattr(op, "op", None) == "set_extract_scroll":
        return f"step {op.path} scrolls {op.scroll} times for more records"
    if getattr(op, "op", None) == "set_extract_wait":
        return f"step {op.path} waits up to {op.timeout_ms // 1000} s for its records"
    if getattr(op.shape, "scroll", None):
        return (f"step {op.path} also reads its list as {op.shape.items.describe()}, loading more as it scrolls "
                f"(at most {op.shape.scroll} times)")
    return f"step {op.path} also reads its list as {op.shape.items.describe()}"


# ---------------------------------------------------------------- the run's lessons, into its patch


def merge_lessons(run: Any, lessons: list[dict[str, Any]] | None) -> None:
    """A run's lessons go into its patch (so a resume and a retry run the fixed list) and its rescue history (so
    the repairs service keeps each as a repair when the run ends, rescue.waiting._rescued_run_ended)."""
    if not lessons:
        return
    patch = dict(run.patch or {"flow": run.flow_id, "base": run.flow_version, "ops": []})
    have = list(patch.get("ops") or [])
    new = [entry["op"] for entry in lessons if entry["op"] not in have]
    if not new:
        return
    patch["ops"] = [*have, *new]
    state = dict(run.rescue or {})
    history = list(state.get("history") or [])
    for entry in lessons:
        if entry["op"] in new:
            history.append({"n": f"L{len(history) + 1}", "path": entry["op"]["path"], "brief": entry["brief"],
                            "fix": {"kind": "learned", "by": "node", "ops": [entry["op"]]}})
    state["history"] = history
    state.setdefault("by", {"kind": "node", "id": "lists"})
    run.patch, run.rescue = patch, state


# ---------------------------------------------------------------- learning


def may_learn(ex: Any, step: ExtractStep, path: str, state: ExecState) -> bool:
    if state.flow.connector is not None or not step.checked or state.driver is None or state.journal is None:
        return False
    if state.run.source == TRY_SOURCE or len(state.lessons) >= LESSONS_PER_RUN:
        return False
    if static_path(path) in state.learned or any(e["op"]["path"] == static_path(path) for e in state.lessons):
        return False
    effect, _ = steps_effect(state.flow.steps, owner_saved=state.owner_saved, interruptions=state.flow.interruptions)
    if effect != Effect.READ:
        return False
    gate = getattr(ex, "rescue_gate", None)
    return gate is not None and bool(gate(state.run))


async def learn(ex: Any, step: ExtractStep, path: str, state: ExecState, failed: ListRead,
                start: str) -> ListRead | None:
    """A passing read with a lesson kept in `state`, or None (the step fails as it did)."""
    if not may_learn(ex, step, path, state):
        return None
    d: Any = state.driver
    try:
        if await d.signal() != Signal.OK:
            return None  # a challenge stops the work: nothing is learned past it
    except Exception:
        log.debug("no signal read before a list fix", exc_info=True)
    shapes = [shape_of(step), *(step.alternates or [])]
    if failed.total == 0 and not failed.items:  # nothing there yet: a page that is slower than it was
        got = await _wait_longer(ex, step, path, state, shapes, start)
        if got is not None:
            return got
    too_few = bool(failed.items) and all(p.startswith("found ") for p in failed.problems)
    if too_few and step.more is None:
        got = await _scroll_more(ex, step, path, state, start)  # every record fits, there are only too few
        if got is not None:
            return got
    if too_few and step.more is not None and step.more.next is not None and failed.pages == 1:
        got = await _scrolled_shape(ex, step, path, state, start)  # paging stopped on the first page
        if got is not None:
            return got
    return await _new_shape(ex, step, path, state, failed, start)


async def _scrolled_shape(ex: Any, step: ExtractStep, path: str, state: ExecState, start: str) -> ListRead | None:
    """Too few records on the first page and no next page to follow: the list may load more as the reader
    scrolls now. The step's own shape that scrolls in place of its next link, up to as many loads as it read pages,
    is an alternate, so the step's `more` and every check stay as they were."""
    pages = step.more.max_pages if step.more is not None and step.more.max_pages else SCROLLS
    shape = shape_of(step).model_copy(update={"next": None, "scroll": min(MAX_SCROLLS, pages)})
    if shape in (step.alternates or []):
        return None
    got = await ex._read_list(step, shape, state, start)
    if not got.ok:
        return None
    state.learned[static_path(path)] = shape
    _keep(state, step, path, AddListAlternate(op="add_list_alternate", path=path, shape=shape),
          f"{len(got.items)} records once the page was scrolled, with no next page to follow", got.url)
    return got


async def _scroll_more(ex: Any, step: ExtractStep, path: str, state: ExecState, start: str) -> ListRead | None:
    """Too few records and nothing wrong with them: the page may load more as the reader scrolls."""
    trial = step.model_copy(update={"more": ListMore(scroll=SCROLLS)})
    got = await ex._read_list(trial, shape_of(step), state, start)
    if not got.ok:
        return None
    _keep(state, step, path, SetExtractScroll(op="set_extract_scroll", path=path, scroll=SCROLLS),
          f"{len(got.items)} records once the page was scrolled", got.url)
    return got


async def _wait_longer(ex: Any, step: ExtractStep, path: str, state: ExecState, shapes: list[ListShape],
                       start: str) -> ListRead | None:
    had = step.timeout_ms or 0
    budget = min(MAX_EXTRACT_WAIT_MS - had, LONGER_WAIT_MS)
    if budget <= 0:
        return None
    t0 = ex.clock.monotonic()
    deadline = t0 + budget / 1000
    while ex.clock.monotonic() < deadline:
        await ex.clock.sleep(ex.poll_s)
        for shape in shapes:
            got = await ex._read_list(step, shape, state, start)
            if got.ok:
                took_ms = had + (ex.clock.monotonic() - t0) * 1000
                wait = min(MAX_EXTRACT_WAIT_MS, max(had + 1000, math.ceil(took_ms * 1.5 / 1000) * 1000))
                _keep(state, step, path, SetExtractWait(op="set_extract_wait", path=path, timeout_ms=wait),
                      f"the records came after {int(took_ms) // 1000} s", got.url)
                return got
    return None


async def _new_shape(ex: Any, step: ExtractStep, path: str, state: ExecState, failed: ListRead,
                     start: str) -> ListRead | None:
    d: Any = state.driver
    try:
        outline = await d.outline()
        url = await d.current_url()
    except Exception:
        log.info("run %s: no outline for a list fix", state.run.id, exc_info=True)
        return None
    known = [shape_of(step), *(step.alternates or [])]
    bad = {m.group(1) for p in failed.problems if (m := re.match(r"item \d+ (\w+):", p))}
    for shape in proposals(step, outline, url, bad=bad or None)[:MAX_TRIES]:
        if shape in known:
            continue
        got = await ex._read_list(step, shape, state, start)
        if got.ok:
            state.learned[static_path(path)] = shape
            _keep(state, step, path, AddListAlternate(op="add_list_alternate", path=path, shape=shape),
                  "; ".join(failed.problems[:3]), got.url)
            return got
    return None


def _keep(state: ExecState, step: ExtractStep, path: str, op: Any, found: str, url: str) -> None:
    dumped = op.model_dump(mode="json", by_alias=True, exclude_none=True)
    brief = {"step": {"path": static_path(path), "type": "extract", "locator_text": step.items.describe()},
             "error": {"code": CODE, "found": found[:200]}, "url": state.scrub(url)}
    state.lessons.append({"op": state.scrub(dumped), "brief": state.scrub(brief)})


# ---------------------------------------------------------------- shapes from the page, in pure Python


def proposals(step: ExtractStep, outline: str, url: str, *, bad: set[str] | None = None) -> list[ListShape]:
    """Shapes worth reading through the driver, best first: lists the page repeats with the step's fields matched
    to theirs, the record found again inside its element (one record), and the step's own shape with another
    "next" link."""
    from openajar.runner.siteapis.discover import discover

    out: list[ListShape] = []
    page = _https(url)
    found = discover(_https_links(outline), page).get("candidates") or []
    for cand in found:
        shape = _mapped(step, cand)
        if shape is not None and shape not in out:
            out.append(shape)
    out = [*_narrowed(step, outline), *[s for s in out if s not in _narrowed(step, outline)]]
    if step.max_items == 1 or not out:
        out += [s for s in _one_record(step, outline, bad) if s not in out]
    if step.more is not None and step.more.next is not None:
        base = shape_of(step)
        out += [base.model_copy(update={"next": nxt}) for nxt in next_links(outline)
                if base.model_copy(update={"next": nxt}) not in out]
    return out


def _https(url: str) -> str:
    """discover reads https links only (a site API's rule); a list fix reads the flow's own site, http too."""
    parts = urlsplit(url)
    return urlunsplit(("https", *parts[1:])) if parts.scheme == "http" else url


def _https_links(outline: str) -> str:
    return re.sub(r"(/url: ['\"]?)http://", r"\1https://", outline)


def _kind(f: ExtractField) -> str:
    if f.attr == "href" or f.format == "uri":
        return "link"
    if f.attr is not None:
        return "attr"
    return "text"


def _fits(f: ExtractField, values: list[Any]) -> bool:
    """Do the sample values fit the field's own checks (pattern, format, capture)? Unknown samples fit."""
    from openajar.runner.readvalues import typed_value

    seen = [v for v in values if v]
    if not seen:
        return not f.required
    shape = f.model_copy(update={"host": None})
    for v in seen:
        value, _, problem = typed_value(v, shape, "https://x.invalid/")
        if problem is not None or value in (None, ""):  # a capture that finds nothing fits nothing
            return False
    return True


def _mapped(step: ExtractStep, cand: dict[str, Any]) -> ListShape | None:
    """The step's fields matched one to one to a candidate's, or None when a required field finds no match."""
    rows = (cand.get("sample") or {}).get("rows") or []
    specs: dict[str, dict[str, Any]] = cand.get("fields") or {}
    taken: set[str] = set()
    fields: dict[str, ShapeField] = {}
    for name, f in sorted(step.fields.items(), key=lambda kv: not kv[1].required):
        best, score = None, 0.0
        for cname, spec in specs.items():
            if cname in taken:
                continue
            s = _score(name, f, cname, spec, [r.get(cname) for r in rows])
            if s > score:
                best, score = cname, s
        if best is None:
            if f.required:
                return None
            fields[name] = ShapeField(locator=f.locator, attr=f.attr, read=f.read, past=f.past)  # kept where it was
            continue
        taken.add(best)
        spec = specs[best]
        loc = Locator.model_validate(spec["locator"]) if spec.get("locator") else None
        fields[name] = ShapeField(locator=loc, attr=spec.get("attr"), read=None if spec.get("attr") else
                                  (f.read if f.read in ("text", "own_text") else "text"))
    items = Locator.model_validate(cand["items"])
    return ListShape(items=items, pick=cand.get("pick"), fields=fields)


def _score(name: str, f: ExtractField, cname: str, spec: dict[str, Any], values: list[Any]) -> float:
    ckind = "link" if spec.get("attr") == "href" else ("attr" if spec.get("attr") else "text")
    if ckind != _kind(f):
        return 0.0
    if spec.get("locator") is None and f.locator is not None and not f.capture:
        return 0.0  # the item's whole text: only for a field that keeps its own part of it (a date by its capture)
    if not _fits(f, values):
        return 0.0
    s = 1.0
    if cname == name or cname.rstrip("_0123456789") == name.rstrip("_0123456789"):
        s += 3.0
    old_role = f.locator.role if f.locator is not None else None
    new_role = (spec.get("locator") or {}).get("role")
    if old_role and old_role == new_role:
        s += 2.0
    if f.pattern or f.format or f.capture:
        s += 1.0  # its values fit what the field says a value is
    return s


def _narrowed(step: ExtractStep, outline: str) -> list[ListShape]:
    """A list that grew rows of another kind (a sponsored row between the stories): the step's own items narrowed to
    the element most of them hold (an article in each list item), where the new rows hold none. The fields stay
    where they were: inside that element."""
    from collections import Counter

    from openajar.node.locate import AnchorProblem, Outline, OutlineCannotTell, matches_in

    page = Outline.parse(outline)
    try:
        items = matches_in(page, step.items.model_copy(update={"nth": None}))
    except (AnchorProblem, OutlineCannotTell):
        return []
    held: list[str | None] = []
    for i in items:
        kids = [j for j in page.descendants(i) if page.nodes[j].parent == i and page.nodes[j].role]
        held.append(page.nodes[kids[0]].role if len(kids) == 1 else None)
    counts = Counter(r for r in held if r and r not in ("generic", "text", "none"))
    if not counts:
        return []
    role, n = counts.most_common(1)[0]
    if n == len(items) or n < max(1, step.min_items or 1):
        return []  # every row holds one (nothing new among them), or too few would be left
    narrowed = Locator(role=role, within=step.items.within) if step.items.within else Locator(role=role)
    base = shape_of(step)
    return [base.model_copy(update={"items": narrowed, "pick": "outermost"})]


def _one_record(step: ExtractStep, outline: str, bad: set[str] | None = None) -> list[ListShape]:
    """One record (an article's page): the step's item where it still is (else the page's main or article). The
    fields that failed (`bad`; all, when no field is named) are found again inside it, each on an element no other
    field reads and whose words are not another field's, by role, its values checked against the field; the
    others stay where they were."""
    from openajar.node.locate import AnchorProblem, Outline, OutlineCannotTell, matches_in

    page = Outline.parse(outline)
    holders: list[Locator] = []
    for loc in (step.items, Locator(role="article"), Locator(role="main")):
        try:
            if len(matches_in(page, loc)) == 1 and loc not in holders:
                holders.append(loc)
        except (AnchorProblem, OutlineCannotTell):
            continue
    out: list[ListShape] = []
    for holder in holders:
        idx = matches_in(page, holder)[0]
        inside = [page.nodes[i] for i in page.descendants(idx)]
        redo = set(step.fields) if not bad else bad & set(step.fields)
        taken = {_words_at(page, idx, f) for n, f in step.fields.items() if n not in redo} - {""}
        fields: dict[str, ShapeField] = {}
        for name, f in step.fields.items():
            found = _find_field(f, page, inside, taken, title=_titled(name)) if name in redo else None
            if found is not None:
                taken.add(found[1])
                fields[name] = found[0]
            else:
                fields[name] = ShapeField(locator=f.locator, attr=f.attr, read=f.read, past=f.past)
        from openajar.runner.listanchors import anchors

        fresh = anchors(page, [idx], {n: fields[n] for n in fields})  # a field found again by its place keeps its
        for name in redo & set(fresh):                                   # own anchors from the page as it is now
            fields[name] = fields[name].model_copy(update={"past": fresh[name]})
        out.append(ListShape(items=holder, fields=fields))
    return out


def _titled(name: str) -> bool:
    return name.rstrip("_0123456789") in ("title", "headline", "name", "heading", "subject")


def _words_at(page: Any, holder: int, f: ExtractField) -> str:
    """What a field that still works reads in the record now, to keep a re-found field off the same words."""
    from openajar.runner.listpropose import _field_value

    value = _field_value(page, holder, f.model_dump(exclude_none=True)) if f.locator is not None else None
    return " ".join(str(value or "").split())


def _find_field(f: ExtractField, page: Any, inside: list[Any], taken: set[str], *,
                title: bool) -> tuple[ShapeField, str] | None:
    """(where, its words) for the first element inside the record whose text fits the field and is no other field's:
    its own role first, then text roles. A heading stands only for a field named like a title."""
    if _kind(f) != "text":
        return None
    old = f.locator.role if f.locator is not None else None
    order = [*INLINE, *BLOCK] if old in INLINE else [*BLOCK, *INLINE]  # a name in a byline stays a short line
    roles = [r for r in ([old] if old else []) + order if r and (r != "heading" or title or r == old)]
    for role in dict.fromkeys(roles):
        same = [n for n in inside if n.role == role]
        for nth, node in enumerate(same):
            from openajar.runner.listpropose import _value

            words = _value(page, node.index)
            if words and words not in taken and not any(words in t or t in words for t in taken) and _fits(f, [words]):
                loc = Locator(role=role) if len(same) == 1 else Locator(role=role, nth=nth)
                return ShapeField(locator=loc, read="text"), words
    return None


def next_links(outline: str) -> list[Locator]:
    """Links whose name reads as "the next page", in the page's order, by name (and place when it repeats)."""
    from openajar.node.locate import Outline

    page = Outline.parse(outline)
    links = [n for n in page.nodes if n.role == "link" and n.name and NEXT_WORDS.search(n.name)]
    out: list[Locator] = []
    for n in links[:3]:
        same = [m for m in page.nodes if m.role == "link" and m.name == n.name]
        loc = Locator(role="link", name=n.name)
        out.append(loc if len(same) == 1 else loc.model_copy(update={"nth": same.index(n)}))
    return out
