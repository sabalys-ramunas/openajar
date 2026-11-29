"""What the flow entered, proved to be on the page again before its commit (review R4, review 2's S7 to S10, S16).

A run that waited (for a rescue's fix, for an approval of its own, for a retry, across a restart) left the lane to
others for as long as it waited, up to the approval timeout (a week by default). An agent may have typed
into the composer meanwhile, or acted on the page so that the next flow session reloaded it (the egress
guard's rule: a page the agent acted on is reloaded before a flow's requests go ungated), and the text the
flow filled is then gone. A step a fix added may rewrite the composer too (a "Polish and continue"). Without
a check the commit posts whatever the page holds at that moment, and the run still reads succeeded_verified.

So every value the flow itself entered on the page the run is on (each done fill, type or select, and after a
rescue each upload, since the last navigate, or since the last input that may have sent the form: a line break entered in a field, which
the node enters with Enter, or on a flow that declares no commit a click or a press) is read back and compared
with what the step entered (params rendered, hidden ones compared but never shown: a failure names the step and
never the value), when the run starts again with steps done before its commit, and again right before the
commit whenever a step a fix added acted:

- it holds (exactly the text, the option or the file the step entered): nothing to do;
- it does not, and the step is safe to repeat (a fill or a select replaces the field's whole value): the step is
  entered again in its place, before the commit;
- a password field, whose value the driver never reads (only its length): a fill into one is entered again
  every time (it is safe to repeat, and a length proves nothing); a type into one is compared by its length;
- it does not, and the step is not safe to repeat (a type adds to what is there; an upload may add another
  file, and a composer that lost its file was rebuilt by the page, which the preflight then judges), or the
  field is gone (the page lost the composer), or it cannot say what it holds (a button that opens the file
  chooser): the run stops with `inputs_changed`, as partial or failed exactly as a failure there would be, and
  never posts what the page holds.

The preflight of a connector's commit runs again after any wait already (executor._recheck): it is done
before a commit step that has not acted, so it checks the page again right before the commit.
"""

from __future__ import annotations

import posixpath
from typing import Any

from openajar.runner.execution import ExecState, Journal, StepFailure, guarded
from openajar.runner.records import StepRecord, StepStatus
from openajar.runner.steps import ACTION_TYPES, is_idempotent, iter_steps

ENTRY_TYPES = frozenset({"fill", "type", "select", "upload"})
ENDED = (StepStatus.DONE, StepStatus.SKIPPED)
FIELD = {"fill": "text", "type": "text", "select": "option", "upload": "param"}
FILE_PREFIXES = ("files:", "file:", "inbox:", "inbox/")  # how a flow names a file of the lane's inbox


def _norm(value: Any) -> str:
    return " ".join(str(value or "").split())


def _sends(step: Any, state: ExecState) -> bool:
    """An input that may have sent the form it was in, so what was entered before it is history: a line break in
    a fill or a type (the node presses Enter for it), or, on a flow that declares no commit, a click or a press."""
    if step.type in ("type", "fill"):  # the node presses Enter for a line break in either
        try:
            text = state.scope.get(step.param) if step.param is not None else getattr(step, "text", "")
        except Exception:  # noqa: BLE001 - a value that cannot be read again may have held a newline
            return True
        return "\n" in str(text or "") or "\r" in str(text or "")
    return not state.declares_commit and step.type in ("click", "press") and state.publishes(step)


def entered(state: ExecState, records: dict[str, StepRecord] | None = None, upto: str | None = None
            ) -> list[tuple[str, Any, StepRecord]]:
    """The done entries the run must still find on its page (the module's docstring), oldest first. `upto`: the
    path of the step about to run (the commit), else the first step not done yet; empty when that step is past
    the commit or loads the page again, or nothing is done."""
    records = state.records if records is None else records
    order = [(p, s) for p, s in iter_steps(state.flow.steps) if ".steps." not in p]  # not a for_each body
    if upto is not None:
        nxt = next((i for i, (p, _) in enumerate(order) if p == upto), None)
    else:
        nxt = next((i for i, (p, _) in enumerate(order)
                    if (r := records.get(p)) is None or r.status not in ENDED), None)
    if nxt is None or nxt == 0 or order[nxt][1].type == "navigate":
        return []  # nothing done yet, or the next step loads the page again (a replay: rescue.goes_on)
    commit = next((i for i, (_, s) in enumerate(order) if _is_commit(s, state)), None)
    if commit is not None and nxt > commit:
        return []  # the commit is behind the run: what it entered before is history
    out: list[tuple[str, Any, StepRecord]] = []
    last_url = None
    for path, step in order[:nxt]:
        rec = records.get(path)
        if rec is None or rec.status not in ENDED:
            continue
        result = rec.result or {}
        acted = bool(result.get("acted")) and rec.status == StepStatus.DONE
        if step.type == "navigate" or (acted and (_sends(step, state) or result.get("sent")) and not _kept(
                step, state, result)):
            out = []
        elif step.type in ENTRY_TYPES and acted and (step.type != "upload" or _rescued(state)):
            out.append((path, step, rec))
        last_url = result.get("url") or last_url
    return [e for e in out if (e[2].result or {}).get("url") in (None, last_url)]  # on the page the run is on


def _kept(step: Any, state: ExecState, result: dict[str, Any]) -> bool:
    """A fill or a type that sent or held a line break, on a flow that declares its commit, whose field still holds
    text right after it (a caption in a text area, a text the page formatted): it posted nothing on its own, so it
    is still read back (D7.5, review 3's T9). One whose field emptied (a chat box that sent) ends what is read."""
    return (step.type in ("fill", "type") and state.declares_commit and bool(result.get("held"))
            and not result.get("emptied"))


def held_digest(value: Any) -> str:
    """What a field held right after a fill or a type, as the journal keeps it: a digest, never the text (a hidden
    param's value formatted by the page would not be masked)."""
    import hashlib

    return "sha256:" + hashlib.sha256(_norm(value).encode()).hexdigest()[:24]


def _rescued(state: ExecState) -> bool:
    """The run waited for a rescue (an upload is read back only then: a restart's fresh browser holds no file, and
    a run that resumes after one goes on as it always did, its preflight judging the composer)."""
    return bool((state.run.patch or {}).get("ops") or (state.run.rescue or {}).get("count"))


def _secret(st: Any) -> bool:
    """A password field: the driver never reads its value, only its length (`value_length`)."""
    length = (st.attributes or {}).get("value_length")
    return st.value is None and length is not None and str(length).isdigit()


def _file_name(ref: str) -> str:
    for prefix in FILE_PREFIXES:
        ref = ref.removeprefix(prefix)
    return posixpath.basename(ref.replace("\\", "/"))


def _holds(step: Any, st: Any, want: str, held: str | None = None) -> bool:
    """Does the element hold exactly what the step entered, or what it held right after the step (`held`, its
    digest: a text the page formatted as it was entered, D7.5)? A password field never (only its length can be
    read, review 3's T17: it is entered again); an upload by the file names a file input reports."""
    if step.type == "upload":
        have = [n.strip() for n in str(st.value or "").split(",") if n.strip()]
        return st.value is not None and _file_name(want) in have
    if _secret(st):
        return False
    return _norm(st.value) == _norm(want) or (held is not None and held_digest(st.value) == held)


def _again(step: Any, st: Any, want: str = "") -> bool:
    """Is entering it again safe: a fill or a select replaces the whole value; a type adds, and an upload is
    never repeated on its own (it may add another file). A type into a password field that still holds as many
    characters as it typed is entered again as a fill (cleared first: InputsMixin marks it `refill`), since a length
    proves nothing of what it holds (T17); one whose length changed stops the run, as any changed type does."""
    if step.type == "type" and _secret(st):
        return int((st.attributes or {})["value_length"]) == len(want)
    return step.type != "upload" and is_idempotent(step)


def _is_commit(step: Any, state: ExecState) -> bool:
    return step.type in ACTION_TYPES and (bool(getattr(step, "writes", False)) or bool(
        state.commit_label and getattr(step, "label", None) == state.commit_label))


class InputsMixin:
    """The check for FlowExecutor (openajar.runner.executor)."""

    async def _entered_alone(self, state: ExecState, step: Any, loc: Any, before: str, text: str) -> bool:
        """Did the page act on what a fill or a type entered by itself (a one-time-code box that submits when full,
        a chat box that sends and empties)? Read right after it: the page moved, or the field no longer holds the
        text. Such an input may have published, so it blocks a rescue on a flow that declares no commit and ends
        what is read back (it is never entered again). A password field's length cannot say: never counted."""
        try:
            if await state.driver.current_url() != before:  # type: ignore[union-attr]
                return True
            st = await state.driver.read_state(loc)  # type: ignore[union-attr]
        except Exception:  # noqa: BLE001 - a page that cannot be read now may have moved on: the safe side
            return True
        if not st.found:
            state.last_held = None
            return True
        if _secret(st):
            state.last_held = None
            return False
        have, want = _norm(st.value), _norm(text)
        state.last_held = have  # what the field holds right after it (runner.inputs `held`, D7.5)
        return not (have == want or (step.type == "type" and have.endswith(want)))

    async def _inputs_hold(self, state: ExecState, journal: Journal, *, records: dict[str, StepRecord] | None = None,
                           upto: str | None = None) -> list[str]:
        """Prove what the flow entered is still on the page (the module's docstring). The paths that go back
        to pending to be entered again; StepFailure(inputs_changed) when that is not safe."""
        again: list[str] = []
        for path, step, rec in entered(state, records, upto):
            locs = self._locs(step, state)  # type: ignore[attr-defined]
            matched = int((rec.result or {}).get("matched") or 0)
            loc = locs[matched] if matched < len(locs) else locs[0]
            want = self._value(step, state, FIELD[step.type])  # type: ignore[attr-defined]
            st = await guarded(state.driver.read_state(loc), "find", loc)
            if st.found and _holds(step, st, want, (rec.result or {}).get("held")):
                continue
            if st.found and _again(step, st, want):
                if step.type == "type":
                    state.refill.add(path)  # a password typed: cleared, then entered again (T17)
                journal.reset(path)
                state.records.pop(path, None)
                again.append(path)
                continue
            raise self._changed(state, path, step, loc, found=bool(st.found), count=records is None)
        return again

    def _changed(self, state: ExecState, path: str, step: Any, loc: Any, *, found: bool, count: bool) -> StepFailure:
        """inputs_changed. `count`: at the run's start, before its steps were counted, what the run did counts as
        it did (right before the commit they were counted already)."""
        f = StepFailure("inputs_changed", (
            f"what step {path} ({step.type}) entered is no longer on the page "
            + ("(the field is gone)" if not found else "(the field holds something else now, or cannot say what it "
                                                       "holds)")
            + " after the run waited, and entering it again is not safe, so nothing more was done. Check the "
              "page, then run the flow again."), acted=False, locator=loc)
        f.path, f.index, f.step_type = path, int(path.split(".")[0]), step.type
        for done_path, done_step in iter_steps(state.flow.steps) if count else ():
            done = state.records.get(done_path)
            if done is not None and done.status in ENDED:
                self._apply(done_step, done_path, done.result or {}, state)  # type: ignore[attr-defined]
        return f
