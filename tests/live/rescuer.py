"""The live suite's rescuer: a small scripted policy, not a model, so every run decides the same way.

It reads only what an outside agent gets: the rescue brief (docs/design/rescue.md, 4.3), and the
answers of browser_find and browser_inspect. Never a snapshot of the whole page and never a
screenshot (the Meter refuses one). The policy:

1. Something blocks the page (the brief's `blocking`): find the buttons inside it and dismiss with
   the one whose name says no (reject, only necessary, disagree, close), else the one that says yes.
2. Otherwise take the top candidate and inspect it. Covered by something: dismiss that (its own
   close control, or a button inside it found the same way). Not covered: relocate to it, keeping
   the old locator as the primary (`keep_old`), so the repair adds an alternate.
3. Nothing to pick: give up with the reason.

The decisions are pure functions of those tool answers (tested offline on recorded answers in
test_harness.py); `rescue` makes the calls.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from live.meter import Meter

# Most refusing first: a rescuer answers a consent dialog with the least it can agree to.
DISMISS_WORDS = ("reject all", "reject", "only necessary", "necessary only", "disagree", "decline", "deny",
                 "no thanks", "not now", "close", "dismiss", "got it", "ok", "accept", "agree", "continue")
_REF = re.compile(r"\[ref=([a-z0-9]+)\]")
_NAME = re.compile(r'^\s*([a-z]+)(?:\s+"((?:[^"\\]|\\.)*)")?')


@dataclass(frozen=True)
class Fix:
    kind: str                     # relocate | dismiss | give_up
    args: dict[str, Any] = field(default_factory=dict)
    why: str = ""

    def call_args(self, run_id: str) -> dict[str, Any]:
        return {"id": run_id, "kind": self.kind, **self.args}


@dataclass(frozen=True)
class Element:
    ref: str
    role: str
    name: str

    @classmethod
    def from_line(cls, line: str) -> Element | None:
        """`button "Save" [ref=e12] within region "Profile"` -> Element; None without a ref."""
        ref = _REF.search(line)
        head = _NAME.match(line)
        if ref is None or head is None:
            return None
        return cls(ref.group(1), head.group(1), head.group(2) or "")


def role_and_name(text: str) -> tuple[str, str] | None:
    """`button "Publish" within dialog "Create post"` -> ("button", "Publish"): how a brief names an element."""
    head = _NAME.match(text or "")
    return (head.group(1), head.group(2) or "") if head else None


def matches_of(find: dict[str, Any] | None) -> list[Element]:
    """The elements a browser_find answer lists, in its order."""
    out = []
    for line in (find or {}).get("matches") or []:
        el = Element.from_line(str(line))
        if el is not None:
            out.append(el)
    return out


def dismiss_choice(elements: list[Element]) -> Element | None:
    """The control that answers a popup with the least: the first DISMISS_WORDS hit, in that order."""
    for word in DISMISS_WORDS:
        for el in elements:
            if word in el.name.lower():
                return el
    return None


def candidates_of(brief: dict[str, Any]) -> list[dict[str, Any]]:
    """The brief's candidates with a ref, leaving out what an earlier fix of this step tried and did not hold."""
    return [c for c in brief.get("candidates") or [] if isinstance(c, dict) and c.get("ref")
            and not str(c.get("why") or "").startswith("tried before")]


def blocking_of(brief: dict[str, Any]) -> dict[str, Any] | None:
    b = brief.get("blocking")
    return b if isinstance(b, dict) and b.get("ref") else None


def covering_of(inspect: dict[str, Any] | None) -> dict[str, Any] | None:
    cover = (inspect or {}).get("covered_by")
    return cover if isinstance(cover, dict) else None


def decide_relocate(top: dict[str, Any], inspect: dict[str, Any] | None) -> Fix | None:
    """The top candidate, unless inspecting it shows something on top of it (then None: dismiss)."""
    if covering_of(inspect) is not None:
        return None
    return Fix("relocate", {"ref": top["ref"], "keep_old": True},
               f"top candidate {top.get('text', top['ref'])} ({top.get('why', 'ranked first')})")


def decide_dismiss(blocker_ref: str, inside: list[Element], close: dict[str, Any] | None = None) -> Fix | None:
    """Press what closes the blocker: its own close control when the tool named one, else the button inside."""
    if close and close.get("ref"):
        return Fix("dismiss", {"ref": close["ref"], "when": blocker_ref}, f"close control {close.get('text', '')}")
    choice = dismiss_choice(inside)
    if choice is None:
        return None
    return Fix("dismiss", {"ref": choice.ref, "when": blocker_ref}, f'{choice.role} "{choice.name}" closes it')


async def find_again(meter: Meter, on: str, text: str) -> str | None:
    """A fresh ref for an element the brief named, when its ref is refused: find it by role and name,
    as an agent does after ref_not_found. None unless exactly one element matches."""
    rn = role_and_name(text)
    if rn is None or not rn[1]:
        return None
    res = await meter.call("browser_find", {"on": on, "role": rn[0], "name": rn[1]}, role="rescuer")
    hits = [el for el in matches_of(res.data) if el.role == rn[0] and el.name == rn[1]]
    return hits[0].ref if len(hits) == 1 else None


async def find_inside(meter: Meter, on: str, ref: str) -> list[Element]:
    """The buttons inside an element, then its links and anything clickable named like a close."""
    found: list[Element] = []
    for role in ("button", "link"):
        res = await meter.call("browser_find", {"on": on, "role": role, "within": ref}, role="rescuer")
        found += matches_of(res.data)
        if dismiss_choice(found) is not None:
            break
    if dismiss_choice(found) is None:
        res = await meter.call("browser_find", {"on": on, "text": "close", "within": ref}, role="rescuer")
        found += matches_of(res.data)
    return found


async def decide(meter: Meter, on: str, brief: dict[str, Any]) -> Fix:
    """One decision from the brief, with browser_find and browser_inspect only."""
    named = brief.get("blocking") if isinstance(brief.get("blocking"), dict) else None
    if named and not named.get("ref") and isinstance(named.get("close"), dict):
        # an overlay with no ref of its own (a plain div): the brief names what closes it, and a dismiss with
        # nothing named presses that and stands on the overlay (run_rescue's default)
        return Fix("dismiss", {}, f"the brief's close {named['close'].get('text', '')}")
    blocker = blocking_of(brief)
    if blocker is not None:
        inside = await find_inside(meter, on, blocker["ref"])
        if not inside and (again := await find_again(meter, on, blocker.get("text", ""))):
            blocker = {**blocker, "ref": again, "close": None}
            inside = await find_inside(meter, on, again)
        fix = decide_dismiss(blocker["ref"], inside, blocker.get("close"))
        if fix is not None:
            return fix
    cands = candidates_of(brief)
    if cands:
        top = cands[0]
        res = await meter.call("browser_inspect", {"on": on, "ref": top["ref"]}, role="rescuer")
        if res.error and (again := await find_again(meter, on, top.get("text", ""))):
            top = {**top, "ref": again, "why": f"{top.get('why', '')}; the brief's ref was refused, found again"}
            res = await meter.call("browser_inspect", {"on": on, "ref": again}, role="rescuer")
        relocate = decide_relocate(top, res.data if not res.error else None)
        if relocate is not None:
            return relocate
        cover = covering_of(res.data) or {}
        if cover.get("ref"):
            fix = decide_dismiss(cover["ref"], await find_inside(meter, on, cover["ref"]), cover.get("close"))
            if fix is not None:
                return fix
    return Fix("give_up", {"reason": "the brief named no candidate and nothing that blocks the page"},
               "nothing to pick")
