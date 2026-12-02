"""A VM's boot, from the provider's server to SSH-ready. A mixin of VmManager.

The wait probes SSH every BOOT_POLL_S (a booting machine refuses at once, so a second's probe notices it
soon) and asks the provider every SERVER_CHECK_S whether the server still exists and runs. A server the
provider no longer has (a 404), or one it says stopped, ends the wait at once instead of after the whole
boot_timeout_s: on Hetzner a server once vanished on the provider's side while it booted, and an open waited
5 minutes for it (audit U2-11).

Such a server is replaced once: a new one is rented for the same record (its own fallbacks when the
provider has no room), and the boot waits for that one. Only a machine created here is replaced (create()
passes its cloud-config): a paused machine's resume or a boot the reaper picks up again after a restart
never is, since a new server would not hold what that one held. A stopped server that still exists is
deleted first, by the id the provider just read back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from openajar.core.errors import OpenajarError
from openajar.vms.models import VmError, VmRecord
from openajar.vms.provider import boot_error_words, server_state

log = logging.getLogger("openajar.vms")

BOOT_POLL_S = 1.0         # between SSH probes while a VM boots (a refused one fails at once)
SERVER_CHECK_S = 15.0     # between asking the provider whether a booting server still exists and runs
# what a provider says of a server that will not boot any more (Hetzner, DigitalOcean, Morph, Docker)
GONE_STATUSES = frozenset({"off", "stopping", "deleting", "deleted", "error", "exited", "dead", "removing"})


class ServerGone(VmError):
    """The provider has no such server any more, or says it stopped, while it booted."""


class Booting:
    """For VmManager: its store, settings, provider(), _probe, _remote(), _make_server(), _envs(), _delete(),
    _publish() and _clock()."""

    async def wait_booted(self, vm_id: str, timeout_s: float) -> bool:
        """Wait up to timeout_s for the boot of `vm_id` (its SSH probe) to end, so a caller that waits
        for the VM wakes the moment it is ready instead of at its next poll. False when no boot of it
        runs (nothing was waited for)."""
        task = self._boots.get(vm_id)
        if task is None or task.done():
            return False
        await asyncio.wait({task}, timeout=timeout_s)
        return True

    async def _ssh_up(self, vm_id: str, deadline: float) -> VmRecord | None:
        """Until SSH answers on the record's server: the record then, or None when it stopped booting
        (destroyed meanwhile). ServerGone at once when the provider has no such server or says it stopped;
        VmError at the deadline."""
        loop = asyncio.get_running_loop()
        prov = self.provider()
        last, asked = "", None
        while loop.time() < deadline:
            rec = self.store.get(vm_id)
            if rec.state != "booting":
                return None
            if not rec.host or asked is None or loop.time() - asked >= SERVER_CHECK_S:
                asked = loop.time()
                s: Any = False
                with contextlib.suppress(OpenajarError):  # an API that does not answer: the probe goes on
                    s = await prov.get_server(rec.provider_id or "")
                if s is None:
                    raise ServerGone("the provider has no such server any more")
                if s and str(s.status or "") in GONE_STATUSES:
                    raise ServerGone(f"the provider says the server is {s.status}")
                if s and s.ipv4 and not rec.host:
                    rec.host, rec.port, rec.via = s.ipv4, s.ssh_port, getattr(s, "via", None)
                    self.store.put(rec)
            if rec.host:
                ok, last = await self._probe(self._remote(rec), timeout_s=15)
                if ok:
                    return rec
            await asyncio.sleep(BOOT_POLL_S)
        raise VmError(f"SSH did not answer within {self.settings.boot_timeout_s} s ({last or 'no answer'})")

    async def _rent_again(self, vm_id: str, why: ServerGone, cloud_config: str) -> None:
        """A new server for this record in place of one that went while it booted (the old one deleted
        first when the provider still has it, stopped)."""
        rec = self.store.get(vm_id)
        prov = self.provider()
        log.warning("VM %s: %s while it booted (server %s); renting another", vm_id, why.message, rec.provider_id)
        s = None
        with contextlib.suppress(OpenajarError):
            s = await prov.get_server(rec.provider_id or "")
        if s is not None:
            await prov.delete_server(s.id)
        rec.provider_id, rec.host, rec.replaced = None, None, rec.replaced + 1
        self.store.put(rec)
        await self._make_server(rec, cloud_config)

    async def _boot(self, vm_id: str, cloud_config: str | None = None) -> None:
        """Wait for SSH, then make the lane and mark the VM ready. `cloud_config`: the one it was created
        with, so a server that went while it booted is replaced once (None: never replaced)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.settings.boot_timeout_s
        prov = self.provider()
        try:
            while True:
                try:
                    rec = await self._ssh_up(vm_id, deadline)
                    break
                except ServerGone as e:
                    if cloud_config is None or self.store.get(vm_id).replaced:
                        raise
                    await self._rent_again(vm_id, e, cloud_config)
                    deadline = loop.time() + self.settings.boot_timeout_s
            if rec is None:
                return  # destroyed while booting
            rec = self.store.get(vm_id)
            if rec.state != "booting":
                return
            self._envs().create_remote(rec.lane_id, self._remote(rec))
            rec.state, rec.ready_at = "ready", self._clock()
            self.store.put(rec)
            self._publish(rec, "ready")
            log.info("VM %s ready for lane %s at %s", rec.id, rec.lane_id, rec.host)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            rec = self.store.get(vm_id)
            rec.error = f"{boot_error_words(e)}; {await server_state(prov, rec.provider_id)}"
            self.store.put(rec)
            log.warning("VM %s failed to boot: %s", vm_id, rec.error)
            await self._delete(rec, "failed to boot", final_state="failed")
