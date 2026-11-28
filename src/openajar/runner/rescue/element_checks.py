"""The checks that stand where a person's yes stood (docs/design/rescue.md 2 and 13, A3): is the element a fix
names the right one, with no person and no model? Pure: every check reads the page's outline and the element's
own attributes (as the driver read them), so the same page gives the same answer, and a refusal names the check.

A fix that **relocates a step that may publish** (the commit above all) is held to every one of these:

- `one_element`: its locator resolves to exactly one element on the page now;
- `visible`: that element shows (it has a box of some size on screen, and a ref in the outline);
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
  the commit relocated onto the same button, would post twice).

A click a fix **adds** (an insert, a dismiss, an interruption) is held to `one_element`, `visible`, `enabled`,
`frame`, `destructive` and `once`, and to:

- `flow_element`: it is not the element any of the flow's steps from the failed one on (their alternates and
  the commit included) finds on the page now, so a fix never presses the commit early or does a later step's
  work out of order;
- `raise`: on a flow that publishes nothing (its effect, as the run was authorized, is read or draft), a click a
  fix adds must say it closes something (Close, Reject all, Not now, Got it...), so a fix never turns a flow
  that reads or drafts into one that posts: the click that would make it commit is never one that, say, posts;
- `cover` (a dismiss): it sits inside what stands in the way (the `when` element), or it is the node's own
  close candidate for it, or, for an overlay the outline cannot place (found by CSS), its name says it closes
  (Close, Reject all, Not now); and what stands in the way is not one of the flow's own dialogs (the composer
  is not a popup).

Every fix, of every kind, is held to one check of the page first:

- `verification`: the page does not ask whether a person is there ("I am not a robot", "confirm you are a person",
  VERIFICATION). The node's signals know the vendors' challenge pages, and a run on one fails with its signal
  before any stop; a site's own check reaches the stop as a plain `element_not_found`, and a fix there would be a
  flow clicking its way past a verification step (docs/RESPONSIBLE-USE.md). It goes to a person instead.

The pilot is held to one more (`candidate`, pilot/repair.py): on a step that may publish it may only pick one of
the brief's ranked candidates, by index, and an added click only the brief's own close.
"""

from __future__ import annotations

import re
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
    closes,
    matches_in,
    unseen,
)

# Words that mark an element as destructive or as leaving the flow, per language, matched as whole words
# (casefolded) in its name, its text and its attributes (DESTRUCTIVE_ATTRS). Small on purpose: each is a word a
# site puts on a button that loses work, ends a session or spends money. A dismiss's "Close", "Reject all", "Not
# now" and "Got it" hold none of them. docs/WORKFLOWS.md ("Rescue and repairs") prints the same list.
DESTRUCTIVE: dict[str, tuple[str, ...]] = {
    "en": ("delete", "remove", "discard", "cancel", "log out", "logout", "log off", "sign out", "signout",
           "deactivate", "close account", "erase", "wipe", "pay", "buy", "purchase", "checkout", "check out",
           "place order", "order now", "subscribe", "unsubscribe", "leave", "trash", "destroy", "revoke", "reset"),
    "lt": ("ištrinti", "pašalinti", "atmesti juodraštį", "atšaukti", "atsijungti", "deaktyvuoti", "mokėti",
           "apmokėti", "pirkti", "užsakyti", "prenumeruoti", "išeiti"),
    "de": ("löschen", "entfernen", "verwerfen", "abbrechen", "abmelden", "ausloggen", "deaktivieren", "bezahlen",
           "kaufen", "bestellen", "abonnieren", "verlassen"),
    "fr": ("supprimer", "retirer", "annuler", "déconnexion", "se déconnecter", "désactiver", "payer", "acheter",
           "commander", "s'abonner", "quitter"),
    "es": ("eliminar", "borrar", "descartar", "cancelar", "cerrar sesión", "desactivar", "pagar", "comprar",
           "suscribirse", "salir"),
}
DESTRUCTIVE_TYPES = frozenset({"reset"})  # an <input type=reset> or <button type=reset> empties the form
# the attributes read for those words: what labels an element without being its visible name
DESTRUCTIVE_ATTRS = ("aria-label", "aria-description", "aria-roledescription", "title", "value", "name", "id",
                     "data-testid", "data-test", "data-qa", "data-action")
_WORDS_RE = re.compile("|".join(sorted((re.escape(w) for ws in DESTRUCTIVE.values() for w in ws), key=len,
                                       reverse=True)))

# Phrases of a page that asks whether a person is there, per language, matched as whole phrases (casefolded)
# anywhere on the outline: a heading, a label, a checkbox's name. A fix on such a page is refused (`check_page`).
VERIFICATION: dict[str, tuple[str, ...]] = {
    "en": ("not a robot", "are you a robot", "are you human", "are you a human", "verify you are human",
           "verify that you are human", "verify you are a human", "confirm you are human", "confirm you are a person",
           "confirm that you are a person", "confirm you're a person", "confirm you're human", "prove you are human",
           "prove you're human", "human verification", "captcha", "press and hold", "checking your browser",
           "verify you are not a bot", "not a bot", "security check"),
    "lt": ("nesu robotas", "nesate robotas", "patvirtinkite, kad esate žmogus", "saugumo patikra"),
    "de": ("kein roboter", "bestätigen sie, dass sie ein mensch sind", "sicherheitsprüfung"),
    "fr": ("pas un robot", "confirmez que vous êtes humain", "vérification de sécurité"),
    "es": ("no soy un robot", "confirma que eres humano", "verificación de seguridad"),
}
_VERIFY_RE = re.compile("|".join(sorted((re.escape(w) for ws in VERIFICATION.values() for w in ws), key=len,
                                        reverse=True)))

RELOCATE_CHECKS = ("one_element", "visible", "enabled", "frame", "role", "anchor", "destructive", "once")
ADDED_CHECKS = ("one_element", "visible", "enabled", "frame", "flow_element", "raise", "destructive", "once")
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
    # {locator: ref}: the outline's ref of the one element a locator resolves to, as the browser placed it by the
    # run's own rules (FlowDriver.locator_lines, keyed by `key`); None when no browser was asked (a reuse at the
    # stop: checked again when it presses). A name the outline spells otherwise than the browser cannot hide it
    placed: dict[str, str] | None = None

    @classmethod
    def of(cls, outline: Outline | str, **kw: Any) -> Page:
        return cls(Outline.parse(outline) if isinstance(outline, str) else outline, **kw)


def destructive_words(*texts: str | None) -> list[str]:
    """The DESTRUCTIVE words in these texts, whole words only, casefolded."""
    found: list[str] = []
    for text in texts:
        low = " ".join(str(text or "").casefold().split())
        for m in _WORDS_RE.finditer(low):
            before = low[m.start() - 1] if m.start() else " "
            after = low[m.end()] if m.end() < len(low) else " "
            if not (before.isalnum() or after.isalnum()) and m.group(0) not in found:
                found.append(m.group(0))
    return found


def verification_words(*texts: str | None) -> list[str]:
    """The VERIFICATION phrases in these texts, whole phrases only, casefolded."""
    found: list[str] = []
    for text in texts:
        low = " ".join(str(text or "").casefold().replace("\u2019", "'").split())
        for m in _VERIFY_RE.finditer(low):
            before = low[m.start() - 1] if m.start() else " "
            after = low[m.end()] if m.end() < len(low) else " "
            if not (before.isalnum() or after.isalnum()) and m.group(0) not in found:
                found.append(m.group(0))
    return found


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
    if n.ref is None or unseen(n):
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
                   attributes: dict[str, str] | None = None) -> int:
    """A relocate of a step that may publish (the module's docstring). Returns the element's outline index."""
    i = place(page, new, "the new element")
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
    _destructive(page, i, attributes, allowed=destructive_words(old.name if old is not None else None))
    _once(page, i)
    return i


def check_added_click(page: Page, loc: Locator, *, attributes: dict[str, str] | None = None,
                      when: Locator | None = None, close_ref: str | None = None, dismiss: bool = False) -> int:
    """A click a fix adds (the module's docstring). Returns the element's outline index."""
    i = place(page, loc, "the element to click")
    _shows(page, i)
    _framed(page, i, ())
    if dismiss:
        _covers(page, i, when, close_ref)
    if i in page.flow_elements:
        raise CheckFailed("flow_element", f"{page.outline.line(i, ref=False)} is what one of the flow's own steps "
                                          "acts on (its commit, or a later step): a fix never presses it early")
    if not page.publishes and not closes(page.outline.nodes[i].name or page.outline.nodes[i].text):
        raise CheckFailed("raise", f"the flow publishes nothing, and {page.outline.line(i, ref=False)} does not say "
                                   "it closes something (Close, Reject all, Not now...): a fix never makes it post")
    _destructive(page, i, attributes)
    _once(page, i)
    return i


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
    if not cover and when is not None and closes(node.name or node.text):
        return  # an overlay the outline cannot place (css): the element must say it closes (Close, Reject all...)
    if not any(page.outline.inside(c, i) for c in cover):
        raise CheckFailed("cover", f"{page.outline.line(i, ref=False)} is not inside what stands in the way"
                                   + (f" ({when.describe()})" if when is not None else "")
                                   + ", and it is not the close the node found for it")


def checks_for(*, publishing: bool) -> dict[str, str]:
    """What the node will check per fix kind for this step (the brief's `checks`), compact: each value lists the
    checks past `one_element`, which every fix's element must pass. A relocate of a step that publishes nothing
    is held to `one_element` alone, so it has no entry."""
    added = " ".join(c for c in ADDED_CHECKS if c != "one_element")
    out = {"insert": added, "dismiss": "as insert, and cover"}
    if publishing:
        out = {"relocate": " ".join(c for c in RELOCATE_CHECKS if c != "one_element"), **out}
    return out


def locators_hit(page: Page, locs: Iterable[Locator]) -> frozenset[int]:
    """The outline indexes these locators (rendered) find on the page now, each that finds one or a few."""
    out: set[int] = set()
    for loc in locs:
        hits = quiet_hits(page, loc)
        if 0 < len(hits) <= 3:
            out.update(hits)
    return frozenset(out)
