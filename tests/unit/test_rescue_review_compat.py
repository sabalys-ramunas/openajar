"""Review (work package 7): old behaviour, for callers that have never heard of `waiting_rescue`
(docs/design/rescue.md 2: "a run nobody fixes ends partial or failed exactly as it would have without rescue";
section 9, scenario 17). Every node runs with rescue_default = caller and rescue_scheduled = pilot unless the
owner turns it off (core/config.py), so these callers meet the new status by default. Strict xfails."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openajar.core.models import RunStatus
from openajar.events.targets import Targets


def _targets(run):
    store = SimpleNamespace(get_run=lambda run_id: run)
    runtime = SimpleNamespace(get=lambda name: SimpleNamespace(store=store) if name == "runner" else None)
    return Targets(runtime, clock=None)


def test_r7_control_a_failed_run_is_retried_by_its_event_route():
    run = SimpleNamespace(status=RunStatus.FAILED, error={"code": "element_not_found", "message": "no Post"})
    assert _targets(run)._poll_flow("run_1").kind == "retry"


@pytest.mark.xfail(strict=True, reason="R7: an event route's delivery reads a run waiting for a rescue as finished "
                                       "(done), so when the rescue later expires and the run fails, the delivery is "
                                       "never retried as it was before rescue existed")
def test_r7_a_run_waiting_for_a_rescue_is_still_going_for_its_event_route():
    run = SimpleNamespace(status=RunStatus.WAITING_RESCUE, error={"code": "element_not_found", "message": "no Post"})
    assert _targets(run)._poll_flow("run_1") is None


def test_r7_an_event_routes_run_is_rescued_as_a_callers_run():
    """Pins the cause: a run an event route started (no caller is there to answer) takes rescue_default, caller,
    and waits rescue_minutes for a run_rescue nobody will send, and with no notification (only pilot notifies)."""
    from openajar.runner.records import Run
    from openajar.runner.run_rules import started_by_schedule

    run = Run(id="run_1", kind="flow", flow_id="f", trigger={"kind": "event", "route": "rt_1"})
    assert started_by_schedule(run) is False
