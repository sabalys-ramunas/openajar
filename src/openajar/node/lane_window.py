"""Filling the screen with an older lane's browser window (`openajar lane fill-window`).

A lane pinned before openajar 0.10.0 keeps the window Camoufox drew for it, which can be a third of its
screen: the live view then shows the browser in a corner and black beside it, and nothing in the browser
can change that (no window manager runs on a lane's display, and the pin sets the size at every launch).

The pin is changed only here, only when the owner asks. The screen, GPU, fonts and everything else stay;
the window alone changes, as when a person maximizes theirs. A site can still read it, so a lane that has
a pin needs confirm=True. The pin belongs to the lane's device when it is on one, so every lane of that
device gets the new window.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import Any

from openajar.core.errors import ConfirmRequired, InvalidRequest
from openajar.core.models import LaneKind, LaneState
from openajar.node.devices import PIN_META, PinState, pin_state

log = logging.getLogger("openajar.lanes")

BEFORE_WINDOW = "before-window"  # fingerprint.json.before-window.bak: the pin with the window it was drawn with


def _size(config: dict[str, Any]) -> str:
    return f"{config.get('window.outerWidth')}x{config.get('window.outerHeight')}"


def filled_pin(pin: dict[str, Any]) -> dict[str, Any] | None:
    """The pin with its window filling the screen's work area and every other value as it was. None when
    the pin lacks the values that size it (window.maximized)."""
    from openajar.node.camoufox.window import maximized

    meta = pin.get(PIN_META)
    config = maximized({k: v for k, v in pin.items() if k != PIN_META})
    if config is None:
        return None
    return {**config, PIN_META: {**meta, "maximized": True}} if isinstance(meta, dict) else config


def window_gap(pin: dict[str, Any] | None) -> tuple[str, str] | None:
    """(its window, the window that fills its screen) when the pin's window is narrower or lower than the
    work area; None when it fills it, or the pin does not say."""
    filled = filled_pin(pin) if pin else None
    if pin is None or filled is None or _size(filled) == _size(pin):
        return None
    return _size(pin), _size(filled)


class WindowMixin:
    """The lane manager's part: what filling the window changes, and doing it."""

    def _window_pin(self, lane_id: str) -> tuple[Path, PinState, str | None]:
        """The pin that sizes the lane's window: its device's, or its own."""
        from openajar.node.camoufox.engine import DESKTOP_WORKSPACES

        spec = self.store.require(lane_id).spec
        if spec.kind != LaneKind.BROWSER:
            raise InvalidRequest(f"{lane_id} is a {spec.kind.value} lane; it has no browser window")
        if spec.workspace in DESKTOP_WORKSPACES:
            raise InvalidRequest(f"{lane_id} is an environment's browser; resize its window on the desktop itself")
        path = self.pin_path_for(spec)
        state = self.device_pin_state(spec.device) if spec.device else pin_state(path)
        self.refuse_unsafe_pin(state, f"{lane_id}'s window was not changed")
        return path, state, spec.device

    def plan_fill_window(self, lane_id: str) -> dict[str, Any]:
        """What filling the screen changes for this lane, in plain words. Changes nothing."""
        _path, state, device = self._window_pin(lane_id)
        lanes = sorted(s.id for s in self._device_lanes(device)) if device else [lane_id]
        plan: dict[str, Any] = {"lane": lane_id, "device": device, "lanes": lanes, "from": None, "to": None,
                                "changes": [], "warnings": [], "confirm": False}
        if state.data is None:
            plan["changes"].append(f"{lane_id} has never launched; its window will fill the screen when it does")
            return plan
        gap = window_gap(state.data)
        if gap is None:
            plan["changes"].append(f"{lane_id}'s window ({_size(state.data)}) already fills its screen, or its "
                                   "fingerprint does not say how large the screen is; nothing changes")
            return plan
        plan.update({"from": gap[0], "to": gap[1], "confirm": True})
        plan["changes"].append(f"{lane_id}'s browser window goes from {gap[0]} to {gap[1]}, the size of its screen")
        plan["warnings"].append("Its browser closes for this and opens again at the new size (logins stay; what is "
                                "typed on a page and not saved is lost)")
        plan["warnings"].append("A site can read the window's size. Everything else about the computer stays the "
                                "same, but a site may still ask the account holder to verify")
        others = [i for i in lanes if i != lane_id]
        if others:
            plan["warnings"].append(f"The window belongs to device {device}, so it changes for {', '.join(others)} "
                                    "too")
        return plan

    async def fill_window(self, lane_id: str, *, confirm: bool = False, by: str = "owner") -> dict[str, Any]:
        """Make the lane's window fill its screen from the next launch on. Closes the browsers that use the
        pin first; the pin as it was is kept beside it. Without confirm=True nothing changes."""
        plan = self.plan_fill_window(lane_id)
        if not plan["confirm"]:
            return plan
        if not confirm:
            raise ConfirmRequired(" ".join(w + "." for w in plan["warnings"]) + " Pass --yes to go ahead.",
                                  details=plan)
        closed = [i for i in plan["lanes"] if await self._close_for_window(i)]
        async with self._device_lock(plan["device"]) if plan["device"] else contextlib.nullcontext():
            now = self.plan_fill_window(lane_id)  # read again: a move or another call may have come first
            if (now["device"], now["lanes"]) != (plan["device"], plan["lanes"]):
                raise InvalidRequest(f"{lane_id}'s device changed meanwhile; look again and retry")
            if not now["confirm"]:
                return now
            for other in plan["lanes"]:  # one opened again since: its browser would keep the old window
                self._refuse_busy(other, "change the window of")
            backup = self._write_filled_pin(lane_id)
        for other in plan["lanes"]:
            self._event(other, "window_filled", {"from": plan["from"], "to": plan["to"], "device": plan["device"],
                                                 "by": by, "kept": backup.name})
        log.info("%s: window %s -> %s (by %s)", lane_id, plan["from"], plan["to"], by)
        return {**plan, "done": True, "closed": closed, "kept": str(backup)}

    async def _close_for_window(self, lane_id: str) -> bool:
        """Close the lane's browser if it runs. The owner asked, so a person's control does not stop it."""
        if self.get(lane_id).state not in (LaneState.WARMING, LaneState.WARM, LaneState.ACTIVE):
            return False
        await self.close(lane_id, principal_kind="human")
        return True

    def _write_filled_pin(self, lane_id: str) -> Path:
        """Write the filled pin (no await: nothing launches between the check before it and the write)."""
        from openajar.node.camoufox.pin import backup_pin, write_private_bytes

        path, state, device = self._window_pin(lane_id)
        filled = filled_pin(state.data or {})
        if filled is None or state.raw is None:
            raise InvalidRequest(f"{lane_id}'s fingerprint does not say how large its screen is; nothing was changed")
        if not path.exists():  # the device's file was gone: its lanes' copies are the pin
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_private_bytes(path, state.raw)
        backup = backup_pin(path, 0, label=BEFORE_WINDOW)
        write_private_bytes(path, json.dumps(filled, indent=1, ensure_ascii=False).encode())
        if device:
            self.sync_device_pins(device)
        return backup
