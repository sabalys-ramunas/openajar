"""Camoufox engine: one AsyncCamoufox persistent context (one Firefox process) per lane.

The fingerprint is pinned on first launch and every later launch is the same device. Camoufox resolves an identity before each launch
(launch_options), and on a relaunch it still draws a fresh fingerprint to fill whatever the pin
lacks. So the engine resolves the options itself, completes a new identity before the browser
first starts, and hands the browser exactly the pinned config on every launch after that; a pin
made before this (version 1) is completed once on its next launch. The browser's own
CAMOU_CONFIG_* (in /proc/<pid>/environ) is read back to check it got that config.

camoufox and playwright are imported inside the functions that use them, never at module
import time.

A session tracks every page of its context (PageTracker): popups and new tabs become the page
the lane acts in, dialogs are owned by a DialogGuard, and downloads land in the lane outbox
(`<lane dir>/files/outbox`, next to the profile).

Signed agent identity (openajar.webbotauth): with an `identity` provider, a launch installs the
lane's Web Bot Auth signing route, and only when the lane lists hosts to sign for. An empty list
installs no route at all, because any route makes Firefox pause every request of the context and
stop storing responses in its HTTP cache (docs/design/egress-guard.md).

Every session has one RouteDispatcher (openajar.node.routes), the only owner of the context's
routes, and one LaneGuard (openajar.node.egress), the lane's egress guard. The guard listens to
requests and needs no route; on a strict lane it adds a route through the dispatcher, ahead of
the signer, only while an agent acts.

The engine's parts live beside this module: procs (the browser's processes), pin (the pin file and
its model), config (the config a launch gives the browser), launch (LaunchPlan and the Camoufox
lookups), window (the window's size and place), prefs, pages (PageTracker) and session
(CamoufoxSession).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import random
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from openajar.core import clock
from openajar.core.aio import run_to_end
from openajar.core.errors import EngineError, OpenajarError, ProxyUnreachable
from openajar.core.models import LaneSpec, ProxyConfig
from openajar.node import human, xkeyboard
from openajar.node.browser_output import (
    browser_error,
    capture_driver_stderr,
    forget_browser,
    watch_browser,
    watch_profile,
)
from openajar.node.camoufox.config import (
    _app_version,  # noqa: F401  (served at the old path)
    _oscpu,  # noqa: F401  (served at the old path)
    brief,
    canvas_covered,
    complete_config,
    config_of_env,
    distance_km,  # noqa: F401  (served at the old path)
    has_location,
    launch_config,
    location_change,
    pinned_location,
    pinned_prefs,
    snap_cores,  # noqa: F401  (served at the old path)
    with_config,
    zone_env,
)
from openajar.node.camoufox.launch import (
    CamoufoxGeo,
    ExitGeo,
    LaunchPlan,
    _camoufox_version,
    _pref_env,
    _resolve_options,
    installed_browser_version,
)
from openajar.node.camoufox.pages import (
    PageTracker,  # noqa: F401  (served at the old path)
    _first_line,
    forget_context,  # noqa: F401  (served at the old path)
    tracker_for,  # noqa: F401  (served at the old path)
)
from openajar.node.camoufox.pin import (
    AVAIL_TOP,  # noqa: F401  (served at the old path)
    CANVAS_PREF,
    CANVAS_TARGETS,
    DRAWN_KEYS,
    GEO_PREF,
    GEOLOCATION_PREFIX,  # noqa: F401  (served at the old path)
    HARDENING,
    LAUNCHER_KEYS,
    MESA_MAX_SIZE,  # noqa: F401  (served at the old path)
    PIN_META,
    PIN_VERSION,
    QUOTA_10_GIB_KB,  # noqa: F401  (served at the old path)
    QUOTA_PREF,  # noqa: F401  (served at the old path)
    SOFTWARE_HOST_GPUS,
    WEBGL_SIZE_KEYS,  # noqa: F401  (served at the old path)
    WEBRTC_KEYS,
    Pin,
    backup_pin,
    browser_view,
    harden,
    hardened,
    load_pin,
    os_of,
    parse_camou_config,
    read_pin,
    split_pin,  # noqa: F401  (served at the old path)
    write_private_bytes,  # noqa: F401  (served at the old path)
    write_private_json,
)
from openajar.node.camoufox.prefs import (
    CACHE_PREFS,
    LINUX_HOST_PREFS,
    OWN_EXIT_PREFS,
    PRIVATE_NET_PAC,
    SPLIT_VIEW_KEYS,
    SPLIT_VIEW_PREFS,
    STEADY_CHROME_PREFS,
    WEBRTC_PROXY_PREFS,
    WHEEL_PREFS,
)
from openajar.node.camoufox.procs import (
    BROWSER_BIN,  # noqa: F401  (served at the old path)
    _is_browser,  # noqa: F401  (served at the old path)
    browser_pids,
    browser_pids_under,
)
from openajar.node.camoufox.session import CamoufoxSession
from openajar.node.camoufox.window import (
    display_size_of,
    maximized,
    place_window,
    window_position_of,
    window_size_of,
)
from openajar.node.display import kill_processes
from openajar.node.egress import TRACE_NAME as EGRESS_TRACE_NAME
from openajar.node.egress import EgressTrace, LaneGuard
from openajar.node.files import FilesConfig, LaneFiles
from openajar.node.interaction.dialogs import DIALOG_TIMEOUT

log = logging.getLogger("openajar.engine.camoufox")


def read_browser_config(pid: int) -> dict[str, Any]:
    return parse_camou_config(Path(f"/proc/{pid}/environ").read_bytes())


def _host_cores() -> int | None:
    try:
        return len(os.sched_getaffinity(0)) or None
    except (AttributeError, OSError):
        return os.cpu_count()


# ---- engine -----------------------------------------------------------------------

# Lanes whose browser is a desktop window filling the screen when its identity is drawn (the first
# launch): an agent environment's own browser (openajar.environments, workspace "env"). Its pages are
# the agent's work, checked at a desktop width, so a drawn half-screen window (676 px wide, which
# shows every page's phone layout) would make each check and screenshot wrong. An account lane keeps
# the window its identity draws, as a real person's browser has.
DESKTOP_WORKSPACES = frozenset({"env"})

# An option only the engine reads (plan_launch drops it before Camoufox sees it): this first launch takes the
# languages of the country the lane's own proxy exits in, as a browser set up there has them (docs/PROXIES.md:
# the pin's timezone, locale and location come from the exit). Camoufox applies a `locale` after its geoip, so
# the lane's default en-US would otherwise be pinned in Riga or Warsaw beside the exit's timezone.
EXIT_LOCALE = "_openajar_exit_locale"
# An option the engine reads: a new account lane's drawn window is made to fill its work area (window.maximized).
MAXIMIZED_OPTION = "_openajar_maximized"
DEFAULT_LOCALE = "en-US"  # LaneSpec.locale when nobody chose one


def uncovered(pin: Pin, path: Path, lane_id: str) -> Pin:
    """A Linux lane pinned with its canvas covered (a pin made between the GPU hardening and 0.9) gets it
    uncovered, once: written, the old pin kept beside it. The cover is random data on every read, so no site
    ever saw one canvas from this lane, and none is lost; what it did see was a browser whose flat fill is
    not flat. Another OS's identity keeps its cover (Camoufox's own choice for it). On a write that fails,
    this launch still has it."""
    if os_of(pin.config) != "linux" or pin.meta.get("canvas_noise") is not True or pin.version != PIN_VERSION:
        return pin
    better = Pin(pin.config, {**pin.meta, "canvas_noise": False, "canvas_uncovered": True})
    try:
        backup_pin(path, pin.version, label="canvas-covered")
        write_private_json(path, better.to_json())
        log.info("%s: the pinned device's canvas is no longer covered with random data (a page read a flat "
                 "fill as noise); it reads what the node draws", lane_id)
    except OSError as e:
        log.warning("%s: could not write the pin with its canvas uncovered (%s); this launch has it anyway",
                    lane_id, e)
    return better


def clear_split_view_keys(profile_dir: Path) -> None:
    """Clear the split view shortcuts in the lane's customKeys.json (Firefox's customizable shortcuts, read at
    every window's start): an entry with no keys is a shortcut with none. Other entries the file holds are kept.
    Never stops a launch: the pref still holds without it, and the shortcut is a human's key on the live view."""
    path = profile_dir / "customKeys.json"
    try:
        data = json.loads(path.read_text()) if path.exists() else {}
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if all(data.get(key) == {} for key in SPLIT_VIEW_KEYS):
        return
    data.update({key: {} for key in SPLIT_VIEW_KEYS})
    try:
        write_private_json(path, data)
    except OSError as e:
        log.warning("could not clear the split view shortcuts in %s (%s); the browser keeps the defaults",
                    path, e)


class CamoufoxEngine:
    name = "camoufox"

    def __init__(
        self,
        *,
        screen: tuple[int, int] = (1920, 1080),
        launch_timeout: float = 120.0,
        close_timeout: float = 15.0,
        extra_options: dict[str, Any] | None = None,
        files: FilesConfig | None = None,
        dialog_timeout: float = DIALOG_TIMEOUT,
        geo: ExitGeo | None = None,
        resolve: Callable[..., dict[str, Any]] | None = None,
        identity: Any = None,
        identity_os: list[str] | None = None,
        browser_version: Callable[[], str | None] | None = None,
        sound: Any = None,
    ):
        self.screen = screen
        self.sound = sound  # openajar.node.sound.NodeSound: the browsers' sound device, or None
        # The OS a new lane's identity claims (Camoufox's `os`: windows, macos, linux), drawn on its
        # first launch only; every later launch replays the pin. None: Camoufox's own mix.
        self.identity_os = list(identity_os) if identity_os else None
        # Xvfb has no GPU path, so a Linux node renders WebGL with llvmpipe unless Camoufox's
        # virtual-gpu display is in use (extra_options headless="virtual-gpu").
        self.software_rendering = sys.platform.startswith("linux") and \
            (extra_options or {}).get("headless") != "virtual-gpu"
        self.launch_timeout = launch_timeout
        self.close_timeout = close_timeout
        self.identity = identity  # webbotauth.route.IdentityProvider, or None: no lane signs
        self.extra_options = dict(extra_options or {})
        self.files = files or FilesConfig()
        self.dialog_timeout = dialog_timeout
        self.geo: ExitGeo = geo or CamoufoxGeo()
        self.resolve = resolve or _resolve_options  # Camoufox's launch_options (tests pass a fake)
        # The installed browser's version, for the Firefox version bump (bump_firefox). A fake
        # resolve has no real browser behind it, so its version is unknown unless a test gives one.
        self.browser_version = browser_version or (
            (lambda: installed_browser_version(self.extra_options.get("executable_path")))
            if resolve is None else (lambda: None))

    def options(self, spec: LaneSpec, *, profile_dir: Path, fingerprint_path: Path, display: str,
                proxy: ProxyConfig | None, xauthority: str | None = None) -> dict[str, Any]:
        """AsyncCamoufox launch options for one lane (separate so tests can check them)."""
        pin = load_pin(fingerprint_path, spec.id) if fingerprint_path.exists() else None
        return self._options(spec, profile_dir=profile_dir, display=display, proxy=proxy, pin=pin,
                             xauthority=xauthority)

    def _options(self, spec: LaneSpec, *, profile_dir: Path, display: str, proxy: ProxyConfig | None,
                 pin: Pin | None, xauthority: str | None = None) -> dict[str, Any]:
        from camoufox.fingerprints import Screen

        # launch_options() uses `env` instead of os.environ (it does not merge), so pass a
        # full copy pointed at the lane's display. X11 only: Xvfb has no Wayland.
        env = {k: v for k, v in os.environ.items() if k != "WAYLAND_DISPLAY"}
        env.update(DISPLAY=display, GDK_BACKEND="x11", MOZ_ENABLE_WAYLAND="0")
        if xauthority:  # the lane's Xvfb takes only clients that hold its cookie
            env["XAUTHORITY"] = xauthority
        opts: dict[str, Any] = {
            "persistent_context": True,
            "user_data_dir": str(profile_dir),
            "headless": False,
            "geoip": True,
            "humanize": True,
            "locale": spec.locale,
            "enable_cache": True,
            "i_know_what_im_doing": True,
            "env": env,
            # Bound any generated geometry to the Xvfb screen. With a pinned config the
            # screen comes from the pin and this bound has nothing left to fill.
            "screen": Screen(max_width=self.screen[0], max_height=self.screen[1]),
        }
        # Firefox sends localhost straight past a proxy, so a page in one lane could reach the
        # node's own services (live viewers, the MCP port). Proxied lanes send localhost through
        # the proxy too (it cannot reach the node's loopback); lanes without a proxy get a PAC
        # that blackholes loopback, private and link-local ranges.
        opts["firefox_user_prefs"] = {**CACHE_PREFS, **STEADY_CHROME_PREFS, **WHEEL_PREFS, **SPLIT_VIEW_PREFS,
                                      **(LINUX_HOST_PREFS if sys.platform.startswith("linux") else {}),
                                      **self._network_guard_prefs(proxied=bool(proxy), pac_dir=profile_dir.parent),
                                      CANVAS_PREF: ""}
        if proxy:
            p = {"server": proxy.server}
            if proxy.username:
                p["username"] = proxy.username
            if proxy.password:
                p["password"] = proxy.password
            opts["proxy"] = p
            if getattr(proxy, "scheme", "http") == "socks5":
                # an environment's tunnel (openajar.environments): names are looked up on its VM too, so
                # localhost and the VM's own names are the VM's
                opts["firefox_user_prefs"]["network.proxy.socks_remote_dns"] = True
        if pin is None and spec.workspace not in DESKTOP_WORKSPACES:
            opts[MAXIMIZED_OPTION] = True  # a new lane's window fills its work area (plan_launch)
        if pin is None and spec.workspace in DESKTOP_WORKSPACES:
            width, height = self.screen
            opts["screen"] = Screen(min_width=width, max_width=width, min_height=height, max_height=height)
            opts["window"] = (width, height)  # Camoufox fits it to the screen's available area
        if pin is None and proxy is not None and getattr(proxy, "check_exit", True) \
                and spec.workspace not in DESKTOP_WORKSPACES and spec.locale == DEFAULT_LOCALE:
            opts[EXIT_LOCALE] = True  # an account's own exit: its languages, found in plan_launch
        if pin is None and self.identity_os:
            opts["os"] = list(self.identity_os)
            if self.identity_os == ["linux"] and self.software_rendering:
                opts["webgl_config"] = random.choice(SOFTWARE_HOST_GPUS)
                # a named GPU makes Camoufox cover canvas and WebGL read-outs with random data, new on every
                # read: a flat fill then reads back another colour and one drawing hashes two ways in a page,
                # which no browser does (the red team's host.canvas_noise). Uncovered, a Linux identity on a
                # Linux node reads what the node draws, as an environment's browser does (vmharden.first_draw).
                opts.setdefault("canvas_noise", False)
        if pin is not None:
            # A version 1 pin goes in exactly as stored: Camoufox seeds fonts, voices, media devices
            # and WebGL from a hash of the config it is given, so this is what reproduces what every
            # relaunch has shown, and its completion keeps those values.
            opts.update(config=dict(pin.config), os=os_of(pin.config))
            pinned = pinned_locale(pin.config)
            if pinned:  # the languages the pin holds (an exit's), never the lane's default over them
                opts["locale"] = pinned
            if has_location(pin.config):
                opts["geoip"] = False  # the pinned location stands; plan_launch checks the exit
            if isinstance(pin.meta.get("canvas_noise"), bool):
                opts["canvas_noise"] = pin.meta["canvas_noise"]
            prefs = pin.meta.get("prefs")
            if isinstance(prefs, dict):
                opts["firefox_user_prefs"].update(pinned_prefs(prefs))
        opts.update(self.extra_options)
        return opts

    def window_size(self, fingerprint_path: Path) -> tuple[int, int] | None:
        """The lane's browser window size from its pin, or None before the first launch or for a
        pin without one."""
        try:
            return window_size_of(read_pin(fingerprint_path)) if fingerprint_path.exists() else None
        except (OSError, EngineError):
            return None

    def display_size(self, fingerprint_path: Path) -> tuple[int, int] | None:
        """The size the lane's display is made: the pinned screen (display_size_of), or None before
        the first launch."""
        try:
            return display_size_of(read_pin(fingerprint_path)) if fingerprint_path.exists() else None
        except (OSError, EngineError):
            return None


    def _network_guard_prefs(self, *, proxied: bool, pac_dir: Path) -> dict[str, Any]:
        webrtc = {**WEBRTC_PROXY_PREFS, **OWN_EXIT_PREFS} if proxied else {}
        if getattr(self, "allow_private_network", False):
            return webrtc
        prefs: dict[str, Any] = {
            "network.proxy.allow_hijacking_localhost": True,
            "network.proxy.no_proxies_on": "",
            **webrtc,
        }
        if not proxied:
            # Firefox does not load a PAC from a data: URL (it then fails closed and blocks
            # everything), so the PAC is a file next to the profile.
            pac = pac_dir / "network-guard.pac"
            if not pac.exists() or pac.read_text() != PRIVATE_NET_PAC:
                pac.write_text(PRIVATE_NET_PAC)
                pac.chmod(0o644)
            prefs["network.proxy.type"] = 2
            prefs["network.proxy.autoconfig_url"] = pac.resolve().as_uri()
        return prefs

    # ---- one launch -----------------------------------------------------------------------

    def plan_launch(self, lane_id: str, opts: dict[str, Any], pin: Pin | None) -> LaunchPlan:
        """Resolve one launch with Camoufox and settle what it would leave to chance. Blocking (it
        can look up the exit IP and read the GeoIP database), so launch() runs it in a thread.

        First launch: the identity Camoufox draws is completed before the browser ever shows it,
        and that is the pin. Every later launch: the browser gets exactly the pinned config, with
        the pinned prefs; a pin older than version 2, or one that lacks a key, is completed on this
        launch (once) and rewritten after the browser has started with it."""
        maximize = bool(opts.get(MAXIMIZED_OPTION))
        kwargs = {k: v for k, v in opts.items()
                  if k not in ("persistent_context", EXIT_LOCALE, MAXIMIZED_OPTION)}
        kwargs.setdefault("pin_cpu_cores", False)  # AsyncNewBrowser's own default
        bumped = self.bump_firefox(lane_id, pin)
        if bumped is not None:  # Camoufox is given the new version, so what it resolves agrees
            pin, update = bumped
            kwargs["config"] = dict(pin.config)
        if pin is None and kwargs.get("proxy") and kwargs.get("geoip") is True:
            exit_ip = self._first_exit(lane_id, kwargs["proxy"])  # ProxyUnreachable: nothing starts
            if opts.get(EXIT_LOCALE):
                langs = self._exit_languages(lane_id, exit_ip)
                if langs:
                    kwargs["locale"] = langs
        try:
            resolved = dict(self.resolve(**kwargs))
        except Exception as e:
            if kwargs.get("proxy") and _exit_lookup_failed(e):
                raise ProxyUnreachable(f"{lane_id}: its proxy did not carry the exit lookup",
                                       why=proxy_why(e)) from e
            raise
        drawn = config_of_env(resolved.get("env") or {})
        prefs = dict(resolved.get("firefox_user_prefs") or {})
        identity = {k: v for k, v in drawn.items() if k not in LAUNCHER_KEYS}
        notes: list[tuple[str, dict[str, Any]]] = []
        new_pin: dict[str, Any] | None = None
        if pin is None:
            config, filled = complete_config(identity, host_cores=_host_cores())
            config, prefs, hardening = harden(config, prefs, host_cores=_host_cores())
            fitted = maximized(config) if maximize else None  # the drawn window, made to fill the work area
            config = fitted or config
            meta: dict[str, Any] = {
                "version": PIN_VERSION, "pinned_at": clock.iso(z=True, timespec="seconds"), "camoufox": _camoufox_version(),
                "prefs": pinned_prefs(prefs), "canvas_noise": canvas_covered(prefs),
                "geo": self._exit_record(config), "filled": sorted(filled), "hardening": HARDENING,
                "maximized": fitted is not None}
            new_pin = {**config, PIN_META: meta}
            self._set_prefs(resolved, prefs)
            notes.append(("fingerprint_pinned", {"os": os_of(config), "keys": len(config), "filled": brief(filled),
                                                 "hardened": brief(hardening)}))
        elif pin.version > PIN_VERSION:
            log.warning("%s: the pin is version %d, newer than this openajar understands (%d); it is used as it is",
                        lane_id, pin.version, PIN_VERSION)
            config, meta = pin.config, pin.meta
        else:
            legacy = pin.version < PIN_VERSION
            config, filled = complete_config(pin.config, derived=identity if legacy else None,
                                             host_cores=_host_cores())
            meta = dict(pin.meta)
            if filled or legacy or any(k not in meta for k in ("prefs", "canvas_noise", "geo")):
                earlier = meta.get("filled") if isinstance(meta.get("filled"), list) else []
                meta.update(version=PIN_VERSION, completed_at=clock.iso(z=True, timespec="seconds"), completed_from=pin.version,
                            camoufox=meta.get("camoufox") or _camoufox_version(),
                            filled=sorted({*map(str, earlier), *filled}))
                meta.setdefault("prefs", pinned_prefs(prefs))
                meta.setdefault("canvas_noise", canvas_covered(prefs))
                meta.setdefault("geo", self._exit_record(config))
                new_pin = {**config, PIN_META: meta}
                notes.append(("fingerprint_completed", {"from_version": pin.version, "filled": brief(filled)}))
        backup_label = None
        if bumped is not None:
            if new_pin is None:
                backup_label = f"firefox-{update['from']}"
            new_pin = {**config, PIN_META: meta}
            notes.append(("fingerprint_version_bumped", dict(update)))
        missing = [k for k in DRAWN_KEYS if k not in config]
        if missing:
            log.warning("%s: the pin has no %s and no rule can set it without inventing a device; the browser "
                        "shows its own value", lane_id, ", ".join(missing))

        final, changed, dropped = launch_config(config, drawn)
        if pin is not None:
            if changed:
                log.warning("%s: Camoufox changed the pinned %s on this launch; the pinned values are used",
                            lane_id, ", ".join(changed))
            if dropped:
                log.info("%s: left out %s, which Camoufox drew on this launch and the pin does not hold",
                         lane_id, ", ".join(dropped))
            if opts.get("geoip") is False:
                self._check_exit(lane_id, Pin(config, meta), final, opts.get("proxy"), notes)
            self._hold_prefs(lane_id, meta, prefs, resolved)
        final = browser_view(final, meta)
        resolved["env"] = zone_env(with_config(resolved.get("env") or {}, final), final)
        return LaunchPlan(resolved, final, first=pin is None, pin=new_pin,
                          old_version=pin.version if pin is not None else None, notes=notes,
                          backup_label=backup_label)

    def bump_firefox(self, lane_id: str, pin: Pin | None) -> tuple[Pin, dict[str, Any]] | None:
        """The pin with its Firefox version moved to the installed browser's, as a real Firefox
        updates itself, or None when there is nothing to move: no pin, a version 1 pin (it is
        completed from the draws it has always shown first, and moved on its next launch), a pin
        newer than this openajar, an installed version that is unknown, the same or older (never
        moved back: `openajar lane audit` fails that). Only node.fingerprint.VERSION_KEYS change (the
        rv: and Firefox/ tokens of the user agent and its header); oscpu, platform and the whole
        device stay. The move is recorded in the pin's firefox_updates."""
        from openajar.node.fingerprint import browser_major, bump, pinned_major

        if pin is None or pin.version != PIN_VERSION:
            return None
        verstr = self.browser_version()
        installed, pinned = browser_major(verstr), pinned_major(pin.config)
        if installed is None or pinned is None or installed <= pinned:
            return None
        config, changed = bump(pin.config, installed)
        if not changed:
            return None
        update = {"from": pinned, "to": installed, "browser": verstr, "keys": changed, "at": clock.iso(z=True, timespec="seconds")}
        earlier = pin.meta.get("firefox_updates") if isinstance(pin.meta.get("firefox_updates"), list) else []
        log.info("%s: Camoufox is now Firefox %d; the pin's Firefox %d moves with it (%s), as a real Firefox "
                 "updates itself; the device stays", lane_id, installed, pinned, ", ".join(changed))
        return Pin(config, {**pin.meta, "firefox_updates": [*earlier, update]}), update

    def _first_exit(self, lane_id: str, proxy: dict[str, str]) -> str:
        """The exit a first launch places the lane at, looked up through the lane's own proxy (Camoufox's
        geoip asks the same and reuses this answer, so the launch makes no second request). A proxy that
        carries nothing raises ProxyUnreachable: the browser never starts without it."""
        try:
            return str(self.geo.exit_ip(proxy))
        except Exception as e:
            raise ProxyUnreachable(f"{lane_id}: its proxy did not carry the exit lookup", why=proxy_why(e)) from e

    def _exit_languages(self, lane_id: str, ip: str) -> list[str] | None:
        """navigator.languages for a browser at `ip`'s country, or None when the country is not known: the lane's
        own locale stays. The country's Firefox list (openajar.core.exitplace), with the first language and the
        exit's country in front (lv-LV, lv, en-US, en): Camoufox's launcher draws a region at random for a first
        tag without one, and an environment's machine sets the page's locale after the launcher, which a lane
        does not."""
        from openajar.core.exitplace import exit_languages, launcher_locale

        try:
            country = self.geo.locate(ip).get("country")
        except Exception as e:  # noqa: BLE001 - only the language depends on it
            log.info("%s: could not tell the exit's country (%s); the lane's locale stays", lane_id, _first_line(e))
            return None
        langs = exit_languages({"country": country})
        if langs:
            langs = list(dict.fromkeys([launcher_locale(langs, country), *langs]))
            log.info("%s: a first launch in %s takes its languages: %s", lane_id, country, ", ".join(langs))
        return langs

    def _exit_record(self, config: dict[str, Any]) -> dict[str, Any]:
        """The exit IP a pin's location came from (the WebRTC address Camoufox set from it), and
        that IP's country from the GeoIP database."""
        ip = next((config[k] for k in WEBRTC_KEYS if config.get(k)), None)
        if not ip:
            return {}
        try:
            return {"ip": ip, "country": self.geo.locate(str(ip)).get("country")}
        except Exception as e:  # noqa: BLE001 - the country is only for a later comparison
            log.info("could not look up the country of %s: %s", ip, _first_line(e))
            return {"ip": ip, "country": None}

    def _check_exit(self, lane_id: str, pin: Pin, final: dict[str, Any], proxy: dict[str, str] | None,
                    notes: list[tuple[str, dict[str, Any]]]) -> None:
        """The pinned location is never derived again. Warn when the exit has moved away from it, and say
        when its address changed (the network's, not the device's)."""
        pinned = pinned_location(pin)
        try:
            ip = self.geo.exit_ip(proxy)
            here = self.geo.locate(ip)
        except Exception as e:  # noqa: BLE001 - never stop a launch over the comparison
            log.warning("%s: could not look up where the exit is (%s); the pinned location is used", lane_id,
                        _first_line(e))
            return
        moved = location_change(pinned, here)
        if moved:
            log.warning("%s: the exit is no longer where the pin says (%s). The lane keeps its pinned timezone and "
                        "location; check the proxy, or give the account a lane made in the new place",
                        lane_id, moved)
            notes.append(("fingerprint_location_changed", {"pinned": pinned, "exit": here, "change": moved}))
        if pinned["ip"] and ip != pinned["ip"]:
            # the browser is handed no WebRTC address (pin.browser_view), so nothing it shows follows this
            log.warning("%s: the exit IP is %s, not the pinned %s (what sites see); every pinned value stays",
                        lane_id, ip, pinned["ip"])
            notes.append(("fingerprint_exit_ip_changed", {"pinned": pinned["ip"], "exit": ip}))

    def _hold_prefs(self, lane_id: str, meta: dict[str, Any], prefs: dict[str, Any],
                    resolved: dict[str, Any]) -> None:
        """Make the launch carry the pinned prefs and canvas decision (they went in as options, so
        this only acts if Camoufox overrode one)."""
        want = pinned_prefs(meta.get("prefs") if isinstance(meta.get("prefs"), dict) else {})
        canvas = meta.get("canvas_noise")
        if isinstance(canvas, bool) and canvas_covered(prefs) != canvas:
            want[CANVAS_PREF] = ",".join(CANVAS_TARGETS) if canvas else ""
        fixed = {k: v for k, v in want.items() if prefs.get(k) != v}
        if not fixed:
            return
        # Camoufox allows location whenever the config it is given holds a position, which a hardened
        # pin does (the browser never gets it): putting the pinned "ask" back is the plan, not news.
        news = sorted(k for k in fixed if not (k == GEO_PREF and hardened(meta)))
        if news:
            log.warning("%s: Camoufox changed the pinned prefs %s on this launch; the pinned values are used",
                        lane_id, ", ".join(news))
        prefs.update(fixed)
        self._set_prefs(resolved, prefs)

    @staticmethod
    def _set_prefs(resolved: dict[str, Any], prefs: dict[str, Any]) -> None:
        """Make this launch carry `prefs`: in the options and in Camoufox's environment."""
        resolved["firefox_user_prefs"] = prefs
        env = {k: v for k, v in (resolved.get("env") or {}).items() if not k.startswith("CAMOU_PREFS_")}
        resolved["env"] = {**env, **_pref_env(prefs)}

    def settle_pin(self, lane_id: str, fingerprint_path: Path, plan: LaunchPlan, pid: int | None) -> None:
        """After the browser started: check that it carries the planned config, then write the pin
        (a first launch, or a completion, which keeps the old pin beside it). A first launch the
        browser cannot be checked for fails; a completion that cannot be checked is left for the
        next launch, and the pin stays as it was."""
        running: dict[str, Any] | None = None
        if pid is not None:
            try:
                running = read_browser_config(pid)
            except (OSError, EngineError, ValueError) as e:
                log.warning("%s: could not read the browser's config back: %s", lane_id, _first_line(e))
        expected = json.loads(json.dumps(plan.config))
        differs = [] if running is None else sorted(k for k in expected.keys() | running.keys()
                                                    if expected.get(k) != running.get(k))
        if plan.pin is None:
            if differs:
                log.warning("%s: the browser runs with a config other than the pinned one (%s)", lane_id,
                            ", ".join(differs[:10]))
            else:
                log.info("%s: launched with the pinned fingerprint", lane_id)
            return
        if running is None or differs:
            why = (f"it differs in {', '.join(differs[:10])}" if differs
                   else "the browser process was not found in /proc")
            if plan.first:
                raise EngineError(f"the browser's fingerprint could not be checked: {why}")
            log.warning("%s: the pin was not updated on this launch (%s); it stays as it was", lane_id, why)
            plan.notes[:] = [n for n in plan.notes if n[0] not in ("fingerprint_completed", "fingerprint_version_bumped")]
            return
        meta = plan.pin.get(PIN_META, {})
        if plan.first:
            try:
                write_private_json(fingerprint_path, plan.pin, exclusive=True)
            except FileExistsError:
                # Another writer pinned this computer while the browser started (a device's pin
                # taken from a lane). That pin wins; this browser shows a draw nothing pinned.
                raise EngineError("a pin was written while this first launch started, so this browser shows a "
                                  "fingerprint nothing pinned; it was closed. Open the lane again to launch with "
                                  "the pin") from None
            log.info("%s: fingerprint pinned on first launch (%d keys; set %s, which Camoufox would draw again on "
                     "each launch)", lane_id, len(plan.pin) - 1, ", ".join(meta.get("filled") or []) or "nothing")
            return
        backup = backup_pin(fingerprint_path, plan.old_version or 1, label=plan.backup_label)
        write_private_json(fingerprint_path, plan.pin)
        for kind, detail in plan.notes:
            if kind in ("fingerprint_completed", "fingerprint_version_bumped"):
                detail["backup"] = str(backup)
        completed = next((d for kind, d in plan.notes if kind == "fingerprint_completed"), None)
        if completed is not None:
            log.info("%s: completed the pinned fingerprint (version %d to %d): filled %s; the old pin is kept at %s",
                     lane_id, plan.old_version or 1, PIN_VERSION,
                     ", ".join(f"{k}={json.dumps(v)}" for k, v in completed["filled"].items()) or "nothing", backup)
        bumped = next((d for kind, d in plan.notes if kind == "fingerprint_version_bumped"), None)
        if bumped is not None:
            log.info("%s: the pin now says Firefox %d (was %d); the old pin is kept at %s", lane_id, bumped["to"],
                     bumped["from"], backup)

    async def launch(
        self,
        spec: LaneSpec,
        *,
        profile_dir: Path,
        fingerprint_path: Path,
        display: str,
        xauthority: str | None = None,
        proxy: ProxyConfig | None,
    ) -> CamoufoxSession:
        from camoufox.async_api import AsyncNewBrowser
        from playwright.async_api import async_playwright

        profile_dir.mkdir(parents=True, exist_ok=True)
        clear_split_view_keys(profile_dir)
        stale = browser_pids(profile_dir, main_only=False)
        if stale:
            log.warning("%s: %d camoufox-bin processes already hold this profile; stopping them", spec.id,
                        len(stale))
            await kill_processes(stale)
        pin = load_pin(fingerprint_path, spec.id) if fingerprint_path.exists() else None
        if pin is not None:
            pin = uncovered(pin, fingerprint_path, spec.id)
        opts = self._options(spec, profile_dir=profile_dir, display=display, proxy=proxy, pin=pin,
                             xauthority=xauthority)
        if self.sound is not None:  # a stereo output that plays to nowhere, as a computer has one (node/sound.py)
            with contextlib.suppress(Exception):
                server = await self.sound.server()
                if server:
                    opts["env"]["PULSE_SERVER"] = server

        async def start() -> tuple[LaunchPlan, Any]:
            plan = await asyncio.to_thread(self.plan_launch, spec.id, opts, pin)
            return plan, await AsyncNewBrowser(pw, from_options=plan.options, persistent_context=True)

        capture_driver_stderr()  # the driver's stderr through the log scrubbers, not straight to the journal
        watch_profile(profile_dir, spec.id)  # and the browser's own output, with the lane's id
        pw = await async_playwright().start()
        try:
            plan, ctx = await asyncio.wait_for(start(), self.launch_timeout)
        except BaseException as e:
            await _stop_quietly(pw)
            await kill_processes(browser_pids(profile_dir, main_only=False), grace=1.0)
            forget_browser(None, profile_dir)
            if isinstance(e, (OpenajarError, asyncio.CancelledError)):
                raise
            if isinstance(e, TimeoutError):
                raise EngineError(f"{spec.id}: the browser did not start within {self.launch_timeout:.0f}s") from e
            raise EngineError(f"{spec.id}: the browser failed to start: {browser_error(e, spec.id)}") from e

        # The browser runs from here on: whatever happens next (a step fails, the open is cancelled),
        # it is closed before the error goes up. The lane has no session yet, so nobody else would.
        session: CamoufoxSession | None = None
        try:
            session = CamoufoxSession(pw, ctx, profile_dir, None, self.close_timeout,
                                      files=LaneFiles(profile_dir.parent / "files", self.files),
                                      dialog_timeout=self.dialog_timeout)
            await self._finish_launch(spec, session, plan, profile_dir=profile_dir,
                                      fingerprint_path=fingerprint_path, display=display,
                                      xauthority=xauthority, proxied=proxy is not None)
        except BaseException:
            if session is not None:
                await run_to_end(session.close())
            else:  # the session itself failed to build: stop what it would have closed
                await run_to_end(self._abandon_start(pw, profile_dir))
            raise
        return session

    @staticmethod
    async def _abandon_start(pw: Any, profile_dir: Path) -> None:
        await _stop_quietly(pw)
        await kill_processes(browser_pids(profile_dir, main_only=False), grace=1.0)
        forget_browser(None, profile_dir)

    async def _finish_launch(self, spec: LaneSpec, session: CamoufoxSession, plan: LaunchPlan, *,
                             profile_dir: Path, fingerprint_path: Path, display: str,
                             xauthority: str | None, proxied: bool) -> None:
        pid = await _wait_for_pid(profile_dir)
        session._pid = pid
        watch_browser(pid, spec.id)  # the browser's own output carries the lane's id in the log
        try:
            await asyncio.to_thread(self.settle_pin, spec.id, fingerprint_path, plan, pid)
        except (OpenajarError, asyncio.CancelledError):
            raise
        except Exception as e:
            raise EngineError(f"{spec.id}: could not pin the fingerprint: {browser_error(e, spec.id)}") from e
        session.pin_notes = plan.notes
        await self._place_window(spec.id, display, plan.config, xauthority=xauthority)
        keyboard = await xkeyboard.prepare(display, xauthority)
        if keyboard is not None:
            human.X_KEYBOARDS[session.context] = keyboard
        session.launch_options = plan.options
        session.guard = LaneGuard(spec.id, sites=spec.sites, strict=spec.egress_strict, limit=spec.sites_limit,
                                  trace=EgressTrace(profile_dir.parent / EGRESS_TRACE_NAME)
                                  ).attach(session.context, session.routes)
        await self._install_identity(spec.id, session, profile_dir=profile_dir, proxied=proxied)

    async def _place_window(self, lane_id: str, display: str, config: dict[str, Any], *,
                            xauthority: str | None = None) -> None:
        """Put the real window where the pin says (place_window). Never stops a launch."""
        position = window_position_of(config)
        if position is None or not sys.platform.startswith("linux"):
            return
        try:
            await asyncio.to_thread(place_window, display, position, xauthority=xauthority)  # logs a miss itself
        except Exception as e:  # noqa: BLE001 - a misplaced window is a finding, not a dead lane
            log.warning("%s: could not move the window to its pinned position %s: %s", lane_id, position,
                        _first_line(e))

    async def _install_identity(self, lane_id: str, session: CamoufoxSession, *, profile_dir: Path,
                                proxied: bool) -> None:
        """The Web Bot Auth route, when the lane has hosts to sign for. Signing is additive: a lane
        whose identity cannot load runs unsigned, and the reason goes in its events."""
        session.signer = None
        if self.identity is None:
            return
        try:
            signer = await asyncio.to_thread(self.identity.signer_for, lane_id, profile_dir=profile_dir,
                                             proxied=proxied,
                                             allow_private=getattr(self, "allow_private_network", False))
            if signer is not None:
                await signer.install(getattr(session, "routes", None) or session.context)
        except OpenajarError as e:
            log.error("%s: signing is off for this launch: %s", lane_id, e.message)
            session.pin_notes.append(("identity_error", {"error": e.message}))
            return
        except Exception as e:  # noqa: BLE001 - a broken identity must not stop the lane
            log.error("%s: signing is off for this launch: %s", lane_id, _first_line(e))
            session.pin_notes.append(("identity_error", {"error": _first_line(e)}))
            return
        if signer is not None:
            session.signer = signer
            session.pin_notes.append(("identity_signing", signer.summary()))

    async def sweep_orphans(self, root: Path) -> list[int]:
        """Kill camoufox-bin processes whose profile lives under root (left by a previous run)."""
        pids = browser_pids_under(root)
        if pids:
            log.warning("stopping %d orphan camoufox-bin processes under %s", len(pids), root)
            await kill_processes(pids)
        return pids


def pinned_locale(config: dict[str, Any]) -> list[str] | str | None:
    """The locale a pin was drawn with, as Camoufox takes it: its languages in order (locale:all), else its
    language and region, else None (the lane's own locale then)."""
    every = config.get("locale:all")
    if isinstance(every, str) and every.strip():
        tags = [t.strip() for t in every.split(",") if t.strip()]
        if tags and "-" in tags[0]:
            return tags
    lang, region = config.get("locale:language"), config.get("locale:region")
    if isinstance(lang, str) and lang and isinstance(region, str) and region:
        return f"{lang}-{region}"
    return None


def _exit_lookup_failed(e: BaseException) -> bool:
    """Camoufox's geoip could not read the exit through the proxy (camoufox.exceptions.InvalidIP)."""
    return type(e).__name__ == "InvalidIP" or str(e).startswith("Failed to get IP address")


def proxy_why(e: BaseException) -> str:
    """What a failed request through a proxy says of the proxy, in a few words, with no URL or credential."""
    parts, seen = [], set()
    cur: BaseException | None = e
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        parts.append(str(cur))
        cur = cur.__cause__ or cur.__context__
    text = " ".join(parts)
    tunnel = re.search(r"Tunnel connection failed: ([^'\")]+)", text)
    if tunnel:
        return f"it refused the connection onwards ({tunnel.group(1).strip()[:60]})"
    if re.search(r"\b407\b", text):
        return "it refused the credentials (407)"
    if re.search(r"timed? ?out|Timeout", text, re.IGNORECASE):
        return "it did not answer in time"
    if "Connection refused" in text:
        return "it refused the connection"
    if re.search(r"Name or service not known|nodename nor servname|getaddrinfo failed", text):
        return "its host name does not resolve"
    return _first_line(e)[:200]


async def _wait_for_pid(profile_dir: Path, timeout: float = 5.0) -> int | None:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        pids = browser_pids(profile_dir)
        if pids:
            return min(pids)
        if loop.time() > deadline or not Path("/proc").is_dir():
            return None
        await asyncio.sleep(0.1)


async def _stop_quietly(pw: Any) -> None:
    try:
        await asyncio.wait_for(pw.stop(), 10.0)
    except Exception as e:  # noqa: BLE001
        log.debug("playwright driver stop after a failed launch: %s", browser_error(e, "driver stop"))

