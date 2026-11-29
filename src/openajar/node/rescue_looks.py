"""The pilot's looks at a waiting run's page (docs/design/rescue.md 6 and 13, D7.1): no click at all, and nothing
they do sends a write to the site.

The pilot rescues under two child grants (openajar.pilot.rescuer): it looks under one and sends its fix, run_rescue,
under the other. The look grant is held here while the rescue lasts, and the node's browser_act reads it: an act of
that grant is a hover, a scroll or a key that submits nothing (LOOK_KEYS), never a click, typing, a choice or an
Enter, and it acts inside the lane's write-proof window, so a hover that sets off a request to the site (a page that
saves on hover, a timer a look armed) has it aborted before it leaves. That holds on a site the node has no publish
rules for too, where the commit gate never routes a request (review 3, item 9).
"""

from __future__ import annotations

from typing import Any

SERVICE = "rescue_looks"
LOOK_ACTIONS = frozenset({"hover", "scroll", "press"})
LOOK_KEYS = frozenset({"Escape", "Tab", "Shift+Tab", "PageUp", "PageDown", "Home", "End"})


class RescueLooks:
    """The look grants of the rescues running now."""

    def __init__(self) -> None:
        self._grants: set[str] = set()

    def add(self, grant_id: str) -> None:
        self._grants.add(grant_id)

    def discard(self, grant_id: str | None) -> None:
        self._grants.discard(str(grant_id))

    def __contains__(self, grant_id: object) -> bool:
        return grant_id in self._grants


def looks_of(runtime: Any) -> RescueLooks:
    """The node's registry, made on first use (a runtime with no services gets one of its own, held nowhere)."""
    get, register = getattr(runtime, "get", None), getattr(runtime, "register", None)
    got = get(SERVICE) if callable(get) else None
    if got is None:
        got = RescueLooks()
        if callable(register):
            register(SERVICE, got)
    return got


def is_look(ctx: Any) -> bool:
    """Is this tool call one of a rescue's looks (its grant is a look grant held here)?"""
    get = getattr(getattr(ctx, "runtime", None), "get", None)
    looks = get(SERVICE) if callable(get) else None
    grant = getattr(getattr(ctx, "principal", None), "grant_id", None)
    return looks is not None and grant is not None and grant in looks


def look_problem(action: str, text: str | None) -> str | None:
    """Why a look may not do this act, or None: only a hover, a scroll or a key of LOOK_KEYS."""
    if action not in LOOK_ACTIONS:
        return (f"a rescue's look never does {action}: it hovers, scrolls or presses a key that submits nothing "
                f"({', '.join(sorted(LOOK_KEYS))}); answer with a fix instead")
    if action == "press" and text not in LOOK_KEYS:
        return f"a rescue's look presses only {', '.join(sorted(LOOK_KEYS))}, never {text!r}"
    return None
