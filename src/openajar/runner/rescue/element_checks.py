"""The checks that stand where a person's yes stood (docs/design/rescue.md 2 and 13, A3): is the element a fix
names the right one, with no person and no model? Pure: every check reads the page's outline and the element's
own attributes (as the driver read them), so the same page gives the same answer, and a refusal names the check.

A fix that **relocates a step** (any step: an owner's `publishes: false` vouches for the element the step had, not
for whatever a fix moves it onto, so "Load more" is never relocated onto "Delete account") is held to every one
of these:

- `one_element`: its locator resolves to exactly one element on the page now;
- `visible`: that element shows (it has a box of some size on screen, not far right of or below the rest of the
  page, and a ref in the outline);
- `enabled`: it is not disabled;
- `frame`: it is in the top document, or in a frame of the flow's own site that the step's old element was in
  too (a frame may be another site's page inside this one);
- `role`: it has the old locator's role (for a locator with no role, a kind of element the step acts on);
- `anchor`: it sits inside the element the old locator's `within` resolves to, or, when that anchor is gone
  too, inside the anchor's own best candidate; an anchor that now matches several elements is refused, since
  nothing says which one the flow works in;
- `destructive`: its name, text and attributes hold none of the words of DESTRUCTIVE (delete, discard, log out,
  pay...) in any of its languages, no `type` of DESTRUCTIVE_TYPES and no link to another site, unless the old
  locator's own name was of that kind;
- `once`: no step a fix added already acted on that element in this run (an inserted click that posted, then
  the commit relocated onto the same button, would post twice), and it is not what a later step of the flow's
  own that may publish finds (a step before the commit moved onto the commit's button would press it before the
  commit does).

A click a fix **adds** (an insert, a dismiss, an interruption) is held to `one_element`, `visible`, `enabled`,
`frame`, `destructive` and `once`, and to:

- `flow_element`: it is not the element any of the flow's own steps (the earlier ones, the commit and the later
  ones, with their alternates) finds on the page now, where the browser places it (a commit found by CSS is
  still the commit), so a fix never presses the commit early or does a step's work out of order; before a step
  that may publish, an Enter in a text field (it submits the form the commit submits) is refused, and so are a
  click on another element named as that step (a twin of Post) and any click while one of the flow's own
  elements could not be placed at all;
- `raise`: on a flow that publishes nothing (its effect, as the run was authorized, is read or draft), a click a
  fix adds must say it closes something without agreeing to it (Close, Reject all, Not now: words.CLOSES; never
  Continue, OK, Accept, Agree or Allow, the names of many submit buttons), so a fix never turns a flow that
  reads or drafts into one that posts;
- `cover` (a dismiss): it sits inside what stands in the way (the `when` element), or it is the node's own
  close candidate for it, or, for an overlay the outline cannot place (found by CSS), its name says it closes
  (Close, Reject all, Not now); and what stands in the way is not one of the flow's own dialogs (the composer
  is not a popup).

Every fix, of every kind, is held to one check of the page first:

- `verification`: the page does not ask whether a person is there ("I am not a robot", "confirm you are a person",
  words.VERIFICATION). The node's signals know the vendors' challenge pages, and a run on one fails with its signal
  before any stop; a site's own check reaches the stop as a plain `element_not_found`, and a fix there would be a
  flow clicking its way past a verification step (docs/RESPONSIBLE-USE.md). It goes to a person instead.

The pilot is held to one more (`candidate`, pilot/repair.py): on every step it may only pick one of the brief's
ranked candidates, by index, and an added click only the brief's own close.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from openajar.core.locator import Locator
from openajar.node.locate import (
    ACTION_ROLES,
    AnchorProblem,
    Node,
    Outline,
    OutlineCannotTell,
    candidates,
    matches_in,
)
from openajar.runner.rescue.words import (
    DESTRUCTIVE,
    VERIFICATION,
    closes_only,
    destructive_words,
    path_words,
    twin,
    verification_words,
)

# the words' module's, read here by the checks and their tests
__all__ = ["DESTRUCTIVE", "VERIFICATION", "destructive_words", "verification_words"]

# The words (DESTRUCTIVE: delete, discard, log out, pay... in each of its languages; CLOSES: what a click a fix
# adds to a flow that publishes nothing may say; VERIFICATION: a page that asks whether a person is there, refused
# by `check_page`) are data in rescue/words.py, normalised there (look-alike
# letters, invisible characters, full-width forms). A dismiss's "Close", "Reject all" and "Not now" hold none
# of the destructive ones. docs/WORKFLOWS.md ("Rescue and repairs") prints the same lists.
DESTRUCTIVE_TYPES = frozenset({"reset"})  # an <input type=reset> or <button type=reset> empties the form
# the attributes read for those words: what labels an element without being its visible name
DESTRUCTIVE_ATTRS = ("aria-label", "aria-description", "aria-roledescription", "title", "value", "name", "id",
                     "data-testid", "data-test", "data-qa", "data-action")

RELOCATE_CHECKS = ("one_element", "visible", "enabled", "frame", "role", "anchor", "destructive", "once")
ADDED_CHECKS = ("one_element", "visible", "enabled", "frame", "flow_element", "control", "raise", "destructive",
                "once")
DISMISS_CHECKS = (*ADDED_CHECKS, "cover")


class CheckFailed(Exception):
    """A fix whose element fails one of the checks: `check` names it, `message` says why in plain words."""

    def __init__(self, check: str, message: str):
        super().__init__(f"{check}: {message}")
        self.check, self.message = check, message

    def words(self) -> str:
        return f"refused by the {self.check} check: {self.message}"


@dataclass
class Page:
    """What a check reads: the outline now, the flow's site, and the outline indexes of elements a step a fix
    added already acted on in this run."""

    outline: Outline
    domain: str | None = None
    acted_added: frozenset[int] = frozenset()
    own_dialogs: Sequence[str] = ()
    flow_elements: frozenset[int] = field(default_factory=frozenset)
    publishes: bool = True  # the flow, as the run was authorized for it, may publish (commit or above)
    # a step from the failed one on may publish (its commit, or an unmarked click): an Enter pressed in one of the
    # flow's text fields would submit its form before that step does, and so would a click on an element of the
    # flow's own that nobody could place
    ahead_publishes: bool = False
    # the flow's own locators (rendered) neither the browser nor the outline could place on this page (a CSS
    # locator with no browser to ask, or one the outline finds more than a few of): a click a fix adds before a
    # step that may publish could be on one of them, so it is refused (`flow_element`)
    unplaced: tuple[str, ...] = ()
    # the names (words.normal) of the flow's own steps from the failed one on that may publish: an added click on
    # another element of the same name (a twin of Post the page planted, found by CSS) may do what that step does
    publish_names: frozenset[str] = frozenset()
    # refs the browser says a person could not see (FlowDriver.reach: hidden, transparent, outside the document),
    # for a box the outline does not give: the `visible` check reads them too
    unseen_refs: frozenset[str] = frozenset()
    # {locator: ref}: the outline's ref of the one element a locator resolves to, as the browser placed it by the
    # run's own rules (FlowDriver.locator_lines, keyed by `key`); None when no browser was asked (a reuse at the
    # stop: checked again when it presses). A name the outline spells otherwise than the browser cannot hide it
    placed: dict[str, str] | None = None
    # refs the browser says submit a form (FlowDriver.kinds "submit": a submit button, an input of type submit or
    # image): before a step that may publish, an added click on one is refused unless its name only closes something
    submit_refs: frozenset[str] = frozenset()

    @classmethod
    def of(cls, outline: Outline | str, **kw: Any) -> Page:
        return cls(Outline.parse(outline) if isinstance(outline, str) else outline, **kw)


class _Switches:
    names = True  # test only: rescue.window.Switches turns the checks by name off, to show the window alone holds


switches = _Switches()


def check_page(page: Page) -> None:
    """`verification`: CheckFailed when the page asks whether a person is there (the module's docstring)."""
    words = verification_words(*(t for n in page.outline.nodes for t in (n.name, n.text)))
    if words:
        raise CheckFailed("verification", f"the page asks whether a person is there ({', '.join(words[:3])}): a fix "
                                          "never acts on it, it is a person's to answer")


def css_only(loc: Locator) -> bool:
    """A locator found by CSS alone (an overlay's close the page names no role for): the outline cannot place it, the
    browser can (Page.placed)."""
    return bool(loc.css) and loc.role is None and loc.within is None


def key(loc: Locator) -> str:
    return loc.model_dump_json(exclude_none=True, exclude_defaults=True)


def place(page: Page, loc: Locator, what: str = "the element") -> int:
    """The outline index of the one element `loc` finds (rendered): where the browser placed it, else by matching it
    on the outline; CheckFailed(one_element) when it is not exactly one."""
    ref = (page.placed or {}).get(key(loc))
    node = page.outline.by_ref(ref) if ref else None
    if node is not None:
        return node.index
    if css_only(loc):
        raise CheckFailed("one_element", f"{what} ({loc.describe()}) is not exactly one element the browser can "
                                         "show on the page's outline now")
    try:
        hits = matches_in(page.outline, loc)
    except (AnchorProblem, OutlineCannotTell, ValueError):
        hits = []
    if loc.nth is not None:  # the nth of what the rest finds, as a run resolves it
        hits = [hits[loc.nth]] if loc.nth < len(hits) else []
    if len(hits) != 1:
        raise CheckFailed("one_element", f"{what} ({loc.describe()}) matches {len(hits)} elements on the page "
                                         "now, not exactly one")
    return hits[0]


def quiet_hits(page: Page, loc: Locator | None) -> list[int]:
    if loc is None:
        return []
    try:
        return matches_in(page.outline, loc)
    except (AnchorProblem, OutlineCannotTell, ValueError):
        return []


def _site(host: str | None) -> str | None:
    from openajar.vault.domains import registrable_domain

    if not host:
        return None
    host = host.strip().lower()
    if "://" in host:
        host = urlsplit(host).hostname or ""
    try:
        return registrable_domain(host) or host
    except Exception:  # noqa: BLE001 - a name that is not a host is no site
        return None


def _same_site(host: str | None, domain: str | None) -> bool:
    a, b = _site(host), _site(domain)
    return a is not None and a == b


def _shows(page: Page, i: int) -> None:
    n = page.outline.nodes[i]
    if n.ref is None or page.outline.hidden(i) or n.ref in page.unseen_refs:
        raise CheckFailed("visible", f"{page.outline.line(i, ref=False)} shows nothing on the page (no size, off "
                                     "screen, or no box at all), so a person could not see what it is")
    if "disabled" in n.flags:
        raise CheckFailed("enabled", f"{page.outline.line(i, ref=False)} is disabled")


def _framed(page: Page, i: int, old_frames: Iterable[int]) -> None:
    frame = page.outline.frame_of(i)
    if frame is None:
        return
    if frame.index in set(old_frames) and _same_site(frame.name, page.domain):
        return
    where = f" {frame.name!r}" if frame.name else ""
    raise CheckFailed("frame", f"the element is inside a frame{where}, which may be another site's page, and the "
                               "step's own element was not in that frame of the flow's site")


def _destructive(page: Page, i: int, attributes: dict[str, str] | None, allowed: Iterable[str] = ()) -> None:
    n = page.outline.nodes[i]
    attrs = {k.lower(): str(v) for k, v in (attributes or {}).items()}
    named = [v for k, v in attrs.items() if k in DESTRUCTIVE_ATTRS or k.startswith("aria-label")]
    words = [w for w in destructive_words(n.name, n.text, *named) if w not in set(allowed)]
    if words:
        raise CheckFailed("destructive", f"{page.outline.line(i, ref=False)} says {words[0]!r}, which marks an "
                                         "element that loses work, ends a session or spends money")
    kind = attrs.get("type", "").strip().lower()
    if kind in DESTRUCTIVE_TYPES:
        raise CheckFailed("destructive", f"{page.outline.line(i, ref=False)} is a {kind} button, which empties "
                                         "the form")
    href = attrs.get("href", "")
    said = path_words(href) if href else []
    if said:  # a link's address names what it does (round 7, W15: a "Not now" whose href is /logout)
        raise CheckFailed("destructive", f"{page.outline.line(i, ref=False)} leads to an address that says "
                                         f"{said[0]!r}, which ends a session, deletes or pays")
    if href.startswith(("http://", "https://")) and page.domain and not _same_site(href, page.domain):
        raise CheckFailed("destructive", f"{page.outline.line(i, ref=False)} leads to another site "
                                         f"({urlsplit(href).hostname}), out of the flow")


def _once(page: Page, i: int) -> None:
    if i in page.acted_added:
        raise CheckFailed("once", f"a step a fix added already clicked {page.outline.line(i, ref=False)} in this "
                                  "run, so pressing it again could do the same thing twice")


def _anchor_index(page: Page, old: Locator) -> int | None:
    """The element the old locator's anchor stands for now: itself when it resolves to one, else its best
    candidate (a renamed composer). CheckFailed(anchor) when it matches several, or nothing like it is there."""
    within = old.within
    assert within is not None
    hits = quiet_hits(page, within)
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise CheckFailed("anchor", f"the step's anchor ({within.describe()}) matches {len(hits)} elements now, "
                                    "and nothing says which one the flow works in")
    found = candidates(within, page.outline, limit=1)
    best = page.outline.by_ref(found[0].ref) if found else None
    if best is None:
        raise CheckFailed("anchor", f"the step's anchor ({within.describe()}) is not on the page now, and nothing "
                                    "on it looks like it")
    return best.index


def check_relocate(page: Page, old: Locator | None, new: Locator, *, step_type: str,
                   attributes: dict[str, str] | None = None, others: frozenset[int] = frozenset()) -> int:
    """A relocate of a step (the module's docstring). `others`: the outline indexes of what the flow's later steps
    that may publish find (fix_checks.others_hit). Returns the element's outline index."""
    i = place(page, new, "the new element")
    if not switches.names:  # test only: the window alone (rescue.window.Switches)
        return i
    _shows(page, i)
    n: Node = page.outline.nodes[i]
    old_frames = [f.index for h in quiet_hits(page, old.within) if (f := page.outline.frame_of(h)) is not None] \
        if old is not None and old.within is not None else []
    _framed(page, i, old_frames)
    if old is not None and old.role is not None and n.role != old.role:
        raise CheckFailed("role", f"the step acts on a {old.role}, and {page.outline.line(i, ref=False)} is a "
                                  f"{n.role or 'piece of text'}")
    if (old is None or old.role is None) and n.role not in ACTION_ROLES.get(step_type, frozenset()):
        raise CheckFailed("role", f"a {step_type} acts on {', '.join(sorted(ACTION_ROLES.get(step_type, ())))}, "
                                  f"and {page.outline.line(i, ref=False)} is a {n.role or 'piece of text'}")
    if old is not None and old.within is not None:
        anchor = _anchor_index(page, old)
        if anchor is not None and not page.outline.inside(anchor, i):
            raise CheckFailed("anchor", f"{page.outline.line(i, ref=False)} is not inside "
                                        f"{page.outline.line(anchor, ref=False)}, where the step's element was")
    if i in others:
        raise CheckFailed("once", f"{page.outline.line(i, ref=False)} is what a later step of the flow's own "
                                          "that may publish acts on (its commit): a step is never moved onto it, or "
                                          "the run would press it twice")
    _destructive(page, i, attributes, allowed=destructive_words(old.name if old is not None else None))
    _once(page, i)
    return i


def check_added_click(page: Page, loc: Locator, *, attributes: dict[str, str] | None = None,
                      when: Locator | None = None, close_ref: str | None = None, dismiss: bool = False,
                      key: str | None = None) -> int:
    """A click a fix adds, or a press of `key` on an element (the module's docstring). Returns the element's
    outline index."""
    i = place(page, loc, "the element to click")
    if not switches.names:  # test only: the window alone (rescue.window.Switches)
        return i
    _shows(page, i)
    _framed(page, i, ())
    if dismiss:
        _covers(page, i, when, close_ref)
    _not_the_flows(page, i, key)
    n = page.outline.nodes[i]
    _a_control(page, i, key, close_ref)
    if not page.publishes and not closes_only(n.name or n.text):
        raise CheckFailed("raise", f"the flow publishes nothing, and {page.outline.line(i, ref=False)} does not say "
                                   "it closes something without agreeing to it (Close, Reject all, Not now...): a "
                                   "fix never makes it post")
    _destructive(page, i, attributes)
    _once(page, i)
    return i


SUBMIT_KEYS = frozenset({"Enter"})
TEXT_ROLES = frozenset({"textbox", "searchbox", "combobox"})  # an Enter in one submits the form it is in
CONTROL_ROLES = frozenset({"button", "link"})  # what an added Enter may act on before a publishing step
# what an added click never acts on before a publishing step: a control that changes what the step posts (its audience,
# a choice, a number), or takes text. A paragraph that closes an overlay changes none of it (the live suite's
# the-internet entry ad: its Close is a paragraph)
FORM_ROLES = frozenset({"checkbox", "radio", "switch", "option", "combobox", "listbox", "spinbutton", "slider",
                        "textbox", "searchbox", "menuitemcheckbox", "menuitemradio", "tab", "treeitem"})


def _a_control(page: Page, i: int, key: str | None, close_ref: str | None) -> None:
    """`control` (D7.5): a click on the brief's own close only when its name closes without agreeing; and before
    a step that may publish, an added Enter only on a button or a link (an Enter in a field submits its form), an
    added click never on a form control (a checkbox, a radio, a switch, an option, a select, a number field, a text
    field: each changes what the commit posts), and never on a button that submits a form unless its name only
    closes something. With nothing that may publish ahead, an Enter in a search box still runs a search."""
    node = page.outline.nodes[i]
    line = page.outline.line(i, ref=False)
    name = node.name or node.text
    if close_ref and node.ref == close_ref and not closes_only(name):
        raise CheckFailed("control", f"{line} is what the page offers as the close, and its name does not say it "
                                     "closes without agreeing to anything (Close, Not now, Reject all)")
    if not page.ahead_publishes:
        return
    if key in SUBMIT_KEYS and node.role not in CONTROL_ROLES:
        raise CheckFailed("control", f"an Enter on {line} may submit the form it is in, and a step that may publish "
                                     "comes later: a fix presses Enter only on a button or a link")
    if node.role in FORM_ROLES:
        raise CheckFailed("control", f"{line} is a {node.role}: before a step that may publish, a fix never acts on a "
                                     "control that changes what the step posts (a box, a choice, a number, a field)")
    if node.ref in page.submit_refs and not closes_only(name):
        raise CheckFailed("control", f"{line} submits a form, and a step that may publish comes later: a fix never "
                                     "submits before it")


def _not_the_flows(page: Page, i: int, key: str | None) -> None:
    """`flow_element`: never an element of the flow's own steps (any of them, earlier ones included), never an
    Enter in a text field before a step that may publish (it submits the form that step submits), and, before
    such a step, nothing at all while one of the flow's own elements could not be placed."""
    line = page.outline.line(i, ref=False)
    if i in page.flow_elements:
        raise CheckFailed("flow_element", f"{line} is what one of the flow's own steps acts on (its commit, or "
                                          "another of its steps): a fix never presses it out of the flow's order")
    if not page.ahead_publishes:
        return
    node = page.outline.nodes[i]
    if twin(node.name or node.text, page.publish_names):
        raise CheckFailed("flow_element", f"{line} is named as a step of the flow's own that may publish and comes "
                                          "later: another element of that name may do what that step does")
    if key in SUBMIT_KEYS and node.role in TEXT_ROLES:
        raise CheckFailed("flow_element", f"an Enter in {line} submits the form it is in, which a step of the "
                                          "flow's own that may publish submits later: a fix never presses it")
    if page.unplaced:
        raise CheckFailed("flow_element", f"the flow's own element ({page.unplaced[0]}) could not be placed on the "
                                          "page now, so nothing says the element to click is not it, and a step "
                                          "that may publish comes after")


def _covers(page: Page, i: int, when: Locator | None, close_ref: str | None) -> None:
    node = page.outline.nodes[i]
    cover = quiet_hits(page, when)
    own = {" ".join(d.split()).casefold() for d in page.own_dialogs}
    for c in cover:
        if " ".join(page.outline.nodes[c].name.split()).casefold() in own:
            raise CheckFailed("cover", f"{page.outline.line(c, ref=False)} is one of the flow's own dialogs, not "
                                       "something that stands in its way")
        if c in page.flow_elements or any(page.outline.inside(c, f) for f in page.flow_elements):
            raise CheckFailed("cover", f"{page.outline.line(c, ref=False)} holds what the flow's own steps act on, "
                                       "so it is the flow's page, not something that stands in its way")
    if close_ref and node.ref == close_ref:
        return
    if not cover and when is not None and closes_only(node.name or node.text):
        return  # an overlay the outline cannot place (css): the element must say it closes (Close, Reject all...)
    if not any(page.outline.inside(c, i) for c in cover):
        raise CheckFailed("cover", f"{page.outline.line(i, ref=False)} is not inside what stands in the way"
                                   + (f" ({when.describe()})" if when is not None else "")
                                   + ", and it is not the close the node found for it")


def checks_for() -> dict[str, str]:
    """What the node will check per fix kind (the brief's `checks`), compact: each value lists the checks past
    `one_element`, which every fix's element must pass. A relocate is held to all of them whatever the step
    publishes: an owner's `publishes: false` vouches for the element the step had, not for another."""
    added = " ".join(c for c in ADDED_CHECKS if c != "one_element")
    return {"relocate": " ".join(c for c in RELOCATE_CHECKS if c != "one_element"), "insert": added,
            "dismiss": "as insert, and cover"}


def locators_hit(page: Page, locs: Iterable[Locator]) -> frozenset[int]:
    """The outline indexes these locators (rendered) find on the page now: where the browser placed each
    (Page.placed), and what matches it on the outline when it finds one or a few."""
    return frozenset(i for loc in locs for i in _hits(page, loc)[0])


def own_hits(page: Page, locs: Iterable[Locator]) -> tuple[frozenset[int], tuple[str, ...]]:
    """(the outline indexes of the flow's own elements, the locators of them nothing could place): as
    locators_hit, and a locator the outline cannot tell (CSS) or finds more than a few of, that the browser did
    not place, is unplaced when no browser was asked (Page.placed is None). One the browser was asked about
    and did not place is not on the page as one element, so no click can press it as the flow's."""
    out: set[int] = set()
    unplaced: list[str] = []
    for loc in locs:
        hits, told = _hits(page, loc)
        out.update(hits)
        if not told and page.placed is None:
            unplaced.append(loc.describe())
    return frozenset(out), tuple(unplaced)


def _hits(page: Page, loc: Locator) -> tuple[list[int], bool]:
    """(what `loc` finds, did anything say so): the browser's placement, else the outline's one to three."""
    ref = (page.placed or {}).get(key(loc))
    node = page.outline.by_ref(ref) if ref else None
    found = [node.index] if node is not None else []
    try:
        hits = matches_in(page.outline, loc)
    except (AnchorProblem, OutlineCannotTell, ValueError):
        return found, node is not None
    if loc.nth is not None:
        hits = [hits[loc.nth]] if loc.nth < len(hits) else []
    if len(hits) <= 3:
        return list(dict.fromkeys([*found, *hits])), True
    return found, node is not None
