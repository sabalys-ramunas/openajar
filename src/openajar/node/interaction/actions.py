"""act: one human action on a ref (human.py does the input), then the read-back of that element and
what else it opened (a tab, a file chooser, a dialog).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from openajar.core.errors import EngineError, InvalidRequest, OpenajarError, RefNotFound
from openajar.core.models import ActionKind, ActionResult, Signal
from openajar.core.text import first_line
from openajar.node import human, human_fields
from openajar.node.human import quietly
from openajar.node.interaction.autocheck import past_automatic_check
from openajar.node.interaction.checks import click_check
from openajar.node.interaction.dialogs import (
    _DIALOG_OPEN,
    DialogGuard,
    PageDialog,
    _a,
    _DialogOpened,
    _pending_error,
    dialog_guard,
)
from openajar.node.interaction.pages import _consume, _open_pages, _url_of
from openajar.node.interaction.readback import _state, diff_state
from openajar.node.interaction.urls import _strip_fragment, fast_hands_for, normalize_ref
from openajar.node.snapshot import is_check_ref

Page = Any           # playwright.async_api.Page
ElementHandle = Any  # playwright.async_api.ElementHandle


RESOLVE_TIMEOUT_MS = 2_000
READBACK_POLL_MS = 200
READBACK_SETTLE_MS = 300
READBACK_QUIET_MS = 300  # a page this long without a request or a DOM change: an unchanged target stays so
NEW_TAB_SETTLE_MS = 3_000


def _download_mark(page: Page, kind: ActionKind, text: str | None) -> tuple[Any, Any] | None:
    """(the page's tracker, where its downloads stand) before an action, for the notes after it; a
    click in a PDF viewer or Ctrl+S may make the browser save a file by itself, so those look on its
    machine too."""
    from openajar.node.camoufox.pages import tracker_for

    tracker = tracker_for(page)
    if tracker is None:
        return None
    saves = (kind is ActionKind.CLICK and tracker.may_save(page, None)) or \
        (kind is ActionKind.PRESS and tracker.may_save(page, text or ""))
    return tracker, tracker.mark(saves=saves)


class ActMixin:
    """act: one human action on a ref, and the read-back of what it changed."""

    async def act(self, page: Page, ref: str, action: ActionKind | str, text: str | None = None) -> ActionResult:
        try:
            kind = ActionKind(action)
        except ValueError:
            raise InvalidRequest(f"unknown action {action!r}; use one of: "
                                 + ", ".join(a.value for a in ActionKind)) from None
        ref = normalize_ref(ref)
        if is_check_ref(ref):  # a site's "are you human" checkbox (checks.py)
            return await click_check(self, page, ref, kind)
        await human.still(page)
        if kind in (ActionKind.TYPE, ActionKind.FILL, ActionKind.SELECT, ActionKind.PRESS) and not text:
            what = {"select": "the option label", "press": "the key, for example Enter"}.get(kind.value, "the text")
            raise InvalidRequest(f"{kind.value} needs text: {what}")
        self._track(page)
        guard = dialog_guard(page)
        if guard is not None and (open_dialog := guard.pending_on(page)) is not None:
            raise _pending_error(open_dialog, f"{kind.value} on {ref}")
        pages_before = set(_open_pages(page))
        choosers_before = guard.chooser_count(page) if guard is not None else 0
        marks = _download_mark(page, kind, text)
        target = await self._resolve(page, ref)
        # fast hands on the environment's own app (human.fast_hands), the human plan everywhere else
        with human.fast_hands(await fast_hands_for(page, target)):
            return await self._act_on(page, ref, kind, text, target, guard, pages_before, choosers_before, marks)

    async def _act_on(self, page: Page, ref: str, kind: ActionKind, text: str | None, target: ElementHandle,
                      guard: DialogGuard | None, pages_before: set[Any], choosers_before: int,
                      marks: tuple[Any, Any] | None = None) -> ActionResult:
        url_before = page.url
        before = await _state(target)
        if before is None:
            raise RefNotFound(f"ref {ref} is no longer on the page. Take a new snapshot.")

        in_view = None
        try:
            in_view = await self._race(page, self._perform(page, target, kind, text), guard)
        except _DialogOpened as opened:
            return await self._after(page, kind, ref, pages_before, choosers_before, guard, opened=opened.dialog,
                                     marks=marks)
        except human.TargetCovered as e:  # say what covers it, with its ref (interaction.covered)
            from openajar.node.interaction.covered import explain

            raise await explain(page, e) from None
        except OpenajarError:
            raise
        except Exception as e:
            if page.is_closed():
                return await self._after(page, kind, ref, pages_before, choosers_before, guard, marks=marks)
            if await _state(target) is None:
                raise RefNotFound(f"ref {ref} left the page during {kind.value}. Take a new snapshot.") from e
            raise EngineError(f"{kind.value} on {ref} failed: {first_line(e, 300)}") from e
        if page.is_closed():
            return await self._after(page, kind, ref, pages_before, choosers_before, guard, marks=marks)

        ok = True
        try:
            if kind is ActionKind.SCROLL:
                changed = None
                ok = bool(in_view)
                detail = "in view" if in_view else "could not bring it fully into view"
            else:
                changed, detail, after = await self._race(
                    page, self._read_back(page, target, before, kind, url_before), guard)
                if kind is ActionKind.SELECT and after is not None:
                    ok = human_fields.match_option([{"label": after.get("selected", "")}], text or "") == 0
                    if not ok:
                        detail += f"; the selected option is {after.get('selected')!r}, not {text!r}"
            if _strip_fragment(page.url) != _strip_fragment(url_before):
                await self._race(page, quietly(page.wait_for_load_state("domcontentloaded", timeout=10_000)), guard)
        except _DialogOpened as opened:
            return await self._after(page, kind, ref, pages_before, choosers_before, guard, opened=opened.dialog,
                                     marks=marks)
        if page.is_closed():
            return await self._after(page, kind, ref, pages_before, choosers_before, guard, marks=marks)
        notes = await self._side_effects(page, pages_before, choosers_before, guard, ref, marks)
        report = await self.report(page)
        if _strip_fragment(page.url) != _strip_fragment(url_before):  # it led to Cloudflare's check: as navigate
            report = await past_automatic_check(page, report, self.report)
        human.begin_idle(page)
        return ActionResult(ok=ok, action=kind, ref=ref, url=page.url, changed=changed,
                            detail="; ".join([detail, *notes]), **report.public())

    async def _after(self, page: Page, kind: ActionKind, ref: str, pages_before: set[Any], choosers_before: int,
                     guard: DialogGuard | None, *, opened: PageDialog | None = None,
                     marks: Any = None) -> ActionResult:
        """The result of an action that opened a dialog or closed its own tab (a popup finishing)."""
        if opened is not None:
            detail = (f"the {kind.value} opened {_a(opened.type)} {opened.type} dialog: "
                      f"{json.dumps(opened.message[:300], ensure_ascii=False)}. The page is frozen until it is "
                      f"answered: call browser_dialog(accept=...). Unanswered, it is {opened.automatic} automatically "
                      f"in {opened.seconds_left()} s")
        else:
            if not _open_pages(page):
                # No tab is left: the browser itself went away (it crashed or was stopped), not a
                # popup finishing. What was typed or clicked may have only partly happened.
                raise EngineError(f"the browser closed during the {kind.value} on {ref}, so it may be half "
                                  "done. Take a snapshot to see what reached the page before you go on")
            detail = f"the tab closed during the {kind.value} (a popup or sign-in window finishing)"
        notes = await self._side_effects(page, pages_before, choosers_before, guard, ref, marks)
        why = _DIALOG_OPEN if opened is not None else "the tab closed; take a snapshot of the tab the browser acts in now"
        return ActionResult(ok=True, action=kind, ref=ref, url=_url_of(page), signal=Signal.UNKNOWN, changed=None,
                            detail="; ".join([detail, *notes]), signal_detail=why)

    async def _side_effects(self, page: Page, pages_before: set[Any], choosers_before: int,
                            guard: DialogGuard | None, ref: str, marks: Any = None) -> list[str]:
        notes: list[str] = []
        new = [p for p in _open_pages(page) if p not in pages_before]
        if new:
            await quietly(asyncio.wait_for(new[-1].wait_for_load_state("domcontentloaded"),
                                           NEW_TAB_SETTLE_MS / 1000))
            notes.append(f"a new tab opened ({_url_of(new[-1]) or 'loading'}) and the browser now acts in it; "
                         "browser_tabs lists the tabs")
        elif page.is_closed():
            rest = _open_pages(page)
            if rest:
                notes.append("the browser now acts in the tab that opened it (or the last one used); "
                             "take a snapshot to see it")
        if guard is not None and guard.chooser_count(page) > choosers_before:
            notes.append(f"it opened a file chooser (not shown on screen): attach files with "
                         f"browser_upload on ref {ref} and file ids from browser_files")
        if marks is not None:  # a download it started, or a file the browser saved on its machine
            tracker, mark = marks
            notes.extend(await tracker.notes_since(mark))
        return notes

    # ---- act internals -----------------------------------------------------------------

    async def _resolve(self, page: Page, ref: str) -> ElementHandle:
        stale = RefNotFound(f"ref {ref} is not on the page (stale after a navigation or a newer snapshot). "
                            "Take a new snapshot.")
        locator = page.locator(f"aria-ref={ref}")
        try:
            if await locator.count() == 0:
                raise stale
            handle = await locator.element_handle(timeout=RESOLVE_TIMEOUT_MS)
        except RefNotFound:
            raise
        except Exception as e:
            raise stale from e
        if handle is None:
            raise stale
        return handle

    async def _perform(self, page: Page, target: ElementHandle, kind: ActionKind, text: str | None) -> bool | None:
        if kind is ActionKind.CLICK:
            await human.click(page, target)
        elif kind is ActionKind.HOVER:
            await human.hover(page, target)
        elif kind is ActionKind.SCROLL:
            return await human.scroll_into_view(page, target)
        elif kind is ActionKind.SELECT:
            await human_fields.select_option(page, target, text or "")
        elif kind in (ActionKind.TYPE, ActionKind.FILL):
            if await human_fields.editable_kind(target) is None:
                raise InvalidRequest(f"{kind.value} needs a text field; this ref is not one")
            await human_fields.focus_field(page, target, caret_to_end=kind is ActionKind.TYPE)
            if kind is ActionKind.FILL:
                await human_fields.clear_field(page, target)
            await human.type_text(page, text or "", typos=await human_fields.typos_fit(target))
        elif kind is ActionKind.PRESS:
            if not await human_fields.is_focused(target):
                if await human_fields.editable_kind(target) is not None:
                    await human_fields.focus_field(page, target)
                else:
                    await target.focus()  # like arriving with Tab: focus without a click
            await human.press(page, text or "")
        return None

    async def _read_back(self, page: Page, target: ElementHandle, before: dict[str, str], kind: ActionKind,
                         url_before: str) -> tuple[bool | None, str, dict[str, str] | None]:
        """Poll the target's own state until it changes (then let it settle) or time runs out. A target
        that has not changed once the page is quiet (no request in flight and no DOM change for
        READBACK_QUIET_MS) ends it early: a click whose button stays as it was no longer waits out the
        whole budget. A page that keeps changing or loading waits the budget, as before."""
        loop = asyncio.get_running_loop()
        budget = self.readback_timeout_ms if kind is not ActionKind.HOVER else min(self.readback_timeout_ms, 1_000)
        deadline = loop.time() + budget / 1000
        quiet = _Quiet(page, target, self._track(page), budget)
        after: dict[str, str] | None = before
        try:
            while True:
                after = await _state(target)
                if after is None or diff_state(before, after):
                    break
                if loop.time() >= deadline or quiet.reached():
                    break
                await quiet.wait(min(READBACK_POLL_MS / 1000, max(deadline - loop.time(), 0.0)))
        finally:
            quiet.stop()
        if after is not None and diff_state(before, after):
            await asyncio.sleep(READBACK_SETTLE_MS / 1000)
            after = await _state(target) or after
        if after is None:
            if _strip_fragment(page.url) != _strip_fragment(url_before):
                return None, f"the page navigated to {page.url}", None
            return None, "the target left the page, so its state cannot be read back", None
        changes = diff_state(before, after)
        if changes:
            return True, "; ".join(changes), after
        return False, "no change in the target's own state", after


# Resolves true once the target's document has had no DOM change for `quietMs`, false when `maxMs` runs out
# first. Only reads: the observer runs in the isolated world and is disconnected when it resolves.
_DOM_QUIET_JS = """
(el, [quietMs, maxMs]) => new Promise((resolve) => {
  const doc = el.ownerDocument || document;
  const start = performance.now();
  let last = start;
  const observer = new MutationObserver(() => { last = performance.now(); });
  observer.observe(doc, {subtree: true, childList: true, attributes: true, characterData: true});
  const tick = () => {
    const now = performance.now();
    if (now - last >= quietMs || now - start >= maxMs) {
      observer.disconnect();
      resolve(now - last >= quietMs);
    } else {
      setTimeout(tick, Math.max(10, Math.min(quietMs - (now - last), maxMs - (now - start))));
    }
  };
  setTimeout(tick, quietMs);
})
"""


class _Quiet:
    """Whether the page has gone quiet since the action: its DOM (a watch in the page, renewed while the
    network is still busy) and its network (requests in flight, _PageState.network)."""

    def __init__(self, page: Page, target: ElementHandle, state: Any, budget_ms: int):
        self.page, self.target, self.state, self.budget_ms = page, target, state, budget_ms
        self.started = asyncio.get_running_loop().time()
        self.watch = self._watch()

    def _watch(self) -> asyncio.Future[Any]:
        left = self.budget_ms - (asyncio.get_running_loop().time() - self.started) * 1000
        return asyncio.ensure_future(quietly(self.target.evaluate(_DOM_QUIET_JS, [READBACK_QUIET_MS, max(left, 0)])))

    def reached(self) -> bool:
        if not self.watch.done() or self.watch.result() is not True:
            return False
        busy, idle = self.state.network()
        if busy == 0 and idle * 1000 >= READBACK_QUIET_MS:
            return True
        self.watch = self._watch()  # the DOM was still but a request is out: watch the DOM again
        return False

    async def wait(self, seconds: float) -> None:
        if self.watch.done():
            await asyncio.sleep(seconds)
        else:
            await asyncio.wait({self.watch}, timeout=seconds)

    def stop(self) -> None:
        if not self.watch.done():
            self.watch.cancel()
            self.watch.add_done_callback(_consume)
