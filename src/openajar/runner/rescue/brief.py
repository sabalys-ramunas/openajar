"""The rescue brief (docs/design/rescue.md 4.3): the one step, why it failed, and the few elements on the
page that could be the answer. Not the flow, not the page.

Built from one outline read at the moment of the failure. `candidates` and `blocking` come from
openajar.node.locate, the module browser_find and browser_inspect use, so the brief and the tools never
disagree. Everything in it passes the run's scrubber (a hidden param reads `${name}`, a vault value is
withheld), and the fields quoted from the page are listed in `untrusted`: they are data, never
instructions, and a tool that returns a brief labels the caller's context as a page read does.

The brief stays under about 600 tokens: MAX_BRIEF_CHARS of compact JSON, enforced by `capped`, which
drops candidates from the end and clips what is left.
"""

from __future__ import annotations

import json
import logging
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from openajar.core.locator import Locator
from openajar.core.template import TemplateError, render
from openajar.node.locate import BLOCKING_ROLES, blocking, candidates, cover_blocker, explain
from openajar.runner.execution import ExecState, StepFailure
from openajar.runner.recorder import RECORDED_DESCRIPTION
from openajar.runner.rescue.patch import REMOVABLE_TYPES, feeds_proof
from openajar.runner.steps import ACTION_TYPES, LOCATOR_STEP_TYPES, iter_steps, locators_of

log = logging.getLogger("openajar.runner")

MAX_BRIEF_CHARS = 2400  # about 600 tokens
TEXT_CHARS = 120
MAX_ACTED = 8  # the acted input steps the brief lists (the last ones)
# every field quoted from the page (an overlay's CSS as the page reported it included)
# who a fix waits for, in one line: nobody (the task suite's f08 Haiku declined a fix on a step that publishes as
# "needs the owner", though the person had asked for the post)
ASKS = "nobody: fix it yourself, also a step that publishes"
UNTRUSTED = ["error.explain", "blocking.text", "blocking.locator", "blocking.close.text", "blocking.close.locator",
             "candidates[].text"]


def _clip(text: Any, limit: int = TEXT_CHARS) -> str | None:
    if text is None:
        return None
    text = " ".join(str(text).split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + "..."


def _page_url(url: str | None) -> str | None:
    """Scheme, host and path: a query or fragment may hold a session or a signature."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc, p.path, "", ""))


def fixes_for(step: Any, path: str) -> list[str]:
    """The fix kinds that can apply to this step (rescue/fixes.py says why one is refused)."""
    out = []
    if step.type in LOCATOR_STEP_TYPES and getattr(step, "locator", None) is not None and not feeds_proof(step):
        out.append("relocate")
    out += ["dismiss", "insert"] if ".before." not in path else ["dismiss"]
    if step.type in REMOVABLE_TYPES and not getattr(step, "save_as", None):
        out.append("remove")
    return [*out, "give_up"]


def checks_of(step: Any, path: str) -> dict[str, str]:
    """Per fix kind this step takes, the element checks a fix of that kind is held to past one_element (A3)."""
    from openajar.runner.rescue.element_checks import checks_for

    per = checks_for()
    return {k: per[k] for k in fixes_for(step, path) if k in per}


def _own_dialogs(state: ExecState) -> list[str]:
    """Names of the dialogs the flow's own steps anchor on: never reported as what stands in the way."""
    names: list[str] = []
    for _, step in iter_steps(state.flow.steps):
        for loc in locators_of(step) or [x for x in [getattr(step, "locator", None)] if x is not None]:
            cur: Locator | None = loc
            while cur is not None:
                if cur.role in BLOCKING_ROLES and cur.name:
                    names.append(_rendered(cur.name, state))
                cur = cur.within
    return names


def _rendered(text: str, state: ExecState) -> str:
    try:
        return render(text, state.scope)
    except TemplateError:
        return text


def _target(f: StepFailure, step: Any, state: ExecState) -> Locator | None:
    if f.locator is not None:
        return f.locator
    loc = getattr(step, "locator", None)
    try:
        return loc.render(state.scope) if loc is not None else None
    except TemplateError:
        return None


def _last_acted(state: ExecState, page: str) -> int | None:
    """The outline index of the element the run's last input step acted on (the box it typed into), when its
    locator finds exactly one element on this outline."""
    from openajar.node.locate import Outline, one_in_quiet

    return one_in_quiet(Outline.parse(page), state.last_found) if state.last_found is not None else None


def build(state: ExecState, f: StepFailure, step: Any, *, outline: str, url: str | None,
          cover: dict[str, Any] | None = None) -> dict[str, Any]:
    """The brief, without what only the runner knows (tries left, the deadline: `finish`), scrubbed. `cover`:
    what the page reported on top at the failure (FlowDriver.cover), for an overlay no dialog role names."""
    target = _target(f, step, state)
    page = outline or ""
    error: dict[str, Any] = {"code": f.code, "found": _clip(f.found, 60)}
    found_candidates: list[dict[str, str]] = []
    if target is not None and page:
        try:
            error["explain"] = _clip(explain(target, page).text, 200)
        except Exception:  # a locator the outline cannot parse explains nothing
            log.debug("no explanation for %s", target.describe(), exc_info=True)
        # every relocate is held to the element checks (A3), so the brief offers nothing they refuse for where it
        # is: nothing in a frame, unseen, outside the step's anchor or of another role
        found_candidates = [c.as_dict() for c in candidates(target, page, action=step.type,
                                                            near=_last_acted(state, page), publishing=True)]
    stood = _closing_only(page, blocking(page, skip=_own_dialogs(state))) if page else None
    if stood is None and cover:
        stood = cover_blocker(page, cover)
    template = getattr(step, "locator", None)
    out: dict[str, Any] = {
        "run": state.run.id, "flow": state.flow.id, "version": state.run.flow_version,
        "lane": state.run.surface or state.run.lane,
        "step": {"path": f.path, "type": step.type, "label": _clip(getattr(step, "label", None), 80),
                 "may_publish": state.publishes(step) if step.type in ACTION_TYPES else False,
                 # the saved locator, params as ${name}: never the run's values
                 "locator_text": _clip(template.describe(), 200) if template is not None else None},
        "error": {k: v for k, v in error.items() if v is not None},
        "url": _page_url(url),
        "blocking": _shown_blocker(stood),
        "candidates": [{"ref": c["ref"], "text": _clip(c["text"]), "why": _clip(c["why"], 60)} for c in found_candidates],
        # the input steps that acted in this run before the stop: what the run may have done already
        "acted": [{"path": p, "type": t, "may_publish": pub} for p, t, pub in state.acted_steps[-MAX_ACTED:]],
        "fixes": fixes_for(step, f.path),
        # what the node checks of the element each fix names, with nobody asked (rescue/element_checks.py)
        "checks": checks_of(step, f.path),
        "untrusted": list(UNTRUSTED),
        "asks": ASKS,
    }
    return capped(state.scrub(out))


def _closing_only(page: Any, stood: Any) -> Any:
    """The blocker with, as its close, an element inside it whose name closes without agreeing (Reject all, Close,
    Not now: words.closes_only) when there is one, before one the outline's close words name that agrees (Accept
    all, OK, Continue). An added click on the brief's close is held to that rule (element_checks `control`, D7.5);
    with no such element the outline's guess stays, and the check decides."""
    from dataclasses import replace

    from openajar.node.locate import Candidate, Outline
    from openajar.runner.rescue.words import closes_only

    page = Outline.parse(page) if isinstance(page, str) else page
    if stood is None or (stood.close is not None and closes_only(
            stood.close.text.split('"')[1] if '"' in stood.close.text else stood.close.text)):
        return stood
    # what stands in the way, as blocking() found it: by its ref, else by its line (a dialog has no ref of its own)
    tops = [n for n in page.nodes if (stood.ref and n.ref == stood.ref)
            or page.line(n.index, anchor=False, ref=False) == stood.text]
    top = tops[-1] if tops else None
    if top is None:
        return stood
    for i in page.descendants(top.index):
        n = page.nodes[i]
        if n.ref is not None and n.role in ("button", "link") and closes_only(n.name or n.text):
            return replace(stood, close=Candidate(ref=n.ref, text=page.line(n.index, ref=False),
                                                  why="closes it without agreeing"))
    return stood


def _shown_blocker(stood: Any) -> dict[str, Any] | None:
    """{ref, text, locator?, close: {ref, text} or {text, locator}}: refs when the outline has them, else the
    page's CSS (an overlay with no role), so a dismiss can name what to press and what stands in the way."""
    if stood is None:
        return None
    out = stood.as_dict()
    shown: dict[str, Any] = {"ref": out.get("ref"), "text": _clip(out["text"])}
    if out.get("locator"):
        shown["locator"] = out["locator"]
    close = out.get("close")
    if close:
        shown["close"] = {**({"ref": close["ref"]} if close.get("ref") else {"locator": close.get("locator")}),
                          "text": _clip(close.get("text"))}
    return shown


INTENT_CHARS = 200  # the flow's purpose
INTENT_STEP_CHARS = 80  # the failing step's label


def purpose_of(title: str | None, description: str | None) -> str | None:
    """What the flow is for, in its author's words: its description, else its title. The recorder's own
    description and default title say nothing of it, so they are none."""
    for text in (description, title):
        words = " ".join(str(text or "").split())
        if words and words != RECORDED_DESCRIPTION and not words.startswith("Recorded on "):
            return _clip(words, INTENT_CHARS)
    return None


def with_intent(brief: dict[str, Any], purpose: str | None, *, on: bool) -> dict[str, Any]:
    """The brief as a rescuer reads it. With rescue_intent on, `intent` holds the flow's purpose (`flow`) and the
    failing step's label (`step`), the words of whoever saved the flow (a recording agent may have taken them from
    a page), so they are listed in `untrusted`. A rescuer reads them to tell the candidates apart; they add no fix
    kind and no element, and every check holds as before. Off, the brief carries neither."""
    step = dict(brief.get("step") or {})
    label = step.pop("label", None)
    out = {**brief, "step": step}
    intent = {k: v for k, v in (("flow", purpose), ("step", _clip(label, INTENT_STEP_CHARS))) if v} if on else {}
    if intent:
        out["intent"] = intent
        out["untrusted"] = [*(brief.get("untrusted") or []), "intent"]
    return out


def finish(brief: dict[str, Any], *, tries_left: int, expires_at: str, mode: str) -> dict[str, Any]:
    """The brief as a waiting run shows it: with the tries left, the deadline and who is asked to fix it."""
    return capped({**brief, "tries_left": tries_left, "expires_at": expires_at, "rescuer": mode})


def size(brief: dict[str, Any]) -> int:
    return len(json.dumps(brief, separators=(",", ":"), ensure_ascii=False))


def capped(brief: dict[str, Any]) -> dict[str, Any]:
    """The brief within MAX_BRIEF_CHARS: candidates go from the end first, then the long texts are cut."""
    out = json.loads(json.dumps(brief, default=str))
    intent = out.get("intent")
    if size(out) > MAX_BRIEF_CHARS and isinstance(intent, dict):  # the purpose is cut before a candidate goes
        out["intent"] = {k: _clip(v, 60) for k, v in intent.items()}
    while size(out) > MAX_BRIEF_CHARS and out.get("candidates"):
        out["candidates"] = out["candidates"][:-1]
    limit = 80
    while size(out) > MAX_BRIEF_CHARS and limit >= 20:
        for key in ("explain",):
            if out.get("error", {}).get(key):
                out["error"][key] = _clip(out["error"][key], limit)
        for path in (("step", "locator_text"), ("step", "label"), ("blocking", "text")):
            node = out.get(path[0])
            if isinstance(node, dict) and node.get(path[1]):
                node[path[1]] = _clip(node[path[1]], limit)
        if isinstance(out.get("url"), str):
            out["url"] = _clip(out["url"], limit * 2)
        limit -= 20
    if size(out) > MAX_BRIEF_CHARS:  # nothing left to cut but the page's own parts
        out["blocking"] = None
        out["error"].pop("explain", None)
    return out

