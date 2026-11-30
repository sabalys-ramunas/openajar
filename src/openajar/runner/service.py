"""Composition: build(runtime) creates the runner, flows, recorder and scheduler.

Registers five runtime services:
  runner    RunnerService   (durable runs; `.scheduler` holds schedules and triggers, `.health`
                             the connector operations' health)
  flows     FlowService     (saved flow versions; `.recorder` turns actions into drafts)
  surfaces  SurfaceService  (AUD-01 surfaces: who connector runs act as, and on which lane)
  workflows WorkflowService (a trigger, then steps: docs/WORKFLOWS.md; `.sends`, `.mail`)
  repairs   RepairService   (rescued runs' fixes kept as patches: docs/design/rescue.md 5)

Every finished connector run updates its operation's health on its surface and labels its
grant family with the taint its output carries (openajar.runner.connectors.health, .taint).

The daemon calls `await runner.start()` after the lanes are up and `await runner.stop()`
before closing them. The driver comes from `driver_factory=` or, lazily, the runtime
service "flow_driver" (a DriverFactory, see openajar.core.driver).
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from openajar.core.config import home_from_env
from openajar.core.driver import DriverFactory
from openajar.policy.scrub import runtime_scrub
from openajar.runner.connectors.health import ConnectorHealth
from openajar.runner.connectors.surfaces import SurfaceService
from openajar.runner.connectors.taint import record_run
from openajar.runner.flows import FlowService
from openajar.runner.recorder import Recorder
from openajar.runner.rescue import repairs
from openajar.runner.runner import RunnerService
from openajar.runner.schedules import Scheduler
from openajar.runner.siteapis import service as siteapis
from openajar.runner.store import RunnerStore
from openajar.runner.util import Clock
from openajar.runner.workflows import service as workflows

DB_NAME = "runner.db"


def build(runtime: Any, *, home: Path | None = None, driver_factory: DriverFactory | None = None,
          clock: Clock | None = None, rng: random.Random | None = None, register: bool = True,
          **options: Any) -> RunnerService:
    cfg = runtime.get("config") if runtime is not None else None
    options_sites = options.pop("sites", None)  # the site table for surfaces (tests: a fake site)
    options_transport = options.pop("mail_transport", None)  # how mail travels (tests: a fake)
    home = Path(home or (cfg.home if cfg is not None else home_from_env()))
    clock = clock or Clock()
    store = RunnerStore(home / DB_NAME)
    flows = FlowService(store, clock)
    flows.vault_scrub = runtime_scrub(runtime) if runtime is not None else None
    flows.file_digest = _inbox_digest(runtime)
    flows.recorder = Recorder(store, clock)
    if runtime is not None:  # "Ask me first" lives in the policy (openajar.policy.ask_first)
        flows.ask_first_source = lambda: runtime.get("ask_first")
    if "max_concurrent" not in options and cfg is not None:
        # leave one warm slot free for interactive agent work
        options["max_concurrent"] = max(1, min(2, cfg.max_warm_lanes - 1))
    if cfg is not None and "rescue_default" not in options:  # the node's default; a bare runner has rescue off
        options.update(rescue_default=cfg.rescue_default, rescue_scheduled=cfg.rescue_scheduled,
                       rescue_timeout_s=cfg.rescue_minutes * 60.0, rescue_pay=cfg.rescue_pay,
                       rescue_intent=cfg.rescue_intent)
    runner = RunnerService(store, flows, runtime=runtime, driver_factory=driver_factory, clock=clock, rng=rng,
                           shots_dir=home / "runner" / "shots", ref_base=home, **options)
    runner.scheduler = Scheduler(store, runner, flows, runtime=runtime, clock=clock)
    runner.surfaces = SurfaceService(store, flows, clock=clock, runtime=runtime, sites=options_sites)
    runner.health = ConnectorHealth(store, clock=clock, notify=runner._notify, current=lambda fid: _head(flows, fid))
    runner.on_finished.append(runner.health.record)
    runner.on_finished.append(lambda run: record_run(runtime, run))
    workflows.build(runner, runtime if register else None, transport=options_transport)
    siteapis.build(runner, runtime if register else None, sites=options_sites)
    repairs.build(runner, runtime, register=register)  # rescued runs' fixes (docs/design/rescue.md 5)
    if register and runtime is not None:
        runtime.register("flows", flows)
        runtime.register("runner", runner)
        runtime.register("surfaces", runner.surfaces)
    return runner


def _head(flows: FlowService, flow_id: str) -> str | None:
    fv = flows.store.get_flow(flow_id)
    return fv.version if fv is not None else None


def _inbox_digest(runtime: Any):
    """(lane, file ref) -> "sha256:<hex>" of the inbox file an upload step would send (the same lookup
    the flow driver makes), for the approval to bind the file's bytes."""
    import hashlib

    def digest(lane: str, ref: str) -> str | None:
        from openajar.node.flow_driver import inbox_dir, resolve_inbox_file

        files = runtime.get("files") if runtime is not None else None
        path = resolve_inbox_file(inbox_dir(runtime, lane), ref, files=files, lane_id=lane)
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return "sha256:" + h.hexdigest()

    return digest
