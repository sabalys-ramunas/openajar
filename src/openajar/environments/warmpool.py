"""The warm pool: machines booted ahead of an open, so an open that matches one skips the rent and the
boot. A mixin of EnvironmentManager.

How many (pool_target): `warm` in environments.toml when the owner set it (0: off). Else one where a machine
costs nothing (Docker, a machine of your own, not one handed over as a whole), and one on a provider that bills
by the hour (Hetzner, DigitalOcean, Morph) only once the owner said yes (`warm_paid`, asked at `openajar vm
setup` and `openajar environments setup` with the price an hour and a day): until then nothing bills before an
agent opens a machine. Whatever the count, the pool books at most `warm_daily_eur` a day (every hour a machine
waits is a started hour, as Hetzner bills it), inside the node's limits at once and its month's budget.

What is warmed: a VM rented from the image the newest open booted (a prepared machine's, or the base),
with the default size and location, up to SSH-ready, and its setup checked, the apt wrappers in place
and swap on. Nothing that belongs to a chat or a repository: no lane of an environment, no tunnel, no
token, no clone. Its lane is `env/warm-<hex>`, its time limit `warm_minutes` (on Hetzner, which bills
each started hour, it is deleted before its first hour ends).

When: a chat connects (session_hint, from openajar.mcp.http, for a grant that may open machines), and
after each open (after_ready), always within the node's limits: a warm machine counts against the
machines at once and books one hour against the month's budget. It yields to any open: a full node
deletes a warm machine that does not match before it rents (make_room), and opens do not count warm
machines as taken (Sizing.machines).

Claim (claim_warm, in BringUp._rent): a ready warm machine with the open's image, server type and
location becomes the environment's. The environment's record names the machine first, then the VM's
record takes the environment's lane, purpose, creator and time limit, then the terminal lane moves. A
crash between the steps leaves the VM recorded and live, so either the environment's failed bring-up
deletes it or the VM reaper does at its time limit (warm_minutes): nothing bills for ever.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import secrets
import time
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from openajar.core import clock
from openajar.core.errors import OpenajarError
from openajar.environments import machine
from openajar.environments.models import WORKSPACE, Environment

log = logging.getLogger("openajar.environments")

WARM_PREFIX = "warm-"
HINT_EVERY_S = 30.0   # session hints closer together than this are one
DEFAULT_WARM = 1      # warm machines when the owner set no count (a free provider, or a yes to a paid one)
TARGET_TTL_S = 300.0  # pool_target's answer (it plans a machine for the price) is kept this long
DROP_WAIT_S = 20.0    # the node's shutdown waits this long for each warm machine's delete


def is_warm(rec: Any) -> bool:
    return str(getattr(rec, "lane_id", "")).startswith(f"{WORKSPACE}/{WARM_PREFIX}")


def is_side(rec: Any) -> bool:
    """A machine of the node's own (warm, or a prepared machine's build), not of an environment."""
    from openajar.environments.prepbuild import BUILD_PREFIX

    return is_warm(rec) or str(getattr(rec, "lane_id", "")).startswith(f"{WORKSPACE}/{BUILD_PREFIX}")


class WarmPool:
    """For EnvironmentManager: its settings, store, clock, _get, vms(), envs(), machines(), count_cap(),
    booked_eur(), prepared_store(), _image() and _wait_setup()."""

    def _pool_lock(self) -> asyncio.Lock:
        """Held by a claim and by a drop (short), never while a warm machine is rented."""
        return self.__dict__.setdefault("_warm_lock", asyncio.Lock())

    def _fill_lock(self) -> asyncio.Lock:
        """One fill at a time."""
        return self.__dict__.setdefault("_warm_fill_lock", asyncio.Lock())

    def _pool_tasks(self) -> set[asyncio.Task]:
        return self.__dict__.setdefault("_warm_tasks", set())

    def _pool_settings(self) -> Any:
        """The settings, with `warm` and `warm_minutes` read again when environments.toml changed, so
        `openajar environments allow --warm N` takes effect on a running node."""
        from openajar.environments.models import SETTINGS_FILE, load_settings

        try:
            stamp = (self.home / SETTINGS_FILE).stat().st_mtime_ns
        except OSError:
            return self.settings
        if self.__dict__.get("_pool_stamp") != stamp:
            self.__dict__["_pool_stamp"] = stamp
            self.__dict__.pop("_pool_target", None)
            with contextlib.suppress(Exception):  # a file agentosd would not start with: keep what it has
                fresh = load_settings(self.home)
                for key in ("warm", "warm_minutes", "warm_paid", "warm_daily_eur"):
                    setattr(self.settings, key, getattr(fresh, key))
        return self.settings

    async def pool_target(self) -> dict:
        """How many warm machines the pool keeps now, and why: {target, why, price_hourly_eur, free}. The
        price is what the pool would rent (the default size), asked of the provider (kept TARGET_TTL_S)."""
        s = self._pool_settings()
        if s.warm is not None:  # the owner's own count: no price to ask
            return {"target": s.warm, "why": f"warm = {s.warm} in environments.toml", "price_hourly_eur": None,
                    "free": None}
        cached = self.__dict__.get("_pool_target")
        if cached is not None and time.monotonic() - cached[0] < TARGET_TTL_S and cached[2] == s.warm_paid:
            return cached[1]
        plan = None
        with contextlib.suppress(Exception):  # no provider, or it does not answer: nothing that bills is warmed
            plan = await self._pool_plan()
        price = plan.get("price_hourly_eur") if plan else None
        free = price is not None and float(price) <= 0
        whole = getattr(self.vms().provider(), "whole", None) if plan else None
        if callable(whole) and whole(plan["location"]):
            free = False  # a machine handed over as a whole is one environment's at a time: no warm one by default
        if plan is None:
            out = {"target": 0, "why": "no machine can be planned now (is the provider set up?)"}
        elif free:
            out = {"target": DEFAULT_WARM, "why": "machines cost nothing here: one is kept warm by default"}
        elif s.warm_paid:
            out = {"target": DEFAULT_WARM, "why": "the owner said yes to one warm machine"}
        else:
            out = {"target": 0, "why": "this provider bills by the hour, and the owner has not said yes to a warm "
                                       "machine (`openajar environments setup` asks)"}
        out.update(price_hourly_eur=price, free=free)
        self.__dict__["_pool_target"] = (time.monotonic(), out, s.warm_paid)
        return out

    def pool_day_eur(self, now: datetime | None = None) -> float:
        """What the warm pool booked today (since midnight here): every machine it rented today, each hour
        it waited counted as a started hour (a live one to its time limit; one an open took, up to that open)."""
        now = now or self._clock()
        start = now.astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
        total = 0.0
        with contextlib.suppress(OpenajarError):
            vms = self.vms()
            claimed = {e.vm_id: e.created_at for e in self.store.recent(1000)
                       if e.warm_claimed and e.vm_id and e.created_at >= start}
            for r in vms.store.since(start):
                if r.price_hourly_eur is None or (not is_warm(r) and r.id not in claimed):
                    continue
                end = claimed.get(r.id) or (r.expires_at if r.live else (r.deleted_at or now))
                hours = max(1, math.ceil(max(0.0, (end - r.created_at).total_seconds()) / 3600))
                total += hours * r.price_hourly_eur
        return round(total, 4)

    def side_tasks(self) -> list[asyncio.Task]:
        """The pool's and the builds' tasks, for the manager's shutdown."""
        builds = self.__dict__.get("_prepared_builds") or {}
        return [*self._pool_tasks(), *builds.values()]

    def warm_vms(self) -> list[Any]:
        """The warm machines alive now, oldest first."""
        with contextlib.suppress(OpenajarError):
            return sorted((r for r in self.vms().store.live() if is_warm(r)), key=lambda r: r.created_at)
        return []

    def side_booked_eur(self, now: datetime) -> float:
        """This month's warm machines and builds, each live one booked to its time limit: they count
        against the month's budget like an environment does."""
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        total = 0.0
        with contextlib.suppress(OpenajarError):
            for r in self.vms().store.since(start):
                if not is_side(r):
                    continue
                spent = r.cost_eur(now) or 0.0
                if r.live and r.price_hourly_eur is not None:
                    hours = max(1, -(-int(max(0.0, (r.expires_at - r.created_at).total_seconds())) // 3600))
                    spent = max(spent, hours * r.price_hourly_eur)
                total += spent
        return round(total, 4)

    # ================================================================ filling
    def session_hint(self, token: str | None) -> None:
        """A chat connected (a new MCP session): fill the pool when it is on and the token may open machines.
        Cheap and never raises: the work runs in the background."""
        try:
            if self._pool_settings().warm == 0 or self._known_off():
                return
            now = time.monotonic()  # a client with no session id looks new on every call: at most one hint a while
            if now - self.__dict__.get("_hinted", -HINT_EVERY_S) < HINT_EVERY_S or not self._may_open(token):
                return
            self.__dict__["_hinted"] = now
            self.pool_refill_soon()
        except Exception:
            log.debug("warm pool: the session hint failed", exc_info=True)

    def _may_open(self, token: str | None) -> bool:
        policy = self._get("policy")
        if policy is None:
            return True  # no policy on this node: every caller is the owner
        from openajar.core.models import Effect

        try:
            _, grant = policy.resolve(token)
            return bool(grant.effect_allowed(Effect.VM))
        except Exception:  # noqa: BLE001 - a token that does not resolve opens nothing
            return False

    def _known_off(self) -> bool:
        """pool_target said 0 a moment ago (a provider that bills and no yes): no task to start for it."""
        s, cached = self.settings, self.__dict__.get("_pool_target")
        return (s.warm is None and cached is not None and time.monotonic() - cached[0] < TARGET_TTL_S
                and cached[2] == s.warm_paid and cached[1]["target"] <= 0)

    def pool_refill_soon(self) -> None:
        if self._pool_settings().warm == 0 or self._known_off():
            return
        if any(not t.done() for t in self._pool_tasks()):
            return
        task = asyncio.create_task(self.fill_pool(), name="environments-warm-fill")
        self._pool_tasks().add(task)
        task.add_done_callback(self._pool_tasks().discard)

    async def _warm_image(self) -> str:
        """The image the newest open booted, unless it was a prepared machine's that is gone since (a newer
        build replaced it): then the base image."""
        base = await self._image()
        last = self.prepared_store().last_image()
        ready = {r.image for r in self.prepared_store().all() if r.state == "ready" and r.image}
        if last is None or (last not in ready and last not in (base, machine.BASE_IMAGE, machine.SNAPSHOT_IMAGE)):
            return base
        return last

    async def fill_pool(self) -> list[str]:
        """Rent warm machines up to `warm`, within the limits. The VM ids made. A warm machine of another
        image than the newest open's is replaced."""
        made: list[str] = []
        async with self._fill_lock():
            want = (await self.pool_target())["target"]
            if want <= 0:
                return made
            image = await self._warm_image()
            for r in self.warm_vms():
                if r.image != image:
                    await self._drop_warm(r, "the newest open used another image")
            while len(self.warm_vms()) < want:
                vm_id = await self._rent_warm(image)
                if vm_id is None:
                    break
                made.append(vm_id)
        return made

    async def _rent_warm(self, image: str) -> str | None:
        vms = self.vms()
        lane = f"{WORKSPACE}/{WARM_PREFIX}{secrets.token_hex(5)}"
        try:
            profile, custom = self._size(None)
            plan = await vms.plan(lane, profile=profile, size=custom, ttl_minutes=self.settings.warm_minutes,
                                  image=image)
        except OpenajarError as e:
            log.info("warm pool: no plan: %s", e.message)
            return None
        why = self._room_for(plan, minutes=self.settings.warm_minutes) or self._over_day(plan)
        if why is not None:
            log.info("warm pool: no warm machine now: %s", why)
            return None
        cloud = machine.cloud_config() if image == machine.BASE_IMAGE else ""
        try:
            rec = await vms.create(lane, plan=plan, purpose="warm machine for the next open", created_by="owner",
                                   wait_s=0, cloud_config=cloud)
        except OpenajarError as e:
            log.info("warm pool: the rent was refused: %s", e.message)
            return None
        log.info("warm pool: %s warming (%s, %s)", rec.id, rec.server_type, image)
        task = asyncio.create_task(self._prework(rec.id, lane), name=f"environments-warm-{rec.id}")
        self._pool_tasks().add(task)
        task.add_done_callback(self._pool_tasks().discard)
        return rec.id

    def _over_day(self, plan: dict) -> str | None:
        """Why one more warm machine of `plan` would pass the day's cap (warm_daily_eur), else None."""
        cap, price = self.settings.warm_daily_eur, plan.get("price_hourly_eur")
        if cap is None or not price:
            return None
        cost, today = price * math.ceil(self.settings.warm_minutes / 60), self.pool_day_eur()
        if today + cost > cap + 1e-9:
            return (f"EUR {cost:.4f} more would pass the warm pool's EUR {cap:.2f} a day (EUR {today:.4f} booked "
                    "today; warm_daily_eur in environments.toml)")
        return None

    async def _prework(self, vm_id: str, lane: str) -> None:
        """Up to SSH-ready, then what any environment's bring-up does first and no chat owns: the setup
        check, the apt wrappers, swap. Stops when it was claimed meanwhile (its lane moved)."""
        vms, envs = self.vms(), self.envs()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + vms.settings.boot_timeout_s + 30
        while loop.time() < deadline:
            r = vms.store.get(vm_id)
            if not r.live or r.lane_id != lane:
                return
            if r.state == "ready":
                break
            await asyncio.sleep(1.0)
        else:
            return
        with contextlib.suppress(Exception):
            tools = await self._wait_setup(SimpleNamespace(terminal_lane=lane, id=vm_id))  # type: ignore[arg-type]
            await envs.exec(lane, machine.apt_ready(), timeout_s=machine.APT_READY_S)
            swap = await envs.exec(lane, machine.SWAP_ON, timeout_s=machine.SWAP_ON_S)
            if vms.store.get(vm_id).lane_id == lane:  # not claimed meanwhile: an open may skip what ran here
                self._prepped()[vm_id] = {"tools": tools, "swap": machine.swap_words(swap.stdout or "")}
            log.info("warm pool: %s ready for an open", vm_id)
            if self.settings.browser == "vm":  # after: an open that takes it meanwhile does not wait for this
                await self._warm_browser(vm_id, lane)

    def _prepped(self) -> dict[str, dict]:
        """Warm machines whose prework ran to its end: {vm id: {tools, swap}}, what the setup check and swap
        said. The bring-up of an open that claims one skips those steps (warm_prework)."""
        return self.__dict__.setdefault("_warm_prepped", {})

    def warm_prework(self, env: Environment) -> dict | None:
        """What the prework of the warm machine `env` claimed already did, else None (a cold machine, or a
        warm one claimed before its prework ended: the bring-up does all of it)."""
        return self._prepped().pop(env.vm_id or "", None) if env.warm_claimed else None

    async def _warm_browser(self, vm_id: str, lane: str) -> None:
        """The environment's browser runs on the machine (browser = "vm"): its stack and the desktop's are made
        sure of here, then the screen and the browser a new environment's first launch would start run already
        (openajar.environments.vmahead), which that launch adopts; when they cannot, the browser's files are read
        once (vmbrowser_ctl's warm action), so it starts from a warm disk. Measured on Hetzner (M0): after a warm
        open the first browser_navigate waited 24 to 26 s, where a cold open's waited 10 s. Never raises."""
        from openajar.environments import vmahead

        vb = self.vm_browsers()
        ns = SimpleNamespace(id=vm_id, terminal_lane=lane, created_at=self._clock(), title="")
        try:
            await vb._ensure_browser(ns)
            if vb.wants_desktop():
                await vb.ensure_desktop(ns)
            try:
                if await vmahead.start(vb, vm_id, lane):
                    log.info("warm pool: %s runs the browser a new environment starts with", vm_id)
                    return
            except Exception as e:  # noqa: BLE001 - its files are read instead
                log.info("warm pool: %s: no browser ahead (%s)", vm_id, getattr(e, "message", e))
            out = await vb.ctl(ns, "warm", timeout_s=240)
            log.info("warm pool: %s read its browser's files (%s MB in %.1f s)", vm_id,
                     round((out.get("bytes") or 0) / 1e6), float(out.get("seconds") or 0))
        except Exception as e:  # noqa: BLE001 - the open starts the browser as on a cold machine
            log.info("warm pool: %s: the browser was not warmed (%s)", vm_id, getattr(e, "message", e))
        finally:
            vb.builds.pop(vm_id, None)
            vb.camoufox.pop(vm_id, None)

    async def _drop_warm(self, rec: Any, why: str) -> None:
        async with self._pool_lock():
            await self._drop_warm_now(rec, why)

    async def _drop_warm_now(self, rec: Any, why: str) -> None:
        """Delete it, unless an open claimed it meanwhile (under the pool lock)."""
        with contextlib.suppress(Exception):
            fresh = self.vms().store.get(rec.id)
            if not fresh.live or not is_warm(fresh):
                return
            self._prepped().pop(rec.id, None)
            if getattr(self, "_vm_browsers", None) is not None:
                from openajar.environments import vmahead

                vmahead.forget(self._vm_browsers, rec.id)
            await self.vms().destroy(rec.id, reason=f"warm machine: {why}")
            log.info("warm pool: %s deleted: %s", rec.id, why)

    async def pool_drop_all(self, why: str = "the node stopped") -> list[str]:
        """Delete every warm machine (the node's shutdown): one is of use only while this node runs, and one on
        Docker or a machine of yours would hold its memory after openajar stopped (on a provider that bills, its
        started hour is booked either way). Each delete is bounded (DROP_WAIT_S): one that does not go in time is
        the next start's reaper's (pool_reap). The VM ids deleted."""
        gone: list[str] = []
        for r in self.warm_vms():
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self._drop_warm(r, why), DROP_WAIT_S)
                gone.append(r.id)
        return gone

    # ================================================================ claiming
    async def claim_warm(self, env: Environment, plan: dict) -> Any | None:
        """A ready warm machine for this open's plan (same image, server type, location and network: a warm
        machine is made with the full network, so a limited or closed open never takes one), bound to the
        environment; None when there is none."""
        async with self._pool_lock():
            vms = self.vms()
            fits = [r for r in self.warm_vms() if r.state == "ready" and r.image == plan["image"]
                    and r.server_type == plan["server_type"] and r.location == plan["location"]
                    and r.network == plan.get("network", "full")]
            found = next((r for r in fits if r.id in self._prepped()), fits[0] if fits else None)  # its prework done first
            if found is None:
                return None
            old = found.lane_id

            def bound(e: Environment) -> None:  # the environment names it first: a crash after this deletes it
                e.vm_id, e.warm_claimed = found.id, True
                if found.price_hourly_eur is not None:
                    e.price_hourly_eur = found.price_hourly_eur
                e.machine.server_type, e.machine.location = found.server_type, found.location

            self.store.update(env.id, bound)
            rec = vms.store.get(found.id)
            rec.lane_id, rec.environment, rec.created_by = env.terminal_lane, env.id, env.grant_id
            rec.purpose = f"environment {env.id}: {env.title}"[:300]
            rec.expires_at, rec.kept = env.expires_at, env.keep == "live"
            vms.store.put(rec)
            envs = self.envs()
            with contextlib.suppress(Exception):
                if envs.has(old):
                    await envs.remove(old, vm_ok=True)
            if not envs.has(env.terminal_lane):
                envs.create_remote(env.terminal_lane, vms.remote(rec))
            task = asyncio.create_task(self._relabel(rec), name=f"environments-warm-relabel-{rec.id}")
            self._pool_tasks().add(task)  # an API call on Hetzner: the open does not wait for it
            task.add_done_callback(self._pool_tasks().discard)
            log.info("environment %s: claimed warm machine %s (warm for %.0f s)", env.id, rec.id,
                     (self._clock() - rec.created_at).total_seconds())
            return rec

    async def _relabel(self, rec: Any) -> None:
        """The provider's labels follow (agentos-lane), where it can change them (Hetzner; not docker).
        The reaper's reconcile reads only agentos-vm, so a provider that cannot is fine."""
        prov = self.vms().provider()
        relabel = getattr(prov, "update_labels", None)
        labels_of = getattr(self.vms(), "_labels", None)
        if not callable(relabel) or not callable(labels_of) or not rec.provider_id:
            return
        with contextlib.suppress(Exception):
            await relabel(rec.provider_id, labels_of(rec.id, rec.lane_id))

    async def make_room(self) -> None:
        """Before an open rents: when the node runs as many VMs as it may and a warm machine holds a slot,
        that warm machine goes first (an open always wins over the pool)."""
        vms = self.vms()
        async with self._pool_lock():
            warm = self.warm_vms()
            if warm and len(vms.store.live()) >= vms.max_live:
                await self._drop_warm_now(warm[0], "its slot went to an open")

    # ================================================================ the reaper
    async def pool_reap(self, now: datetime | None = None) -> list[str]:
        """Warm machines past warm_minutes or past the `warm` count go; the ones kept are touched, so the
        VM reaper's idle rule leaves them to their time limit. The VM ids deleted."""
        now = now or self._clock()
        gone: list[str] = []
        warm = self.warm_vms()
        keep = max(0, (await self.pool_target())["target"]) if warm else 0
        for i, r in enumerate(reversed(warm)):  # newest first: the oldest go when there are too many
            old = (now - r.created_at).total_seconds() >= self.settings.warm_minutes * 60
            if old or i >= keep:
                await self._drop_warm(r, "unclaimed for warm_minutes" if old else "more than warm in the pool")
                gone.append(r.id)
                continue
            touch = getattr(getattr(self._get("envs"), "store", None), "touch", None)
            if callable(touch):
                with contextlib.suppress(Exception):
                    touch(r.lane_id, now)
        return gone

    def pool_view(self) -> dict:
        """The pool for report(), environment() and the CLI."""
        self._pool_settings()
        now = self._clock()
        rows = []
        for r in self.warm_vms():
            rows.append({"vm": r.id, "state": r.state, "since": clock.iso_or_none(r.created_at, z=True),
                         "image": r.image, "server_type": r.server_type, "location": r.location,
                         "cost_eur": r.cost_eur(now), "price_hourly_eur": r.price_hourly_eur})
        cached = self.__dict__.get("_pool_target")
        target = cached[1] if cached is not None and self.settings.warm is None else {}
        count = self.settings.warm if self.settings.warm is not None else target.get("target", 0)
        why = f"warm = {count} in environments.toml" if self.settings.warm is not None else target.get("why")
        return {"warm": len(rows), "target": count, "minutes": self.settings.warm_minutes, "machines": rows,
                "why": why, "today_eur": self.pool_day_eur(now), "daily_cap_eur": self.settings.warm_daily_eur}
