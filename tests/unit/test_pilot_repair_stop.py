"""The unattended rescuer against the real rescue stop (runner/rescue): a flow run in mode `pilot` waits
at a renamed button, the pilot's loop answers with a scripted model through the real run_rescue, and
the run goes on. Only the model and the child grant are stand-ins: the tools are the runner's own."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from rescue_support import ctx_for, harness, owner_flow, read_flow
from testkit.pilot import ScriptedRepairModel

from openajar.core.models import RunStatus
from openajar.pilot.repair_port import RunnerPort, register
from openajar.pilot.rescuer import PilotRescuer
from openajar.runner.fakes import FakeNotifier
from openajar.runner.rescue.tools import run_rescue

TOPIC = {"topic": "autumn"}


class RunnerTools:
    """The pilot's tools on the harness: run_rescue is the real one, under an agent's context."""

    def __init__(self, h: Any):
        self.h = h
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def look(self) -> None:
        return None

    async def call(self, name: str, /, **arguments: Any) -> Any:
        self.calls.append((name, arguments))
        if name == "run_rescue":
            return await run_rescue(ctx_for(self.h), **arguments)
        return {"ok": True}


class Service:
    def __init__(self, h: Any, brain: str | None = "haiku"):
        self.brain = brain
        self.settings = SimpleNamespace(repair_usd=0.05, repair_turns=6, repair_wall_s=300.0)
        self.runtime = h.runtime
        self.revoked: list[str] = []

    def brain_for(self, job: str) -> str | None:
        return self.brain

    def worker_stop(self, lane: str) -> None:
        return None

    def check_day(self) -> None:
        return None

    def check_lane(self, lane: str) -> None:
        return None

    def _revoke(self, grant_id: str) -> None:
        self.revoked.append(grant_id)

    def _redact(self) -> Any:
        return lambda value: value


async def waiting(h: Any, fv: Any, params: dict[str, Any] | None = None) -> tuple[Any, dict[str, Any]]:
    run = await h.run(fv.id, params or TOPIC)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    return run, h.runner.rescue_brief(run)


def rescuer(h: Any, model: ScriptedRepairModel, *, brain: str | None = "haiku") -> tuple[PilotRescuer, RunnerTools]:
    tools = RunnerTools(h)
    out = PilotRescuer(Service(h, brain), RunnerPort(h.runner), now=h.runner.clock.now)
    out._open = lambda run, name, limits: (SimpleNamespace(grant_id="g_child"), tools, model)  # type: ignore[method-assign, assignment, return-value]
    return out, tools


def quiet_hook(h: Any) -> None:
    """A registered hook, so the stop does not send its own notification; the test calls the rescuer."""
    assert register(h.runner, lambda run, brief: None)


async def test_a_renamed_button_is_rescued_by_the_pilot_and_the_run_goes_on_with_its_cost(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, brief = await waiting(h, fv)
    assert brief["rescuer"] == "pilot"
    index = next(i for i, c in enumerate(brief["candidates"]) if "Show more" in c["text"])  # A6: by its index
    model = ScriptedRepairModel({"fix": "relocate", "candidate": index}, usd=0.004, tokens=900)
    pilot, _ = rescuer(h, model)
    out = await pilot(h.runner.get(run.id), brief)
    assert out["outcome"] == "fixed" and len(model.prompts) == 1
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status in (RunStatus.SUCCEEDED_VERIFIED, RunStatus.SUCCEEDED_UNVERIFIED), (done.status, done.error)
    assert done.cost["usd"] == 0.004 and done.cost["tokens"] == 900
    assert done.rescue["by"] == {"kind": "pilot", "id": "haiku", "cost_usd": 0.004, "tokens": 900, "turns": 1}
    assert run.id not in model.prompts[0]


async def test_a_give_up_ends_the_run_with_its_original_error_and_one_notification(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    notifier = FakeNotifier()
    h.runtime.register("notifier", notifier)
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    for params in (TOPIC, {"topic": "winter"}):
        run, brief = await waiting(h, fv, params)
        pilot, _ = rescuer(h, ScriptedRepairModel({"fix": "give_up", "reason": "A sign-in page"}))
        assert (await pilot(h.runner.get(run.id), brief))["outcome"] == "gave_up"
        await h.runner.run_until_idle()
        ended = h.runner.get(run.id)
        assert ended.status == RunStatus.FAILED and ended.error["rescue_gave_up"] is True
        assert ended.error["code"] == "element_not_found" and "A sign-in page" in ended.error["rescue_reason"]
    await h.runner.run_until_idle()
    await asyncio.sleep(0)  # the notifier runs as a task
    sent = [n for n in notifier.sent if (n.get("data") or {}).get("kind") == "rescue_gave_up"]
    assert len(sent) == 1 and "ended with its original error" in sent[0]["body"]


async def test_with_no_brain_the_run_waits_for_a_caller_and_the_owner_hears_once(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    notifier = FakeNotifier()
    h.runtime.register("notifier", notifier)
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, brief = await waiting(h, fv)
    model = ScriptedRepairModel({"fix": "remove"})
    pilot, tools = rescuer(h, model, brain=None)
    out = await pilot(h.runner.get(run.id), brief)
    assert out["untried"] is True and model.prompts == [] and tools.calls == []
    assert h.runner.get(run.id).status == RunStatus.WAITING_RESCUE
    await asyncio.sleep(0)  # the notifier runs as a task
    assert [n["data"]["kind"] for n in notifier.sent] == ["rescue_gave_up"]


async def test_a_pilot_rescues_repair_record_carries_what_the_model_cost(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, brief = await waiting(h, fv)
    index = next(i for i, c in enumerate(brief["candidates"]) if "Show more" in c["text"])  # A6: by its index
    pilot, _ = rescuer(h, ScriptedRepairModel({"fix": "relocate", "candidate": index}, usd=0.004, tokens=900))
    assert (await pilot(h.runner.get(run.id), brief))["outcome"] == "fixed"
    await h.runner.run_until_idle()
    for _ in range(3):
        await asyncio.sleep(0)  # on_rescued runs as a task
    repairs = h.runtime.require("repairs").list(flow=fv.id)
    assert len(repairs) == 1 and repairs[0]["cost_usd"] == 0.004, repairs
    assert repairs[0]["by"]["kind"] == "pilot" and repairs[0]["by"]["id"] == "haiku"


async def test_with_no_rescuer_registered_the_owner_hears_once_per_breakage(tmp_path: Any) -> None:
    h = harness(tmp_path, mode="pilot")
    notifier = FakeNotifier()
    h.runtime.register("notifier", notifier)
    h.runner.rescue_hooks.pilot = None
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    for params in (TOPIC, {"topic": "winter"}):
        await waiting(h, fv, params)
        await asyncio.sleep(0)
    sent = [n for n in notifier.sent if (n.get("data") or {}).get("kind") == "rescue_gave_up"]
    assert len(sent) == 1 and "waits for a fix with run_rescue" in sent[0]["body"]


async def test_a_rescues_spend_counts_toward_the_workers_day(tmp_path: Any, monkeypatch: Any) -> None:
    from datetime import datetime, timedelta

    from openajar.pilot import day as days
    from openajar.pilot.errors import PilotDayLimit
    from openajar.pilot.service import PilotService, Settings

    h = harness(tmp_path, mode="pilot")
    quiet_hook(h)
    fv = owner_flow(h, read_flow())
    h.site.state["button"] = "Show more"
    run, brief = await waiting(h, fv)
    index = next(i for i, c in enumerate(brief["candidates"]) if "Show more" in c["text"])  # A6: by its index
    pilot, _ = rescuer(h, ScriptedRepairModel({"fix": "relocate", "candidate": index}, usd=0.004, tokens=900))
    await pilot(h.runner.get(run.id), brief)
    await h.runner.run_until_idle()
    started = h.runner.get(run.id).created_at - timedelta(hours=1)  # the fake clock's day is "today"
    monkeypatch.setattr(days, "start_of_today", lambda now=None: started)
    assert isinstance(started, datetime)
    service = PilotService(h.runtime, Settings(), wiring=({}, lambda *a: None, lambda *a: None))
    day = service.today()
    assert day.rescue_usd == 0.004 and day.usd == 0.004
    service.settings = service.settings.model_copy(update={"usd_per_day": 0.004})
    with pytest.raises(PilotDayLimit):
        service.check_day()
