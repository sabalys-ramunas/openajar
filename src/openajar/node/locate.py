"""Where a locator stops on a page, what else is there, and what stands in the way. Pure: no
browser, no I/O. It works over an accessibility outline (the text browser_snapshot reads, or the
raw tree with a ref on every node) and over facts a driver reported.

Used by browser_find, browser_inspect and flow_probe, and by the rescue brief (its `candidates`
and `blocking`), so a tool and the brief never disagree.

- `explain(locator, outline, facts)`: the stages of Locator's docstring (openajar.core.locator),
  in order: the scope (the anchor `within` resolves to), the candidates by role, name and attr, the
  `own` filter, the CSS fallback, then nth or an ambiguity. The counts come from `Facts`, which
  openajar.node.locate_page.gather reads with the driver's own read_state, so "found" here means
  found in a run. Without facts the outline alone answers (`facts_from_outline`), for role and
  name; css and attr need the page.
- `candidates(locator, outline)`: up to 8 elements with a ref, ranked with no model by same role,
  name similarity, same anchor and nearness in the outline to the anchor.
- `blocking(outline)`: the topmost dialog, alertdialog or modal region.

Lines name an element as Locator.describe() does: `button "Post" within dialog "Create post"`.
Names come from the page: callers label them untrusted. A text box's value is never kept.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Any

from openajar.core.locator import Locator
from openajar.node.flow_match import ANCHOR_ROLES, NO_NEST_ROLES
from openajar.node.snapshot import ACTIONABLE_ROLES, parse_line

NAME_CHARS = 80          # a name in a line is cut here
TEXT_CHARS = 120         # a text line's text in a find result
MAX_NAMES = 8            # names listed when none matched
MAX_CANDIDATES = 8
MAX_APART = 3            # ways to tell matches apart
MAX_ITEM_NODES = 16      # an item of a list (a product card) has at most this many nodes
LANDMARKS = frozenset({"document", "main", "banner", "navigation", "contentinfo", "complementary", "form",
                       "region", "search", "dialog", "list", "table", "grid"})  # never an item
BLOCKING_ROLES = frozenset({"dialog", "alertdialog"})
# Roles whose text after the colon is what someone typed or picked, never shown (snapshot._INPUT_ROLES).
INPUT_ROLES = frozenset({"textbox", "searchbox", "combobox", "spinbutton", "slider"})
_SKIP_ATTRS = ("ref=", "box=", "cursor=")
_FAMILIES = (
    frozenset({"button", "link", "menuitem", "tab", "option", "treeitem"}),
    frozenset({"textbox", "searchbox", "combobox", "spinbutton"}),
    frozenset({"checkbox", "switch", "radio", "menuitemcheckbox", "menuitemradio"}),
)
_CLOSE_RE = re.compile(r"^(close|dismiss|accept( all)?|agree|i agree|got it|ok|okay|no,? thanks|not now|reject( all)?|"
                       r"decline|cancel|later|maybe later|allow( all)?|continue|skip|x|×|✕)\b", re.IGNORECASE)
# the same words as a JavaScript pattern, for what the page reads itself (flow_scripts.COVER_JS)
CLOSE_WORDS = (r"^(close|dismiss|accept( all)?|agree|i agree|got it|ok|okay|no,? thanks|not now|reject( all)?|"
               r"decline|cancel|later|maybe later|allow( all)?|continue|skip|x|×|✕)(\s|$|[.!,])")
# attributes that tell two matches apart, most durable first
_APART_ATTRS = ("data-testid", "data-test", "data-qa", "name", "id", "aria-label", "href", "type", "value")


def _norm(text: str) -> str:
    return " ".join(text.split())


def clip(text: str, limit: int) -> str:
    text = _norm(text)
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


# ---------------------------------------------------------------- the outline as a tree


@dataclass(frozen=True, slots=True)
class Node:
    """One line of an outline. `text` is the page text after the colon (never a field's value)."""

    index: int
    depth: int
    parent: int | None
    role: str | None
    name: str = ""
    ref: str | None = None
    flags: tuple[str, ...] = ()
    text: str = ""
    level: int | None = None
    box: tuple[float, float, float, float] | None = None  # x, y, width, height, when the outline gives it


FRAME_ROLES = frozenset({"iframe", "frame"})


FAR_PX = 2000  # past the end of everything else on the page by more than this: put there to be out of sight


def unseen(n: Node) -> bool:
    """A box that shows nothing: a pixel or two at most (a visually hidden element: review 3, item 15), or wholly
    above or left of the page (off screen). A line with no box says nothing either way. Outline.hidden also reads
    one far right of or below the page's extent."""
    if n.box is None:
        return False
    x, y, w, h = n.box
    return w < 3 or h < 3 or x + w <= 0 or y + h <= 0


class Outline:
    """An outline's lines as a tree: depth by indentation, children right after their parent."""

    def __init__(self, nodes: list[Node]):
        self.nodes = nodes
        self._ends: list[int] = self._subtree_ends(nodes)
        self._edges: tuple[list[tuple[float, int]], list[tuple[float, int]]] | None = None

    def hidden(self, i: int) -> bool:
        """Node i shows nothing: `unseen`, or its box starts far (FAR_PX) right of or below the extent of every
        other box on the page, where a page puts what it wants out of sight (left: 9999px)."""
        n = self.nodes[i]
        if unseen(n):
            return True
        if n.box is None:
            return False
        if self._edges is None:  # every box's right and bottom edge, farthest first
            boxed = [m for m in self.nodes if m.box is not None and not unseen(m)]
            self._edges = (sorted(((m.box[0] + m.box[2], m.index) for m in boxed), reverse=True),  # type: ignore[index]
                           sorted(((m.box[1] + m.box[3], m.index) for m in boxed), reverse=True))  # type: ignore[index]
        for edges, start in zip(self._edges, (n.box[0], n.box[1]), strict=True):
            # the farthest edge of a box that is neither this one nor holds it nor sits in it
            edge = next((e for e, j in edges if j != i and not self.inside(i, j) and not self.inside(j, i)), None)
            if edge is not None and start >= edge + FAR_PX:
                return True
        return False

    @staticmethod
    def _subtree_ends(nodes: list[Node]) -> list[int]:
        ends = [len(nodes)] * len(nodes)
        stack: list[int] = []
        for i, n in enumerate(nodes):
            while stack and nodes[stack[-1]].depth >= n.depth:
                ends[stack.pop()] = i
            stack.append(i)
        return ends

    @classmethod
    def parse(cls, text: str) -> Outline:
        nodes: list[Node] = []
        stack: list[int] = []
        for raw in text.splitlines():
            node = _node(raw, len(nodes))
            if node is None:
                continue
            while stack and nodes[stack[-1]].depth >= node.depth:
                stack.pop()
            node = replace(node, parent=stack[-1] if stack else None)
            nodes.append(node)
            stack.append(node.index)
        return cls(nodes)

    def descendants(self, i: int) -> range:
        return range(i + 1, self._ends[i])

    def inside(self, outer: int, inner: int) -> bool:
        return outer < inner < self._ends[outer]

    def ancestors(self, i: int) -> Iterator[Node]:
        """Nearest first."""
        p = self.nodes[i].parent
        while p is not None:
            yield self.nodes[p]
            p = self.nodes[p].parent

    def frame_of(self, i: int) -> Node | None:
        """The frame (an iframe) this node sits in, nearest first, or None on the page itself. A frame may be
        another site's page inside this one: what it says is not this page's."""
        return next((a for a in self.ancestors(i) if a.role in FRAME_ROLES), None)

    def by_ref(self, ref: str) -> Node | None:
        return next((n for n in self.nodes if n.ref == ref), None)

    def anchor_of(self, i: int, *, stop: int | None = None) -> Node | None:
        """The nearest named ancestor a locator could anchor on, below `stop` (an index)."""
        for a in self.ancestors(i):
            if stop is not None and a.index <= stop:
                return None
            if a.role in ANCHOR_ROLES and a.name:
                return a
        return None

    def line(self, i: int, *, anchor: bool = True, ref: bool = True) -> str:
        """The node as Locator.describe() would name it, its nearest named anchor, and its ref."""
        n = self.nodes[i]
        if n.role is None:
            return f'text "{clip(n.text, TEXT_CHARS)}"'
        out = f'{n.role} "{clip(n.name, NAME_CHARS)}"' if n.name else n.role
        flags = [f for f in n.flags if f in ("disabled", "checked", "pressed", "expanded", "selected")]
        if flags:
            out += "".join(f" [{f}]" for f in flags)
        if ref and n.ref:
            out += f" [ref={n.ref}]"
        elif ref and n.role in ACTIONABLE_ROLES:
            out += " (no ref: it has no visible box, so nothing can act on it)"
        if n.text and n.role not in INPUT_ROLES and not n.name:
            out += f': {clip(n.text, TEXT_CHARS)}'
        a = self.anchor_of(i) if anchor else None
        if a is not None:
            out += f' within {a.role} "{clip(a.name, NAME_CHARS)}"'
        frame = self.frame_of(i) if n.role not in FRAME_ROLES else None
        if frame is not None:  # never mistaken for the page's own: it may be another site's
            out += f' (inside a frame{f" {clip(frame.name, NAME_CHARS)!r}" if frame.name else ""})'
        if self.hidden(i):
            out += " (not visible: no size, or off screen)"
        return out


def _node(raw: str, index: int) -> Node | None:
    if not raw.strip():
        return None
    line = parse_line(raw)
    body = raw.strip().removeprefix("- ")
    if line.role is None:
        if body.startswith(("/", "...")):  # a link target, a "lines not shown" note
            return None
        text = body.removeprefix("text:").strip().strip('"')
        return Node(index=index, depth=line.depth, parent=None, role=None, text=text) if text else None
    flags = tuple(a for a in line.attrs if not a.startswith(_SKIP_ATTRS))
    level = next((int(a[6:]) for a in flags if a.startswith("level=") and a[6:].isdigit()), None)
    tail = raw[line.attrs_span[1]:] if line.attrs_span is not None else ""
    text = tail[1:].strip() if tail.startswith(":") and line.role not in INPUT_ROLES else ""
    return Node(index=index, depth=line.depth, parent=None, role=line.role, name=_norm(line.name or ""),
                ref=line.ref, flags=flags, text=text, level=level, box=line.box)


# ---------------------------------------------------------------- matching over the outline


def name_matches(name: str, loc: Locator) -> bool:
    """Locator name semantics (runner.fakes, the driver's name_query): exact after whitespace
    normalization, a substring, or a regex search, all case sensitive."""
    if loc.name is None:
        return True
    if loc.match == "exact":
        return _norm(name) == _norm(loc.name)
    if loc.match == "contains":
        return _norm(loc.name) in _norm(name)
    try:
        return re.search(loc.name, name) is not None
    except re.error:
        return False


class OutlineCannotTell(Exception):
    """The locator uses what an outline does not show (css, attr, names not filled in)."""


class AnchorProblem(Exception):
    def __init__(self, count: int):
        super().__init__(count)
        self.count = count


def _decidable(loc: Locator) -> None:
    if loc.css or loc.attr is not None or loc.role is None or (loc.names is not None and loc.name is None):
        raise OutlineCannotTell(loc.describe())


def matches_in(outline: Outline, loc: Locator, *, own: bool | None = None, named: bool = True,
               leveled: bool = True) -> list[int]:
    """Indexes of the candidates (stages 1 to 3, nth ignored). Raises AnchorProblem when `within`
    is not exactly one element, OutlineCannotTell for css and attr."""
    _decidable(loc)
    anchor = one_in(outline, loc.within) if loc.within is not None else None
    return _matches_at(outline, loc, anchor, own=own, named=named, leveled=leveled)


def _matches_at(outline: Outline, loc: Locator, anchor: int | None, *, own: bool | None = None, named: bool = True,
                leveled: bool = True) -> list[int]:
    """matches_in with the anchor given (an index, or None for the whole page)."""
    scope: Iterable[int] = outline.descendants(anchor) if anchor is not None else range(len(outline.nodes))
    found = [i for i in scope if outline.nodes[i].role == loc.role
             and (not named or name_matches(outline.nodes[i].name, loc))
             and (not leveled or loc.level is None or outline.nodes[i].level == loc.level)]
    keep_own = loc.own if own is None else own
    if anchor is not None and keep_own:
        role = outline.nodes[anchor].role or ""
        if role not in NO_NEST_ROLES:
            found = [i for i in found if not any(a.role == role and a.index > anchor for a in outline.ancestors(i))]
    return found


def one_in(outline: Outline, loc: Locator) -> int:
    found = matches_in(outline, loc)
    if loc.nth is not None:
        if loc.nth < len(found):
            return found[loc.nth]
        raise AnchorProblem(len(found))
    if len(found) != 1:
        raise AnchorProblem(len(found))
    return found[0]


# ---------------------------------------------------------------- facts and the explanation


@dataclass(frozen=True, slots=True)
class Facts:
    """What the page said about one locator at each stage (Locator's docstring).

    count:        matches as written, nth ignored (0 when the anchor failed)
    found:        exactly one element after nth: a run's find would succeed
    anchor:       the `within` locator's own facts, when it has one
    nested_count: with `own` off, when count is 0 and there is an anchor
    role_count:   in scope with the role, name, attr and level dropped, when count is 0
    named_count:  in scope with the role and the name, attr and level dropped, when count is 0
    samples:      the attributes of the first matches, when they are ambiguous
    known:        False when nothing could tell (an outline and a css or attr locator)
    """

    count: int = 0
    found: bool = False
    anchor: Facts | None = None
    nested_count: int | None = None
    role_count: int | None = None
    named_count: int | None = None
    samples: tuple[dict[str, str], ...] = ()
    known: bool = True


def facts_from_outline(outline: Outline, loc: Locator) -> Facts:
    """Facts read from the outline alone: role, name, level, within, own and nth. css and attr
    are not in an outline, so such a locator comes back with known=False."""
    anchor = None
    try:
        if loc.within is not None:
            anchor = facts_from_outline(outline, loc.within)
            if not anchor.known or not anchor.found:
                return Facts(anchor=anchor, known=anchor.known)
        found = matches_in(outline, loc)
    except OutlineCannotTell:
        return Facts(anchor=anchor, known=False)
    except AnchorProblem:  # facts_from_outline(within) said found: cannot happen, but stay honest
        return Facts(anchor=anchor, known=False)
    count = len(found)
    one = (loc.nth is not None and loc.nth < count) or (loc.nth is None and count == 1)
    if count:
        return Facts(count=count, found=one, anchor=anchor)
    nested = len(matches_in(outline, loc, own=False)) if loc.within is not None and loc.own else None
    role_count = len(matches_in(outline, loc, named=False, leveled=False))
    named = len(matches_in(outline, loc, leveled=False)) if role_count and loc.name is not None else None
    return Facts(anchor=anchor, nested_count=nested, role_count=role_count, named_count=named)


@dataclass(frozen=True, slots=True)
class Explanation:
    """Where resolution stopped. `status`: found, anchor_not_found, anchor_ambiguous, nested_only,
    no_role, no_name, no_attr, no_match (a css or attr locator), nth_out_of_range, ambiguous or
    unknown (the outline cannot tell). `text` is one line; `refs` are the matches' refs; `names`
    the names of the role in scope (no_name); `apart` what tells ambiguous matches apart."""

    status: str
    count: int
    text: str
    refs: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    apart: tuple[str, ...] = ()
    anchor: Explanation | None = None
    offer: Locator | None = None  # a locator that finds exactly the one element here (an ambiguous anchor's)

    @property
    def found(self) -> bool:
        return self.status == "found"

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"status": self.status, "count": self.count, "text": self.text}
        for key in ("refs", "names", "apart"):
            if getattr(self, key):
                out[key] = list(getattr(self, key))
        if self.offer is not None:
            out["offer"] = self.offer.model_dump(mode="json", exclude_none=True, exclude_defaults=True)
        return out


def _scope_text(loc: Locator) -> str:
    return f"within {loc.within.describe()}" if loc.within is not None else "on the page"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else ("es" if word.endswith(("x", "s", "ch")) else "s"))


def _outline_hits(outline: Outline, loc: Locator, own: bool | None = None, named: bool = True) -> list[int]:
    try:
        return matches_in(outline, loc, own=own, named=named, leveled=named)
    except (OutlineCannotTell, AnchorProblem):
        return []


def explain(locator: Locator, outline: Outline | str, facts: Facts | None = None, *, many: bool = False) -> Explanation:
    """Where `locator` (rendered: params filled in) stops on the page. `facts` from the driver
    (locate_page.gather); without them the outline answers. `many`: the step counts its matches (a wait_for
    any or gone, a count readback), so several of them are found, never ambiguous (the task suite's d02)."""
    page = Outline.parse(outline) if isinstance(outline, str) else outline
    facts = facts if facts is not None else facts_from_outline(page, locator)
    if facts.anchor is not None and not facts.anchor.found and locator.within is not None:
        inner = explain(locator.within, page, facts.anchor)
        if inner.status == "ambiguous":
            return _ambiguous_anchor(locator, page, inner)
        return Explanation("anchor_not_found", 0, f"the anchor {locator.within.describe()} stops it: {inner.text}",
                           anchor=inner)
    if locator.names is not None and locator.name is None:
        return Explanation("unknown", 0, f"{locator.describe()} has names per language and none was picked: "
                                         "it needs the account_language param")
    if not facts.known:
        return Explanation("unknown", 0, f"{locator.describe()} uses css or attr, which only the page itself can "
                                         "check (browser_find on the browser does)")
    if facts.count:
        return _matched(locator, page, facts, many=many)
    return _unmatched(locator, page, facts)


def _ambiguous_anchor(loc: Locator, page: Outline, inner: Explanation) -> Explanation:
    """An anchor that matches several elements stops a locator, even when only one of them holds the target:
    the scope is the single element `within` resolves to, in a run as here (Locator's docstring). Said
    plainly, with a locator that finds the target alone when the outline shows one (anchor_offer)."""
    assert loc.within is not None
    offer = anchor_offer(loc, page)
    text = (f"the anchor {loc.within.describe()} matches {inner.count} elements, so it is ambiguous: a run needs "
            "exactly one anchor and never picks the first")
    if offer is not None and offer.within is not None:
        text += f"; one of them holds it, so use {offer.describe()}"
    elif offer is not None:
        text += f"; use {offer.describe()}, which finds one element with no anchor"
    return Explanation("anchor_ambiguous", 0, text, anchor=inner, apart=inner.apart, offer=offer)


def anchor_offer(loc: Locator, page: Outline) -> Locator | None:
    """For a locator whose `within` matches several elements of which exactly one holds the target: a locator
    that resolves to that target alone on this page. Tried in order: the target with no anchor (unique on
    the page), the anchor by its own role and name, and only then the anchor by its place (nth). None when
    no single anchor holds it, or the outline cannot tell (css, attr)."""
    within = loc.within
    if within is None or within.nth is not None:
        return None
    try:
        _decidable(loc)
        anchors = matches_in(page, within)
    except (OutlineCannotTell, AnchorProblem):
        return None
    holders = [(a, hits) for a in anchors if (hits := _matches_at(page, loc, a))]
    if len(anchors) < 2:
        return None
    if len(holders) != 1:  # no single anchor holds it here: the target with no anchor, alone or by its place
        return _unanchored(loc, page)
    anchor, hits = holders[0]
    if loc.nth is None and len(hits) != 1:
        return None
    target = hits[loc.nth or 0] if (loc.nth or 0) < len(hits) else None
    node = page.nodes[anchor]
    options = [loc.model_copy(update={"within": None})]
    if node.name and node.role:
        options.append(loc.model_copy(update={"within": Locator(role=node.role, name=node.name)}))
    options.append(loc.model_copy(update={"within": within.model_copy(update={"nth": anchors.index(anchor)})}))
    for option in options:
        try:
            if target is not None and one_in(page, option) == target:
                return option
        except (OutlineCannotTell, AnchorProblem):
            continue
    return None


def _unanchored(loc: Locator, page: Outline) -> Locator | None:
    bare = loc.model_copy(update={"within": None, "nth": None})
    try:
        hits = matches_in(page, bare)
    except (OutlineCannotTell, AnchorProblem):
        return None
    if len(hits) == 1:
        return bare
    return bare.model_copy(update={"nth": 0}) if hits else None


def _matched(loc: Locator, page: Outline, facts: Facts, *, many: bool = False) -> Explanation:
    hits = _outline_hits(page, loc)
    refs = tuple(r for r in (page.nodes[i].ref for i in hits) if r)
    if many and loc.nth is None and not facts.found:  # a step that counts: every match is one it counts
        return Explanation("found", facts.count, f"found {_plural(facts.count, 'element')} matching {loc.describe()}, "
                           "which the step counts", refs=refs)
    if facts.found:
        target = hits[loc.nth or 0] if hits and (loc.nth or 0) < len(hits) else None
        what = page.line(target) if target is not None else loc.describe()
        extra = f" (#{loc.nth} of {facts.count})" if loc.nth is not None else ""
        pick = (page.nodes[target].ref,) if target is not None and page.nodes[target].ref else refs[:1]
        return Explanation("found", facts.count, f"found: {what}{extra}", refs=tuple(r for r in pick if r))
    if loc.nth is not None:
        return Explanation("nth_out_of_range", facts.count,
                           f"{_plural(facts.count, 'element')} match {_strip_nth(loc).describe()}, so there is no "
                           f"#{loc.nth} (nth counts from 0)", refs=refs)
    apart = tell_apart(loc, page, hits, facts.samples)
    return Explanation("ambiguous", facts.count, f"{facts.count} elements match {loc.describe()}, so it is "
                       "ambiguous; a run never picks the first one", refs=refs, apart=apart)


def _strip_nth(loc: Locator) -> Locator:
    return loc.model_copy(update={"nth": None})


def _unmatched(loc: Locator, page: Outline, facts: Facts) -> Explanation:
    scope = _scope_text(loc)
    if facts.nested_count:
        anchor_role = loc.within.role if loc.within is not None else ""
        return Explanation("nested_only", 0, f"{_plural(facts.nested_count, 'match')} sit inside a nested "
                           f"{anchor_role or 'element'} of the anchor's kind, which `own` leaves out (own: false "
                           "counts them)")
    if loc.role is None:
        return Explanation("no_match", 0, f"nothing matches {loc.describe()} {scope}")
    fallback = f", and the css fallback {loc.css} matches nothing either" if loc.css else ""
    if not facts.role_count:
        return Explanation("no_role", 0, f"no {loc.role} {scope}{fallback}")
    if loc.name is not None and not facts.named_count:
        names = _names(page, loc)
        listed = ", ".join(f'"{clip(n, 40)}"' for n in names)
        text = (f"{_plural(facts.role_count, loc.role)} {scope}, none named "
                f"{'like ' if loc.match != 'exact' else ''}\"{clip(loc.name, 60)}\"" + (f": {listed}" if listed else ""))
        return Explanation("no_name", 0, text + fallback, names=names)
    what = loc.attr.describe() if loc.attr is not None else f"level {loc.level}"
    named = facts.named_count if facts.named_count is not None else facts.role_count
    label = f' named "{clip(loc.name, 60)}"' if loc.name is not None else ""
    return Explanation("no_attr", 0, f"{_plural(named, loc.role)}{label} {scope}, none with {what}{fallback}")


def _names(page: Outline, loc: Locator) -> tuple[str, ...]:
    seen: dict[str, None] = {}
    for i in _outline_hits(page, loc, named=False):
        name = page.nodes[i].name
        if name and name not in seen:
            seen[name] = None
        if len(seen) >= MAX_NAMES:
            break
    return tuple(seen)


def tell_apart(loc: Locator, page: Outline, hits: list[int], samples: tuple[dict[str, str], ...] = ()) -> tuple[str, ...]:
    """What makes one of several matches unique: a named anchor each sits in, an attribute whose
    values differ (from the driver's samples), and always nth."""
    out: list[str] = []
    stop = one_in_quiet(page, loc.within)
    anchors = [page.anchor_of(i, stop=stop) for i in hits]
    names = [f'{a.role} "{clip(a.name, 60)}"' for a in anchors if a is not None]
    if len(hits) > 1 and len(names) == len(hits) and len(set(names)) == len(names):
        out.append("within " + names[0] + (f" (the others sit in {', '.join(names[1:3])})" if len(names) > 1 else ""))
    attr = _apart_attr(samples)
    if attr is not None:
        out.append(attr)
    out.append(f"nth: 0 to {max(len(hits), len(samples), 2) - 1} (page order; breaks when the page reorders)")
    return tuple(out[:MAX_APART])


def one_in_quiet(page: Outline, loc: Locator | None) -> int | None:
    if loc is None:
        return None
    try:
        return one_in(page, loc)
    except (OutlineCannotTell, AnchorProblem):
        return None


def _apart_attr(samples: tuple[dict[str, str], ...]) -> str | None:
    if len(samples) < 2:
        return None
    names = [n for n in _APART_ATTRS if all(n in s for s in samples)]
    names += sorted({k for s in samples for k in s if k.startswith("data-") and k not in names
                     and all(k in t for t in samples)})
    for name in names:
        values = [s[name] for s in samples]
        if len(set(values)) == len(values) and all(0 < len(v) <= 80 for v in values):
            return f'attr {name}="{values[0]}" for the first (each has its own {name})'
    return None


# ---------------------------------------------------------------- candidates


@dataclass(frozen=True, slots=True)
class Candidate:
    ref: str
    text: str
    why: str
    score: float = field(default=0.0, compare=False)

    def as_dict(self) -> dict[str, str]:
        return {"ref": self.ref, "text": self.text, "why": self.why}


def _family(role: str | None) -> frozenset[str]:
    return next((f for f in _FAMILIES if role in f), frozenset())


def _plain_name(loc: Locator) -> str:
    name = loc.name or ""
    if loc.match == "regex":
        name = re.sub(r"\\(.)", r"\1", re.sub(r"[\^$*+?()\[\]{}|]|\\[dDsSwWb]", " ", name))
    return _norm(name)


def _name_score(want: str, have: str) -> tuple[float, str | None]:
    if not want or not have:
        return 0.0, None
    a, b = want.casefold(), have.casefold()
    if a == b:
        return 3.0, "same name"
    if a in b:
        return 2.5, f'name contains "{clip(want, 40)}"'
    if b in a:
        return 2.0, f'its name is part of "{clip(want, 40)}"'
    ratio = SequenceMatcher(None, a, b).ratio()
    words = set(re.findall(r"\w+", a)) & set(re.findall(r"\w+", b))
    if words:
        return 1.0 + ratio, f'shares the word "{min(words)}"'
    if ratio >= 0.6:
        return 2.0 * ratio, "similar name"
    start = len(os.path.commonprefix([a, b]))
    if start >= 3 and start * 2 >= min(len(a), len(b)):  # "Poems" for "Poetry": a rename keeps the stem
        return 1.2, f'starts like "{clip(want, 40)}"'
    return 0.0, None


def _score(loc: Locator, page: Outline, n: Node, anchor: int | None, want: str) -> tuple[float, list[str]]:
    score, why = 0.0, []
    if loc.role and n.role == loc.role:
        score, why = score + 3.0, ["same role"]
    elif loc.role and n.role in _family(loc.role):
        score, why = score + 1.0, ["similar role"]
    points, reason = _name_score(want, n.name)
    if reason:
        score, why = score + points, [*why, reason]
    if anchor is not None:
        if page.inside(anchor, n.index):
            score, why = score + 2.0, [*why, "same anchor"]
        score += 1.0 / (1.0 + abs(n.index - anchor) / 20.0)
    elif loc.within is not None and loc.within.role:
        a = page.anchor_of(n.index)
        if a is not None and a.role == loc.within.role:
            score, why = score + 0.5, [*why, f"also in a {a.role}"]
    return score, why


# the roles an action can be meant for, when the locator names none (a css locator): what a click, a typing
# step or a choice acts on
ACTION_ROLES = {
    "click": frozenset({"button", "link", "menuitem", "tab", "checkbox", "radio", "switch", "option"}),
    "press": frozenset({"button", "link", "textbox", "searchbox", "combobox"}),
    "type": _FAMILIES[1], "fill": _FAMILIES[1],
    "select": frozenset({"combobox", "listbox"}), "upload": frozenset({"button"}),
}


def css_words(css: str | None) -> str:
    """The words a CSS selector names (`#add-to-cart-sauce-labs-backpack` is "add to cart sauce labs
    backpack"): ids, classes and attribute values, split at dashes, underscores and case changes. Tag names,
    combinators and pseudo classes are left out."""
    if not css:
        return ""
    parts = re.findall(r"[#.]([\w-]+)|\[[\w-]+\s*[~|^$*]?=\s*[\"']?([^\"'\]]+)", css)
    words: list[str] = []
    for ident in (a or b for a, b in parts):
        ident = re.sub(r"([a-z])([A-Z])", r"\1 \2", ident)
        words += [w for w in re.split(r"[-_\s]+", ident) if w and not w.isdigit()]
    return " ".join(w.lower() for w in words)


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


def _item_words(page: Outline, n: Node, wanted: set[str]) -> tuple[set[str], str | None]:
    """The CSS's words beside `n` (inside its parent, when that is a small item of the page such as a product
    card, never a landmark), and the first name or text there that holds any: what a shop's button stands
    next to."""
    parent = page.nodes[n.parent] if n.parent is not None else None
    if parent is None or parent.role in LANDMARKS or len(page.descendants(parent.index)) > MAX_ITEM_NODES:
        return set(), None
    words: set[str] = set()
    first = None
    for i in page.descendants(parent.index):
        m = page.nodes[i]
        if m.index == n.index or page.inside(n.index, m.index):
            continue
        have = _words(f"{m.name} {m.text}") & wanted
        words |= have
        first = first or (clip(m.name or m.text, 40) if have else None)
    return words, first


def _rarity(page: Outline, words: set[str]) -> dict[str, float]:
    """Each word's weight: 1 over the square of the number of the page's lines that hold it, so a word every card
    has ("sauce", "cart") counts for little and the one that names this item ("backpack") for much."""
    counts = dict.fromkeys(words, 0)
    for n in page.nodes:
        for w in _words(f"{n.name} {n.text}") & words:
            counts[w] += 1
    return {w: 1.0 / max(1, c) ** 2 for w, c in counts.items()}


def _no_role_score(page: Outline, n: Node, action: str | None, words: set[str],
                   weight: dict[str, float]) -> tuple[float, list[str]]:
    """For a locator with no role (css or attr alone): the kind of element its step acts on, and how much of
    what its CSS names (rare words first) the element's name and the item it sits in say."""
    score, why = 0.0, []
    kinds = ACTION_ROLES.get(action or "", frozenset())
    own = _words(n.name) & words
    if n.role in kinds:
        score, why = 2.0, [f"a {n.role}, what a {action} acts on"]
    elif not own:
        return 0.0, []  # neither what the step acts on nor named like its css
    total = sum(weight.values())
    if not total:
        return score, why
    beside, first = _item_words(page, n, words)
    covered = sum(weight[w] for w in own | beside) / total
    if own:
        why.append("named like its css")
    if beside - own and first:
        why.append(f'beside "{first}", which its css names')
    return score + 3.0 * covered, why


def candidates(locator: Locator, outline: Outline | str, *, limit: int = MAX_CANDIDATES, action: str | None = None,
               near: int | None = None, publishing: bool = False) -> list[Candidate]:
    """Elements with a ref that the locator may have meant, best first: same role, name
    similarity, same anchor, nearness in the outline to the anchor. A locator with no role and name (css or
    attr alone) is matched by what it does offer: the kind of element `action` (the step's type) acts on, the
    words its CSS names, text near the element that its CSS names. `near`: the outline index of the element
    the run's last step acted on, so of equal matches the one beside it comes first (a renamed Search
    button next to the box the run just typed into). Pure and stable: the same outline gives the same list. An
    element inside a frame says so in its text. For a step that may publish (`publishing`), an element inside a
    frame (it may be another site's page), one that shows nothing (no size, off screen), one outside the element
    the locator's anchor resolves to, and one of another role than the locator's are never offered: a page could put a Post button there to be picked,
    and the rescue's element checks refuse each of them (runner/rescue/element_checks.py)."""
    page = Outline.parse(outline) if isinstance(outline, str) else outline
    anchor = one_in_quiet(page, locator.within)
    want = _plain_name(locator)
    words = _words(css_words(locator.css)) if locator.role is None else set()
    weight = _rarity(page, words) if words else {}
    scored: list[tuple[float, int, list[str]]] = []
    for n in page.nodes:
        if n.ref is None or n.role is None:
            continue
        if publishing and (page.hidden(n.index) or page.frame_of(n.index) is not None):
            continue
        if publishing and anchor is not None and not page.inside(anchor, n.index):
            continue  # the element checks refuse anything outside the step's anchor: never offer it
        if publishing and n.role != (locator.role or n.role) or publishing and locator.role is None \
                and n.role not in ACTION_ROLES.get(action or "", frozenset({n.role})):
            continue  # nor one of another role than the step's (the role check)
        if locator.role is None:
            score, why = _no_role_score(page, n, action, words, weight)
            if anchor is not None and page.inside(anchor, n.index):
                score, why = score + 2.0, [*why, "same anchor"]
        else:
            score, why = _score(locator, page, n, anchor, want)
        if near is not None and score >= 2.0 and why and n.index != near:
            # what a form does next sits after the field it filled: an element before it counts as twice as far
            gap = n.index - near if n.index > near else 2 * (near - n.index)
            closeness = 1.5 / (1.0 + gap / 3.0)
            if closes(n.name) and not closes(want):
                closeness /= 3  # a field's own clear or close button is not what a renamed action became
            score += closeness
            if closeness >= 0.5:
                why = [*why, "next to the last step's element"]
        if score >= 2.0 and why:
            scored.append((score, n.index, why))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [Candidate(ref=page.nodes[i].ref or "", text=page.line(i, ref=False), why=", ".join(why[:3]),
                      score=round(s, 3)) for s, i, why in scored[:max(0, limit)]]


# ---------------------------------------------------------------- what stands in the way


@dataclass(frozen=True, slots=True)
class Blocker:
    text: str                       # dialog "Cookies"
    ref: str | None = None          # the dialog's own ref, when the outline has one
    close: Candidate | None = None  # the control inside it that most likely closes it
    # an overlay with no dialog role (cover_blocker): how to find it, and what closes it when the outline
    # gives that no ref, as locators ({"css": ...}) the page itself reported
    locator: dict[str, Any] | None = None
    close_locator: dict[str, Any] | None = None
    close_text: str | None = None

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"text": self.text}
        if self.ref:
            out["ref"] = self.ref
        if self.locator:
            out["locator"] = self.locator
        if self.close is not None:
            out["close"] = self.close.as_dict()
        elif self.close_locator:
            out["close"] = {"text": self.close_text or "", "locator": self.close_locator}
        return out


def _blocks(n: Node) -> bool:
    return n.role in BLOCKING_ROLES or any(f in ("modal", "modal=true") for f in n.flags)


def blocking(outline: Outline | str, *, skip: Iterable[str] = ()) -> Blocker | None:
    """The topmost dialog, alertdialog or modal region: the last outermost one in page order (a
    page puts what it opens last on top). `skip`: names of dialogs the caller expects (a flow's
    own anchors), never reported."""
    page = Outline.parse(outline) if isinstance(outline, str) else outline
    skipped = {_norm(s) for s in skip}
    found = [n for n in page.nodes if _blocks(n) and _norm(n.name) not in skipped
             and not any(_blocks(a) for a in page.ancestors(n.index))]
    if not found:
        return None
    top = found[-1]
    return Blocker(text=page.line(top.index, anchor=False, ref=False), ref=top.ref, close=closer(page, top))


def closes(name: str) -> bool:
    """Does this name or text say it closes what it sits in (Close, ×, No thanks, Reject all, Got it...)?"""
    return bool(_CLOSE_RE.match((name or "").strip()))


def closer(page: Outline, dialog: Node) -> Candidate | None:
    """The element inside `dialog` whose name says it closes it (Close, Accept, Not now...): a button or a
    link first, then anything else with a ref (a page's "Close" is often a paragraph or a span)."""
    best: tuple[int, Node] | None = None
    for i in page.descendants(dialog.index):
        n = page.nodes[i]
        if n.ref is None or not closes(n.name):
            continue
        rank = (0 if re.match(r"(close|dismiss|x|×|✕)\b", n.name.strip(), re.IGNORECASE) else 1) + \
            (0 if n.role in ("button", "link") else 2)
        if best is None or rank < best[0]:
            best = (rank, n)
    if best is None:
        return None
    n = best[1]
    return Candidate(ref=n.ref or "", text=page.line(n.index, ref=False), why="closes it, by its name")


def cover_blocker(outline: Outline | str, cover: dict[str, Any] | None) -> Blocker | None:
    """What stands in the way when no dialog role says so: the overlay the page reported on top (at the
    failed target, or at the page's centre: FlowDriver.cover), as {role, name, tag, text, css, close:
    [{text, css}]}. Its own ref and its closer's come from the outline when one node there matches,
    else the brief carries the page's CSS for them, so a dismiss can still name both."""
    if not cover or not cover.get("css"):
        return None
    page = Outline.parse(outline) if isinstance(outline, str) else outline
    role, name = cover.get("role") or "", clip(_norm(str(cover.get("name") or "")), NAME_CHARS)
    label = f'{role or cover.get("tag") or "element"}' + (f' "{name}"' if name else "")
    text = clip(_norm(str(cover.get("text") or "")), 60)
    shown = label if name or not text else f'{label} with "{text}"'
    node = page.by_ref(str(cover["ref"])) if cover.get("ref") else None  # the driver placed it (FlowDriver.cover)
    if node is None:
        own = [n for n in page.nodes if n.ref and role and n.role == role and name and n.name == name]
        node = own[0] if len(own) == 1 else None
    close = closer(page, node) if node is not None else None
    close_locator = close_text = None
    if close is None:
        for c in cover.get("close") or []:
            words = _norm(str(c.get("text") or ""))
            if not closes(words):
                continue
            named = [n for n in page.nodes if n.ref and _norm(n.name) == words]
            if len(named) == 1:  # the one element on the page with that name: the outline's ref for it
                n = named[0]
                close = Candidate(ref=n.ref or "", text=page.line(n.index, ref=False), why="closes it, by its name")
            elif c.get("css"):
                close_locator, close_text = {"css": str(c["css"])}, clip(words, 40)
            break
    return Blocker(text=shown, ref=node.ref if node is not None else None, close=close,
                   locator={"css": str(cover["css"])}, close_locator=close_locator, close_text=close_text)
