"""The extract step of a run: read a list's records, check them, and read further pages (runner.steps.ExtractStep).

A read is one shape (runner.listshape) on the page as it is: the primary (the step's own items and fields),
then each of its `alternates`, then what this run learned. The records of the first shape that passes the
step's checks are the step's result:

- every value fits its field's `pattern` and `format` (runner.readvalues.typed_value);
- a `required` field has a value in every record;
- there are at least `min_items` records (when the step has `more`, counted after the further pages).

With `timeout_ms` the shapes are read again until one passes or the time is up, so a list a script renders
late is waited for, as a wait_for waits for an element. A shape whose anchor is not on the page reads as no
records, never as an error of its own: the checks say what is wrong.

When no shape passes, a connector run fails `output_contract_violation` as before (its contract and health
decide). A plain flow's run fails `extract_check_failed`, unless the node can learn the list again
(runner.rescue.lists): then the learned shape or wait is used for the rest of the run, and the run's
`lessons` carry it as a patch operation, kept as a repair once the run ends (proven only when the run ends
verified, which for a read flow means every checked list passed).

What a run shows never holds a value the page gave: a problem names the record, the field and the kind of
problem ("item 3 date: is empty").
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from openajar.core.locator import Locator
from openajar.runner.execution import ExecState, StepFailure, guarded
from openajar.runner.listshape import ListShape, shape_of
from openajar.runner.readvalues import typed_value
from openajar.runner.steps import ExtractStep, static_path
from openajar.runner.util import url_problem

log = logging.getLogger("openajar.runner")

FIND_CODES = frozenset({"element_not_found", "ambiguous_locator"})
SCROLL_WAIT_S = 3.0  # how long a scroll waits for the page to add records
LAST_WAIT_S = 1.0    # after the last record came into view, before reading on down the page
DOWN_STEPS = 6       # scrolls on down the page for one load, at most
MAX_PROBLEMS = 10


@dataclass
class ListRead:
    """What one shape read: the typed records, how many the page had, and what failed the checks."""

    shape: ListShape
    items: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    clipped: bool = False
    problems: list[str] = field(default_factory=list)
    pages: int = 1
    url: str = ""
    missing: StepFailure | None = None  # the list's anchor was not on the page: the failure the read met

    @property
    def ok(self) -> bool:
        return not self.problems


def field_problems(step: ExtractStep, items: list[dict[str, Any]], start: int = 0) -> list[str]:
    """`required` fields with no value, by record (its place in the whole list) and field name, never the page's
    words."""
    required = [name for name, f in step.fields.items() if f.required]
    out: list[str] = []
    for k, rec in enumerate(items, start=start):
        for name in required:
            if rec.get(name) in (None, ""):
                out.append(f"item {k} {name}: is empty")
    return out


def count_problem(step: ExtractStep, items: list[dict[str, Any]], least: int | None = None) -> str | None:
    """Too few records: fewer than min_items, or than the run's `count` asked for ("the 12 newest")."""
    least = (step.min_items or 0) if least is None else least
    if len(items) < least:
        return f"found {len(items)} record{'s' if len(items) != 1 else ''}, at least {least} expected"
    return None


class ExtractingMixin:
    """The extract step of FlowExecutor (openajar.runner.executor)."""

    async def _extract(self, step: ExtractStep, state: ExecState, path: str = "") -> dict[str, Any]:
        d = state.driver
        if getattr(d, "extract_items", None) is None:
            raise StepFailure("unsupported", "this node's flow driver cannot extract records", acted=False)
        shapes = [shape_of(step), *(step.alternates or [])]
        learned = state.learned.get(static_path(path)) if path else None
        if learned is not None:
            shapes.append(learned)
        start = await d.current_url()
        deadline = self.clock.monotonic() + (step.timeout_ms or 0) / 1000
        first: ListRead | None = None
        while True:
            for k, shape in enumerate(shapes):
                got = await self._read_list(step, shape, state, start)
                if got.ok:
                    return self._extracted(step, got, state, matched=k)
                first = first or got
            if self.clock.monotonic() >= deadline:
                break
            await self.clock.sleep(self.poll_s)
        assert first is not None
        if path and state.flow.connector is None:
            from openajar.runner.rescue import lists

            got = await lists.learn(self, step, path, state, first, start)
            if got is not None:
                return self._extracted(step, got, state, matched=len(shapes))
        if first.missing is not None and step.min_items is None:
            raise first.missing  # no checks to say what is wrong: the anchor that is not there, as before
        raise self._check_failure(step, first, state)

    def _check_failure(self, step: ExtractStep, got: ListRead, state: ExecState) -> StepFailure:
        problems = got.problems[:MAX_PROBLEMS]
        if state.flow.connector is not None:  # the contract and health decide, as before
            return StepFailure("output_contract_violation", "extracted values do not match the connector's types (the "
                               f"site may have changed shape): {'; '.join(problems[:5])}", acted=False,
                               locator=step.items, found=problems)
        return StepFailure("extract_check_failed", f"the records read at {step.items.describe()} do not pass the step's "
                           f"checks (the page may have changed): {'; '.join(problems[:5])}", acted=False,
                           locator=step.items, expected=_expected(step), found=problems)

    def _extracted(self, step: ExtractStep, got: ListRead, state: ExecState, *, matched: int) -> dict[str, Any]:
        saved = {"items": got.items, "count": len(got.items), "total": got.total, "truncated": got.clipped}
        labels = {"untrusted": sorted(n for n, f in step.fields.items() if f.untrusted),
                  "private": sorted(n for n, f in step.fields.items() if f.private)}
        out: dict[str, Any] = {"url": got.url, "extracted": len(got.items), "total": got.total,
                               "vars": {step.save_as: saved}, "labels": {step.save_as: labels}}
        if got.pages > 1:
            out["pages"] = got.pages
        if matched:
            out["matched"] = matched  # 0 is the primary shape, n the nth alternate, past them what the run learned
        if step.checked:
            out["checked"] = True
        if got.clipped:
            out["truncated_vars"] = [step.save_as]
        return out

    # ------------------------------------------------------------ one shape

    async def _read_list(self, step: ExtractStep, shape: ListShape, state: ExecState, start: str) -> ListRead:
        """One shape: the first page, then further pages while the checks want more records."""
        d = state.driver
        if _address(await d.current_url()) != _address(start):  # an earlier shape paged on: back to the start
            await guarded(d.navigate(start), "act")
        got = await self._read_page(step, shape, state)
        scrolls = shape.scroll or (step.more.scroll if step.more is not None else None)
        if got.problems or (step.more is None and not scrolls):
            got.problems = got.problems or self._final_checks(step, got, state)
            return got
        if scrolls:
            await self._scroll_more(step, shape, state, got, scrolls)
        else:
            await self._page_more(step, shape, state, got)
        got.problems = self._final_checks(step, got, state)
        return got

    def _final_checks(self, step: ExtractStep, got: ListRead, state: ExecState | None = None) -> list[str]:
        least = step.min_items or 0
        if step.count is not None and state is not None:
            least = max(least, _most(step, state))  # the run asked for this many: fewer is not what it asked
        problem = count_problem(step, got.items, least)
        return [problem] if problem else []

    async def _read_page(self, step: ExtractStep, shape: ListShape, state: ExecState,
                         have: ListRead | None = None) -> ListRead:
        """The records one shape finds on the page now, typed and checked (all but the count)."""
        d = state.driver
        got = have or ListRead(shape=shape)
        fields = {}
        for name, f in step.fields.items():
            where = shape.fields[name]
            fields[name] = f.model_copy(update={"locator": self._loc(where.locator, state) if where.locator else None,
                                                "attr": where.attr, "read": where.read})
        loc = self._loc(shape.items, state)
        pick = {"pick": shape.pick} if shape.pick else {}
        room = _most(step, state) - len(got.items)
        try:
            rows, total = await guarded(d.extract_items(loc, fields, room, **pick), "find", loc)
        except StepFailure as f:
            if f.code not in FIND_CODES or state.flow.connector is not None:
                raise  # a connector's contract: its health decides what a missing anchor means
            rows, total = [], 0  # the list's anchor is not on the page: no records, and the checks say so
            got.missing = got.missing or f
        got.url = await d.current_url()
        got.total += total
        got.clipped = got.clipped or total > room or len(rows) > room
        start = len(got.items)
        problems: list[str] = []
        for k, row in enumerate(rows[:room]):
            rec: dict[str, Any] = {}
            for name, f in step.fields.items():
                value, cut, problem = typed_value(row.get(name), f, got.url)
                if problem:
                    problems.append(f"item {start + k} {name}: {problem}")
                got.clipped = got.clipped or cut
                rec[name] = value
            if step.drop_empty and all(v is None for v in rec.values()):
                got.total -= 1
                continue
            got.items.append(rec)
        got.problems = problems + field_problems(step, got.items[start:], start)
        if rows and any(f.past for f in shape.fields.values()):
            got.problems += await self._anchor_problems(shape, state, min(len(rows), room), total, start)
        return got

    async def _anchor_problems(self, shape: ListShape, state: ExecState, read: int, total: int,
                               start: int) -> list[str]:
        """The records whose field found by its place is not where it was recorded (runner.listanchors), from the
        page's outline: none when the outline cannot be read or cannot tell."""
        from openajar.runner import listanchors

        try:
            outline = await state.driver.outline()
        except Exception:  # no outline, nothing to tell: the other checks still hold
            log.debug("run %s: no outline for a list's anchors", state.run.id, exc_info=True)
            return []
        fields = {n: f.model_copy(update={"locator": self._loc(f.locator, state) if f.locator else None})
                  for n, f in shape.fields.items()}
        resolved = shape.model_copy(update={"items": self._loc(shape.items, state), "fields": fields})
        return listanchors.problems(outline, resolved, read, total, start)

    async def _page_more(self, step: ExtractStep, shape: ListShape, state: ExecState, got: ListRead) -> None:
        """Follow the shape's link to the next page (a navigation, a read) while records are wanted."""
        d = state.driver
        nxt = shape.next or (step.more.next if step.more else None)
        pages = (step.more.max_pages if step.more else None) or 1
        added = len(got.items)
        # A page that added no records ends the list: on the first page the list is not there (yet, or not in this
        # shape), and paging on would return the next page's records as the list's, or reload a page whose script
        # brings it late; the checks then say what is wrong on the page that is.
        while nxt is not None and added and got.pages < pages and len(got.items) < _most(step, state) \
                and not got.problems:
            url = await self._next_url(nxt, state)
            if url is None:
                return
            nav = await guarded(d.navigate(url), "act")
            self._check_signal(nav.signal, expected=f"the next page at {url}")
            got.pages += 1
            had = len(got.items)
            await self._read_page(step, shape, state, got)
            added = len(got.items) - had

    async def _next_url(self, nxt: Locator, state: ExecState) -> str | None:
        """The next page's address from its link, when there is one and it stays on the flow's site."""
        d = state.driver
        loc = self._loc(nxt, state)
        try:
            st = await guarded(d.read_state(loc), "find", loc)
        except StepFailure as f:
            if f.code in FIND_CODES:
                return None
            raise
        href = (st.attributes or {}).get("href") if st.found else None
        if not href:
            return None
        here = await d.current_url()
        url = urljoin(here, href.strip())
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        same_host = parts.hostname == urlsplit(here).hostname
        if not same_host and url_problem("${next}", url, state.flow.domain):
            return None  # another site's page: a list never leaves the flow's site
        if _address(url) == _address(here):
            return None
        return url

    async def _scroll_more(self, step: ExtractStep, shape: ListShape, state: ExecState, got: ListRead,
                           times: int) -> None:
        """Load more as a reader does, up to `times` loads: the last record scrolled into view, and when that brings
        nothing (it was in view already, or the page loads near its end), on down the page a few wheel steps at a
        time (the driver's scroll_down), until new records come, the page ends or DOWN_STEPS pass. A load that
        brings no records ends the list."""
        d = state.driver
        loc = self._loc(shape.items, state)
        down = getattr(d, "scroll_down", None)
        for _ in range(times):
            if len(got.items) >= _most(step, state) or got.problems:
                return
            seen = got.total
            try:
                el = await guarded(d.find(loc.model_copy(update={"nth": max(0, seen - 1)}), timeout_ms=0), "find", loc)
                await guarded(d.scroll_to(el), "act", loc)
            except StepFailure as f:
                if f.code in FIND_CODES:
                    return
                raise
            fresh = await self._more_came(step, shape, state, seen, LAST_WAIT_S if down else SCROLL_WAIT_S)
            for _ in range(DOWN_STEPS if down is not None else 0):
                if fresh.total > seen:
                    break
                moved = await guarded(down(), "act")
                fresh = await self._more_came(step, shape, state, seen, SCROLL_WAIT_S)
                if not moved:
                    break  # the page's end: what a scroll there loads has had its wait
            if fresh.total <= seen:
                return
            got.items, got.total, got.clipped, got.problems = fresh.items, fresh.total, fresh.clipped, fresh.problems

    async def _more_came(self, step: ExtractStep, shape: ListShape, state: ExecState, seen: int,
                         wait_s: float) -> ListRead:
        """The list read again until it holds more than `seen` records or `wait_s` passed."""
        deadline = self.clock.monotonic() + wait_s
        while True:
            fresh = ListRead(shape=shape)
            await self._read_page(step, shape, state, fresh)
            if fresh.total > seen or self.clock.monotonic() >= deadline:
                return fresh
            await self.clock.sleep(self.poll_s)


def _most(step: ExtractStep, state: ExecState) -> int:
    """How many records this run reads: the step's max_items, or fewer when its `count` param says so."""
    if step.count is None:
        return step.max_items
    wanted = state.scope.get(step.count)
    if isinstance(wanted, bool) or not isinstance(wanted, int):
        raise StepFailure("missing_param", f"param {step.count!r} is not a whole number", acted=False)
    return max(1, min(wanted, step.max_items))


def _address(url: str) -> str:
    return str(url or "").split("#", 1)[0].rstrip("/")


def _expected(step: ExtractStep) -> str:
    required = sorted(n for n, f in step.fields.items() if f.required)
    parts = [f"at least {step.min_items} records" if step.min_items else "records"]
    if required:
        parts.append(f"each with {', '.join(required)}")
    return " ".join(parts) + " that fit their fields"
