"""From one element an agent points at to a list the recorder can read, in pure Python (flow_record_list).

`propose(outline, url, ref)` reads the outline browser_snapshot reads (with its refs) and answers:

- **A list**: the page repeats a shape (runner.siteapis.discover finds it) and one of its items holds the element
  the ref names. The proposal is that shape's `items` and fields, and for each field how many items have it
  (`present`), which the recorder turns into the extract's checks (runner.recordlists).
- **One record** (an article's own page, when nothing repeats around the ref): the nearest article, main or region
  around it, and the fields its children offer: the first heading (title), a time (date), the first paragraph
  (text). The agent adds others by pointing at them (`field_at`).

What leaves is structure: roles, positions, plain labels (discover.plain_label), field names through
discover.field_name, and for a field found by its place what the elements before it hold (`past`,
runner.listanchors). Values go only into `first`, clipped and marked untrusted, for the agent to see what it
marked.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from openajar.core.errors import InvalidRequest, RefNotFound
from openajar.core.locator import Locator

RECORD_ROLES = ("article", "main", "region", "dialog", "listitem", "row", "group")
FIRST_CHARS = 60
DATE_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2} [A-Z][a-z]{2,8} \d{4}\b|\b[A-Z][a-z]{2,8} \d{1,2}, \d{4}\b")


def _outline(text: str) -> Any:
    from openajar.node.locate import Outline

    return Outline.parse(text)


def _index_of(page: Any, ref: str) -> int:
    value = (ref or "").strip().strip("[]").removeprefix("ref=")
    node = page.by_ref(value)
    if node is None:
        raise RefNotFound(f"ref {ref} is not on the page (stale after a navigation or a newer snapshot). Take a new "
                          "snapshot.")
    return node.index


def _matches(page: Any, loc: Locator, anchor: int | None = None) -> list[int]:
    from openajar.node.locate import AnchorProblem, OutlineCannotTell, _matches_at, matches_in

    try:
        return _matches_at(page, loc, anchor) if anchor is not None else matches_in(page, loc)
    except (AnchorProblem, OutlineCannotTell):
        return []


def _value(page: Any, i: int) -> str:
    n = page.nodes[i]
    words = n.name or n.text
    if not words:
        words = " ".join(page.nodes[j].name or page.nodes[j].text for j in page.descendants(i)
                         if page.nodes[j].name or page.nodes[j].text)
    return " ".join(str(words).split())


def _field_value(page: Any, item: int, spec: dict[str, Any]) -> str | None:
    loc = spec.get("locator")
    if loc is None:
        return _value(page, item) or None
    locator = Locator.model_validate(loc)
    found = _matches(page, locator.model_copy(update={"nth": None}), item)
    if locator.nth is not None:
        found = found[locator.nth:locator.nth + 1]
    if len(found) != 1:
        return None
    if spec.get("attr") == "href":
        return "(address)"
    return _value(page, found[0]) or None


def _clip(text: str | None) -> str | None:
    if text is None:
        return None
    return text if len(text) <= FIRST_CHARS else text[:FIRST_CHARS - 3] + "..."


def _https(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(("https", *parts[1:])) if parts.scheme == "http" else url


def propose(outline: str, url: str, ref: str, *, name: str | None = None, single: bool = False) -> dict[str, Any]:
    """The list (or the one record) around the element `ref` names (the module's docstring). `single`: the page
    shows one item (each=true), so the record is what holds the element, or else the page's one article or main."""
    from openajar.runner.siteapis.discover import discover, field_name

    page = _outline(outline)
    if single and not ref:  # no element named: the page's one article, else its main
        holder = next((n for role in ("article", "main") for n in [x for x in page.nodes if x.role == role][:1]
                       if len([x for x in page.nodes if x.role == role]) == 1), None)
        if holder is None:
            raise InvalidRequest("this page has no one article or main to read: point at its title with ref")
        return _one_record(page, holder.index + 1 if page.descendants(holder.index) else holder.index, name=name)
    at = _index_of(page, ref)
    if single:
        return _one_record(page, at, name=name)
    found = discover(re.sub(r"(/url: ['\"]?)http://", r"\1https://", outline), _https(url)).get("candidates") or []
    for cand in found:
        items = Locator.model_validate(cand["items"])
        hits = _matches(page, items)
        if cand.get("pick") == "outermost":
            hits = [h for h in hits if not any(page.inside(o, h) for o in hits if o != h)]
        holder = next((h for h in hits if h == at or page.inside(h, at)), None)
        if holder is None or len(hits) < 2:
            continue
        fields = {k: _plain(v) for k, v in (cand.get("fields") or {}).items()}
        if len(fields) > 2:  # the item's whole text, beside fields of their own, says nothing they do not
            fields = {k: v for k, v in fields.items() if v.get("locator") is not None or v.get("capture")}
        if cand.get("pick") != "card":  # a card's record is climbed to in the page itself: no outline to anchor on
            fields = with_anchors(page, hits, fields)
        values = {k: [_field_value(page, h, spec) for h in hits] for k, spec in fields.items()}
        present = {k: sum(1 for v in vs if v) / len(hits) for k, vs in values.items()}
        kinds = {k: "date" for k, vs in values.items() if fields[k].get("attr") is None and _dates(vs)}
        first = {k: _clip(_field_value(page, holder, spec)) for k, spec in fields.items()}
        return {"name": field_name(name, cand["name"]) if name else cand["name"], "kind": "list",
                "items": cand["items"], "pick": cand.get("pick"), "fields": fields, "count": len(hits),
                "present": present, "first": first, "kinds": kinds, "next": _next_link(outline, page, hits)}
    try:
        return _one_record(page, at, name=name)
    except InvalidRequest:
        _no_list(page, at)  # a record that repeats on the page: a list the rules could not name, said plainly
        raise


LIST_RULES = ("a list, a table, or items of one shape (list items, rows, articles, cards) that one locator finds "
              "and nothing else on the page")


def _no_list(page: Any, at: int) -> None:
    """Nothing repeats around the element, yet the record it sits in (an article, a list item) is one of several on
    the page: a list the rules could not name, not one record. Say what was looked for and what to try, instead of
    reading the page as one record."""
    from openajar.runner.siteapis.discover import plain_label

    holder = next((a for role in ("article", "listitem", "row") for a in page.ancestors(at) if a.role == role), None)
    if holder is None:
        return
    same = [n.index for n in page.nodes if n.role == holder.role]
    if len(same) < 3:
        return  # one record, or two: the page's own article and its like
    common = next((a for a in page.ancestors(same[0]) if all(page.inside(a.index, i) for i in same)), None)
    landmark = next((a for a in ([common] if common else []) + list(page.ancestors(common.index) if common else [])
                     if a is not None and a.role in ("main", "region", "list", "table", "feed", "article")), None)
    within = ""
    if landmark is not None:
        named = f' "{landmark.name}"' if plain_label(landmark.name) else ""
        within = f" within {landmark.role}{named}"
    raise InvalidRequest(
        f"no list was found around that element: it sits in one of {len(same)} {holder.role} elements on the page, "
        f"but they do not repeat as one list (looked for {LIST_RULES}). Try: write the list step yourself with "
        f"flow_save, an extract whose items are {holder.role}{within} (it reads all {len(same)}, so cap it with "
        f"max_items or a count param); to read one item's own page, open it and use each=true there")


def with_anchors(page: Any, items: list[int], fields: dict[str, Any]) -> dict[str, Any]:
    """The fields with `past` set on each one found by its place (runner.listanchors), and taken off the others."""
    from openajar.runner.listanchors import anchors

    found = anchors(page, items, fields)
    out = {}
    for name, spec in fields.items():
        rest = {k: v for k, v in spec.items() if k != "past"}
        out[name] = {**rest, "past": found[name]} if name in found else rest
    return out


def _next_link(outline: str, page: Any, hits: list[int]) -> dict[str, Any] | None:
    """The page's link to the next page of the list (outside its items), when it has one."""
    from openajar.runner.rescue.lists import next_links

    for loc in next_links(outline):
        found = _matches(page, loc.model_copy(update={"nth": None}))
        at = found[loc.nth or 0] if found else None
        if at is not None and not any(at == h or page.inside(h, at) for h in hits):
            return loc.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
    return None


def _byline(page: Any, i: int) -> bool:
    """A line saying who wrote it and when: it starts with "By" or "Written by", or holds a link and a time."""
    words = _value(page, i).lower()
    kids = {page.nodes[j].role for j in page.descendants(i)}
    return words.startswith(("by ", "written by")) or {"link", "time"} <= kids


def _dates(values: list[str | None]) -> bool:
    """Is every value there a date (of the forms DATE_RE knows), and is there one at least?"""
    seen = [v.strip() for v in values if v]
    return bool(seen) and all(DATE_RE.fullmatch(v) for v in seen)


def _plain(spec: dict[str, Any]) -> dict[str, Any]:
    """A discover field as a flow's field: where it is and what it reads (no host: a list may be on http)."""
    out = {k: v for k, v in spec.items() if k in ("locator", "attr", "read", "capture", "max_chars")}
    if spec.get("attr") == "href":
        out["format"] = "uri"
    return out


def _one_record(page: Any, at: int, *, name: str | None) -> dict[str, Any]:
    """The record the element sits in, on a page that shows one (an article)."""
    from openajar.runner.siteapis.discover import field_name, plain_label

    holder = None
    for role in RECORD_ROLES:
        holder = next((a for a in page.ancestors(at) if a.role == role), None)
        if holder is not None:
            break
    if holder is None:  # pointed outside the text (a menu): the page's one article, else its main
        for role in ("article", "main"):
            only = [n for n in page.nodes if n.role == role]
            if len(only) == 1:
                holder = only[0]
                break
    if holder is None:
        raise InvalidRequest("nothing repeats around that element and it sits in no article, main or region: point at "
                             "an item of the list, or at the main text of the page")
    loc: dict[str, Any] = {"role": holder.role}
    if plain_label(holder.name) and len(_matches(page, Locator(role=holder.role, name=holder.name))) == 1:
        loc["name"] = holder.name
    elif len(_matches(page, Locator(role=holder.role))) != 1:
        raise InvalidRequest(f"the {holder.role} around that element is not the only one on the page: point at an "
                             "element of the text the page is about")
    inside = list(page.descendants(holder.index))
    fields: dict[str, Any] = {}
    for role, fname in (("heading", "title"), ("time", "date"), ("paragraph", "text")):
        same = [i for i in inside if page.nodes[i].role == role]
        if not same:
            continue
        pick = same[0]
        if role == "paragraph":  # the first paragraph of the text: not a byline, which holds a link or a time
            pick = next((i for i in same if not _byline(page, i) and len(_value(page, i).split()) > 6), same[0])
        spec = {"locator": {"role": role} if len(same) == 1 else {"role": role, "nth": same.index(pick)},
                "read": "text"}
        fields[field_name(None, fname, fields)] = spec
    for i in inside:  # who wrote it: a link in a byline ("By <name>")
        if page.nodes[i].role == "link" and page.nodes[i].parent is not None and _byline(page, page.nodes[i].parent):
            links = [j for j in inside if page.nodes[j].role == "link"]
            fields["author"] = {"locator": {"role": "link"} if len(links) == 1 else
                                {"role": "link", "nth": links.index(i)}, "read": "text"}
            break
    if not any(f == "date" for f in fields):  # a date in loose text: a paragraph or a text line that holds one
        for i in inside:
            n = page.nodes[i]
            if n.role in ("paragraph", "generic", None) and DATE_RE.search(_value(page, i)):
                same = [j for j in inside if page.nodes[j].role == n.role]
                if n.role is not None:
                    fields["date"] = {"locator": {"role": n.role, "nth": same.index(i)}, "read": "text",
                                      "capture": r"(" + DATE_RE.pattern + r")"}
                break
    if not fields:
        raise InvalidRequest("that part of the page has no heading, time or paragraph to read: point at the element "
                             "to read with field=")
    holder_at = holder.index
    fields = with_anchors(page, [holder_at], fields)
    first = {k: _clip(_field_value(page, holder_at, spec)) for k, spec in fields.items()}
    return {"name": field_name(name, "page") if name else "page", "kind": "record", "items": loc, "pick": None,
            "fields": fields, "count": 1, "present": {k: 1.0 if first[k] else 0.0 for k in fields}, "first": first}


def field_at(outline: str, ref: str, items: dict[str, Any], *, field: str) -> tuple[dict[str, Any], str | None]:
    """(the spec of one field, its value in that item) for the element `ref` names, inside an item of the list
    `items` finds: its role and its place among the item's elements of that role."""
    page = _outline(outline)
    at = _index_of(page, ref)
    hits = _matches(page, Locator.model_validate(items))
    item = next((h for h in hits if h == at or page.inside(h, at)), None)
    if item is None:
        raise InvalidRequest("that element is not inside an item of the list: point at one inside an item, or mark the "
                             "list again")
    node = page.nodes[at]
    if node.role is None:
        at = node.parent if node.parent is not None else at
        node = page.nodes[at]
    same = [i for i in page.descendants(item) if page.nodes[i].role == node.role]
    loc = {"role": node.role} if len(same) == 1 else {"role": node.role, "nth": same.index(at)}
    href = node.role == "link" and (field.endswith(("url", "link", "href")))
    spec = {"locator": loc, "attr": "href", "format": "uri"} if href else {"locator": loc, "read": "text"}
    return spec, _clip(_field_value(page, item, spec))
