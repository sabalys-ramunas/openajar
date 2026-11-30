"""Where a field found by its place was recorded, kept and checked on every read (ExtractField.past).

A field read by its place among the record's elements of one role (`paragraph #1`, the first paragraph after a
byline) reads another element when the page moves one before it: the byline moved under the text, so
`paragraph #1` is the text's second paragraph now, and no pattern tells a first paragraph from a second (the real
browser's d02 returned it, verified). So such a field keeps what its place counts past: for each other field whose
element sat in one of the elements before it, which one held it (`past: {"author": 0, "date": 0}`: paragraph #0
held the byline's author and date). It is the shape half of a field (runner.listshape: where, never what), and a
read checks it like a pattern:

- **At record time** (`anchors`, from the outline flow_record_list reads): only relations every item shows, and
  never to a field of the same role (paragraph #0 always holds paragraph #0).
- **On every read** (`problems`, from the page's outline once the driver read the records): a record whose
  anchored field counts past elements that hold none of the fields they held, while those fields are on the page,
  fails the checks: `item 0 text: is not where it was recorded`. A list fix (runner.rescue.lists) then finds that
  field again with the ones that failed, and a fix's own shape is held to the same check.

Nothing is flagged when it cannot be told: a page whose outline does not line up with the records read, cards of
plain boxes (`pick: card`), a field whose anchors are not on the page at all (their own checks say so), or one
anchor still in place. What a run shows names records and fields, never a value.
"""

from __future__ import annotations

from typing import Any

from openajar.core.locator import Locator

MAX_PAST = 8  # anchors one field keeps


def _outline(text: str) -> Any:
    from openajar.node.locate import Outline

    return Outline.parse(text)


def _in(page: Any, loc: Locator, item: int | None) -> list[int]:
    """The elements `loc` finds inside `item` (nth ignored; `within` resolved inside it too)."""
    from openajar.node.locate import AnchorProblem, OutlineCannotTell, _matches_at, matches_in

    try:
        if item is None:
            return matches_in(page, loc.model_copy(update={"nth": None}))
        scope: int | None = item
        if loc.within is not None:
            scope = _one(page, loc.within, item)
            if scope is None:
                return []
        return _matches_at(page, loc.model_copy(update={"nth": None, "within": None}), scope)
    except (AnchorProblem, OutlineCannotTell):
        return []


def _one(page: Any, loc: Locator, item: int | None) -> int | None:
    found = _in(page, loc, item)
    if loc.nth is not None:
        found = found[loc.nth:loc.nth + 1]
    return found[0] if len(found) == 1 else None


def _holder(page: Any, same: list[int], upto: int, el: int) -> int | None:
    """Which of the first `upto` elements in `same` is `el` or holds it, if any."""
    return next((j for j, e in enumerate(same[:upto]) if e == el or page.inside(e, el)), None)


def _locator(spec: Any) -> Locator | None:
    loc = spec.get("locator") if isinstance(spec, dict) else getattr(spec, "locator", None)
    if loc is None:
        return None
    return loc if isinstance(loc, Locator) else Locator.model_validate(loc)


def anchors(page: Any, items: list[int], fields: dict[str, Any]) -> dict[str, dict[str, int]]:
    """{field: {other field: which element of its role held it}} for each field found by its place (`nth` of 1 or
    more), from the items given (outline indexes): only what every item that has both shows."""
    out: dict[str, dict[str, int]] = {}
    locs = {name: _locator(spec) for name, spec in fields.items()}
    for name, loc in locs.items():
        if loc is None or not loc.nth or loc.role is None:
            continue
        past: dict[str, int] = {}
        for other, oloc in locs.items():
            if other == name or oloc is None or oloc.role == loc.role:
                continue
            seen: set[int | None] = set()
            for item in items:
                same = _in(page, loc, item)
                el = _one(page, oloc, item)
                if el is None or len(same) <= loc.nth:
                    continue
                seen.add(_holder(page, same, loc.nth, el))
            if len(seen) == 1 and None not in seen:
                past[other] = seen.pop()  # type: ignore[assignment]
        if past:
            out[name] = dict(sorted(past.items())[:MAX_PAST])
    return out


def anchors_from(outline: str, items: dict[str, Any] | Locator, fields: dict[str, Any], *,
                 pick: str | None = None, holders: list[int] | None = None) -> dict[str, dict[str, int]]:
    """`anchors` for a list or a record as flow_record_list marks it: its items found on the outline."""
    page = _outline(outline)
    found = holders if holders is not None else _items(page, items, pick)
    return anchors(page, found or [], fields) if found else {}


def _items(page: Any, items: dict[str, Any] | Locator, pick: str | None) -> list[int] | None:
    """The records' elements on the outline, as the driver finds them, or None when the outline cannot say
    (cards of plain boxes, whose record is climbed to in the page itself)."""
    if pick == "card":
        return None
    loc = items if isinstance(items, Locator) else Locator.model_validate(items)
    found = _in(page, loc, None)
    if pick == "outermost":
        found = [h for h in found if not any(page.inside(o, h) for o in found if o != h)]
    if loc.nth is not None:
        found = found[loc.nth:loc.nth + 1]
    return found


def problems(outline: str, shape: Any, read: int, total: int, start: int = 0) -> list[str]:
    """The records (of `read`, out of `total` the driver found on this page) whose anchored field is not where it was
    recorded (the module's docstring). Empty when nothing can be told."""
    anchored = {n: f for n, f in shape.fields.items() if f.past and f.locator is not None and f.locator.nth}
    if not anchored or not read:
        return []
    page = _outline(outline)
    items = _items(page, shape.items, shape.pick)
    if items is None or len(items) != total:
        return []  # the outline does not line up with what the driver read: nothing to tell
    out: list[str] = []
    for k, item in enumerate(items[:read]):
        for name, f in anchored.items():
            same = _in(page, f.locator, item)
            held: list[bool] = []
            for other, j in f.past.items():
                of = shape.fields.get(other)
                oloc = getattr(of, "locator", None)
                el = _one(page, oloc, item) if oloc is not None else None
                if el is not None:
                    held.append(_holder(page, same, f.locator.nth, el) == j)
            if held and not any(held):
                out.append(f"item {start + k} {name}: is not where it was recorded (the {f.locator.role} elements "
                           f"before it no longer hold {', '.join(sorted(f.past))})")
    return out
