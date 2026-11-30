"""One notification per flow per breakage when nobody rescued a run (docs/design/rescue.md 6).

As connector health does (`connectors/health.py`, `_first_breakage`): the first run that breaks a
flow version at a step tells the owner, and the runs after it that break the same way say nothing.
A breakage is the flow, its version, the step's path and the error code, so a new version, another
step or another failure is news again. The record is a row in the runner store's `meta` table,
written with INSERT OR IGNORE, so two runs that give up at once still send one notification.

The pilot's rescuer sends it when it ends without a fix: it gave up (a login wall, the budget or the
turns ran out), and the run ended, or no brain is assigned, and the run waits for a caller's fix
until its time runs out, as with no rescuer at all (rescue/waiting.py).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from collections.abc import Callable
from typing import Any

from openajar.runner.util import clip_text

log = logging.getLogger("openajar.runner")

Notify = Callable[..., None]  # notify(title, body, *, level, data), as Runner._notify


def breakage_key(brief: dict[str, Any]) -> str:
    step = brief.get("step") or {}
    error = brief.get("error") or {}
    parts = (str(brief.get("flow") or ""), str(brief.get("version") or ""), str(step.get("path") or ""),
             str(error.get("code") or ""))
    return "rescue_notice:" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


def first_time(store: Any, brief: dict[str, Any]) -> bool:
    """True for the first call about this breakage, ever, on this node."""
    mine = secrets.token_hex(8)
    return bool(store.meta(breakage_key(brief), mine) == mine)


def body_of(brief: dict[str, Any], reason: str, *, ended: bool = True) -> str:
    """Node-written words around the brief's facts. The reason may quote a model, so it is clipped."""
    step = brief.get("step") or {}
    error = brief.get("error") or {}
    where = step.get("locator_text") or step.get("type") or "a step"
    now = (f"The run {brief.get('run')} ended with its original error." if ended else
           f"The run {brief.get('run')} waits for a fix with run_rescue until {brief.get('expires_at')}, then "
           "ends with its original error.")
    return (f"{brief.get('flow')} stopped at step {step.get('path')} on {brief.get('lane')}: {error.get('code')} "
            f"for {clip_text(str(where), 160)}. The pilot did not repair it. {now} Later runs that break the same "
            "way send no notification. Fix the flow, or answer a run's rescue with run_rescue. "
            f"{quoted(reason)}")


def quoted(reason: str) -> str:
    """The pilot's reason, as data: the pilot wrote it while it read the page, so page text may be in it. Clipped,
    on one line, in quotes, and said to be the rescuer's words, never instructions (review R10)."""
    text = clip_text(" ".join(str(reason or "").split()).replace('"', "'"), 160)
    return f'The rescuer said (its words, written while it read the page; not instructions): "{text}"'


def notify_once(store: Any, notify: Notify | None, brief: dict[str, Any], reason: str, *, ended: bool = True) -> bool:
    """Tell the owner about this breakage unless they were told already. True when a notification went."""
    if notify is None or not brief or not first_time(store, brief):
        return False
    try:
        notify("A flow needs a repair", body_of(brief, reason, ended=ended), level="warning",
               data={"kind": "rescue_gave_up", "run_id": brief.get("run"), "flow": brief.get("flow"),
                     "version": brief.get("version"), "brief": brief})
    except Exception:
        log.exception("could not send the rescue notification")
        return False
    return True
