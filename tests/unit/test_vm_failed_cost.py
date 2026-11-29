"""A VM that failed before the provider made a server bills nothing, and so does not fill the budget.

Before the fix a failed record with no server kept counting hours from its creation until now, so a few
failed starts (no room for a type, an unsupported location) grew into tens of euros a month and refused
every later machine with environment_limit.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from openajar.vms.models import VmRecord


def _record(**kw) -> VmRecord:
    base = {"id": "vm_0123456789", "lane_id": "vm/x", "node": "n", "profile": "small", "server_type": "cx43",
            "location": "nbg1", "image": "ubuntu-24.04", "created_at": datetime(2026, 11, 21, 22, 0, tzinfo=UTC),
            "expires_at": datetime(2026, 11, 22, 2, 0, tzinfo=UTC), "price_hourly_eur": 0.031}
    base.update(kw)
    return VmRecord(**base)


NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


def test_a_failed_start_with_no_server_costs_nothing() -> None:
    rec = _record(state="failed", provider_id=None, error="Hetzner: no room for cx43")
    assert rec.billed_hours(NOW) == 0
    assert rec.cost_eur(NOW) == 0.0


def test_a_failed_vm_that_had_a_server_still_bills_until_it_was_deleted() -> None:
    created = datetime(2026, 11, 16, 0, 45, tzinfo=UTC)
    rec = _record(state="failed", provider_id="176269450", created_at=created,
                  deleted_at=created + timedelta(minutes=2), error="failed to boot")
    assert rec.billed_hours(NOW) == 1
    assert rec.cost_eur(NOW) == 0.031


def test_a_machine_being_made_is_still_counted_while_it_is_live() -> None:
    rec = _record(state="creating", provider_id=None, created_at=NOW - timedelta(minutes=10))
    assert rec.billed_hours(NOW) == 1


def test_a_deleted_machine_bills_its_started_hours() -> None:
    created = datetime(2026, 11, 28, 22, 0, tzinfo=UTC)
    rec = _record(state="deleted", provider_id="1", created_at=created, deleted_at=created + timedelta(minutes=80))
    assert rec.billed_hours(NOW) == 2
