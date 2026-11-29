"""Each account behind its own exit, switched as one (docs/design/many-accounts.md, sections 3 and 4).

When a machine moves from one account to the next, everything that makes the account itself changes
together, to that account's own values and never to anything else: its profile directory, its device
identity (the pinned fingerprint), its proxy and that proxy's exit IP, and the timezone and language that
go with the exit. That is already how a lane opens (one browser process per lane, launched with its own
profile, pin and proxy, so nothing of another account's browser, proxy or open connections is in it). This
module makes the rest of it explicit and checked:

- own_proxy_per_account (node.toml): every account lane must have a proxy of its own. A lane with none
  does not start (it would leave from the machine's own address), and neither does a lane whose proxy is
  another account's exit (the same label, or another label pinned to the same exit IP). An account is a
  device (one company's computer, shared by its lanes, docs/PROXIES.md) or a lane of its own.
- After the self-check has judged the exit IP inside the new browser (openajar.node.lanes.quarantine), the
  timezone and language the browser shows are compared with its pin. Any difference holds the lane with
  the reason, as a self-check failure does, and the browser is closed: it never serves as a mix of two
  accounts.
- Each open records a `switched_in` event with what the account came up as (proxy, exit IP, timezone,
  language, the pin's digest) and how long it took, so a switch can be read back and timed.

A refusal here holds that account only: the runner defers its runs with the reason, and the other
accounts on the machine go on.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from typing import Any

from openajar.core.errors import EngineError, InvalidRequest, LaneQuarantined, OpenajarError
from openajar.core.models import LaneSpec, LaneState, ProxyConfig

log = logging.getLogger("openajar.lanes")

IDENTITY_JS = """
() => ({timezone: Intl.DateTimeFormat().resolvedOptions().timeZone, language: navigator.language,
        languages: Array.from(navigator.languages || [])})
"""


# How a page fails when the proxy under it stopped carrying requests (Firefox's own codes, Playwright's time out)
PROXY_FAILURE_RE = re.compile(r"NS_ERROR_PROXY_[A-Z_]+|NS_ERROR_NET_(TIMEOUT|INTERRUPT|RESET)|Timeout \d+ms exceeded")
PROXY_PROBE_TIMEOUT_S = 8.0


def _host_in(text: str) -> str | None:
    """The host of the first address in an error's text (the page a navigation was going to)."""
    from urllib.parse import urlsplit

    m = re.search(r"https?://[^\s'\")]+", text)
    return (urlsplit(m.group(0)).hostname or None) if m else None


def _probe_proxy(proxy: ProxyConfig, timeout: float) -> None:
    """One request through the proxy from the node itself (ipinfo.io, as `openajar proxy test` asks). Raises OSError."""
    from openajar.core.system import Host

    Host().proxy_exit_info(proxy, timeout=timeout)


def _owner(spec: LaneSpec) -> str:
    """Whose exit a lane's is: its device's (one company's computer), else its own."""
    return f"device:{spec.device}" if spec.device else f"lane:{spec.id}"


def expected_identity(pin_path: Any) -> dict[str, str]:
    """The timezone and language a lane's pin says its browser shows (what the pin holds of them)."""
    try:
        data = json.loads(pin_path.read_text())
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out: dict[str, str] = {}
    if isinstance(data.get("timezone"), str):
        out["timezone"] = data["timezone"]
    lang = data.get("navigator.language")
    if not isinstance(lang, str) and isinstance(data.get("locale:language"), str):
        region = data.get("locale:region")
        lang = data["locale:language"] + (f"-{region}" if isinstance(region, str) and region else "")
    if isinstance(lang, str):
        out["language"] = lang
    return out


def pin_digest(pin_path: Any) -> str | None:
    try:
        return "sha256:" + hashlib.sha256(pin_path.read_bytes()).hexdigest()[:16]
    except OSError:
        return None


class OwnExitMixin:
    """The own-exit rule and the identity check of the lane manager (openajar.node.lanes.LaneManagerImpl)."""

    def own_exit_problem(self, spec: LaneSpec, label: str | None) -> str | None:
        """Why `spec` may not start behind `label`, or None. Only with own_proxy_per_account on."""
        if not getattr(self.config, "own_proxy_per_account", False):
            return None
        proxy = self.proxies_loader().get(label) if label else None
        if proxy is not None and not proxy.check_exit:
            return None  # an environment's tunnel to its own VM: no account, never judged by its exit
        if not label:
            return (f"{spec.id} has no proxy of its own, and on this node every account leaves through its own "
                    "(own_proxy_per_account), so it does not start rather than leave from the machine's own "
                    f"address. Give it its proxy: openajar lane set-proxy {spec.id} <label>")
        mine = _owner(spec)
        others = sorted(r.spec.id for r in self.store.list()
                        if r.spec.id != spec.id and _owner(r.spec) != mine and self._label_of(r.spec) == label)
        if others:
            return (f"{spec.id} would leave through proxy {label}, which is also the exit of {', '.join(others)}: "
                    "another account's. It does not start, so no account ever leaves through another's exit. "
                    f"Give it a proxy of its own: openajar lane set-proxy {spec.id} <label>")
        pin = self.store.proxy_exit(label)
        return self._exit_shared(spec, label, pin.exit_ip) if pin is not None else None

    def _exit_shared(self, spec: LaneSpec, label: str, ip: str | None) -> str | None:
        """Why `ip`, the exit of `label`, is another account's too (another label pinned to it), or None."""
        if not ip or not getattr(self.config, "own_proxy_per_account", False):
            return None
        mine = _owner(spec)
        for other_label in sorted(self.proxies_loader()):
            theirs = self.store.proxy_exit(other_label) if other_label != label else None
            if theirs is None or theirs.exit_ip != ip:
                continue
            users = sorted(r.spec.id for r in self.store.list()
                           if self._label_of(r.spec) == other_label and _owner(r.spec) != mine)
            if users:
                return (f"proxy {label} of {spec.id} exits from {ip}, the same address as proxy {other_label} of "
                        f"{', '.join(users)}: another account's exit. It does not start until each account has an "
                        "exit of its own.")
        return None

    def retry_due(self, lane_id: str) -> bool:
        """Is `lane_id` held only because its proxy did not answer, long enough ago to try it again? Then a
        call or a run opens it again (a new self-check through the same proxy) instead of waiting for a person;
        it comes back on the same exit, or is held again."""
        lane = self._lanes.get(lane_id)
        if lane is None or lane.state != LaneState.QUARANTINED or lane.retry_at is None:
            return False
        rec = self.store.get(lane_id)
        if rec is None or rec.quarantine is not None or lane_id in self._unsaved_quarantines:
            return False  # a quarantine a person clears is never retried
        return self.clock() >= lane.retry_at

    async def proxy_failed(self, lane_id: str | None, error: BaseException) -> OpenajarError | None:
        """A page that failed the way it fails when the proxy under it stopped carrying requests: the proxy is
        asked from the node, and when it does not answer either, the lane is held the way a self-check holds it
        (closed, the reason naming the proxy, tried again after PROXY_RETRY_S) and the error to raise instead
        is returned. When the proxy answers from the node but refused this page (NS_ERROR_PROXY_FORBIDDEN: its
        provider does not carry that site, as many do not carry government sites), the lane stays open and the
        error to raise names the proxy and the site. None: not a proxy's failure (no proxy, another error, or
        the proxy answers: the site is slow), and the caller raises its own error."""
        from openajar.node.camoufox.engine import proxy_why
        from openajar.node.lanes.launch import unreachable_reason
        from openajar.node.lanes.quarantine import PROXY_RETRY_S

        if lane_id is None or not PROXY_FAILURE_RE.search(str(error)):
            return None
        rec = self.store.get(lane_id)
        lane = self._lanes.get(lane_id)
        if rec is None or lane is None:
            return None
        try:
            proxy = self._proxy_for(rec.spec)
        except InvalidRequest:
            return None
        if proxy is None or not proxy.check_exit:
            return None
        probe = getattr(self, "proxy_probe", None) or _probe_proxy
        try:
            await asyncio.to_thread(probe, proxy, PROXY_PROBE_TIMEOUT_S)
        except OSError as e:
            why = proxy_why(e)
        else:  # it carries a request from here: the site itself failed, or the proxy does not carry this one
            if "NS_ERROR_PROXY_FORBIDDEN" not in str(error):
                return None
            host = _host_in(str(error)) or "this site"
            return EngineError(f"{lane_id}: proxy {proxy.label} refuses {host} (NS_ERROR_PROXY_FORBIDDEN), while it "
                               "carries other sites: its provider does not carry this one. The page did not load and "
                               "nothing went another way. Do not try another account for it; tell your user that "
                               f"this account's proxy does not reach {host}")
        reason = unreachable_reason(lane_id, proxy, why).replace(f"so {lane_id} did not start",
                                                                 f"so {lane_id} was closed mid-page")
        async with lane.op:
            if lane.state != LaneState.QUARANTINED:
                await self._teardown(lane_id, lane, LaneState.QUARANTINED)
            lane.quarantine_reason = reason
            lane.retry_at = self.clock() + PROXY_RETRY_S
        log.warning("%s: held: %s", lane_id, reason)
        self._event(lane_id, "switch_refused", {"proxy": proxy.label, "reason": reason, "mid_page": True})
        await self._notify()
        return LaneQuarantined(self._quarantine_message(lane_id, lane))

    def _label_of(self, spec: LaneSpec) -> str | None:
        if spec.device:
            try:
                return self._require_device(spec.device).proxy_label
            except Exception:  # noqa: BLE001 - a device that is gone: the lane's own label
                return spec.proxy_label
        return spec.proxy_label

    async def verify_identity(self, spec: LaneSpec, lane: Any, proxy: ProxyConfig | None,
                              started: float) -> str | None:
        """Read the timezone and language inside the lane's new browser and compare them with its pin.
        Records the switch; returns a reason to hold the lane, or None."""
        shared = self._exit_shared(spec, proxy.label, getattr(lane, "exit_ip", None)) if proxy else None
        if shared:
            self._event(spec.id, "switch_refused", {"reason": shared})
            return shared
        pin_path = self.pin_path_for(spec) if spec.device else self.config.fingerprint_path(spec.id)
        want = expected_identity(pin_path)
        seen: dict[str, Any] = {}
        if want and lane.session is not None:
            try:
                page = await lane.session.page()
                got = await page.evaluate(IDENTITY_JS)
                seen = got if isinstance(got, dict) else {}
            except Exception as e:  # noqa: BLE001 - a browser that cannot say who it is does not serve
                return f"could not read {spec.id}'s timezone and language in its new browser: {type(e).__name__}"
        wrong = [f"{k} {seen.get(k)!r}, not its own {v!r}" for k, v in want.items() if seen.get(k) != v]
        detail = {"proxy": proxy.label if proxy else None, "exit_ip": getattr(lane, "exit_ip", None),
                  "timezone": seen.get("timezone"), "language": seen.get("language"),
                  "pin": pin_digest(pin_path), "profile": str(self.config.profile_dir(spec.id)),
                  "seconds": round(self.clock() - started, 3)}
        if wrong:
            self._event(spec.id, "switch_refused", {**detail, "wrong": wrong})
            return (f"{spec.id} came up showing {'; '.join(wrong)}, so it was closed before it served: an "
                    "account only ever runs as itself")
        self._event(spec.id, "switched_in", detail)
        log.info("%s: switched in behind %s (exit %s, %s, %s) in %.2fs", spec.id, detail["proxy"] or "no proxy",
                 detail["exit_ip"] or "?", detail["timezone"] or "?", detail["language"] or "?", detail["seconds"])
        return None
