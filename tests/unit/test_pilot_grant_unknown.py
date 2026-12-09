"""A pilot run's child grant: a request no rule reads asks a person, unless a person chose "Runs on its
own" for that account (openajar.pilot.grant.mint)."""

from __future__ import annotations

from types import SimpleNamespace

from openajar.pilot import grant as grants

LANE = "biz-a/facebook"


class FakePolicy:
    def __init__(self, off: bool):
        self.asked: list[tuple[str, str]] = []
        self.ask_first = SimpleNamespace(chosen_off=lambda kind, lane: off and kind == "lane" and lane == LANE)

    def mint_child_token(self, *_args, **_kwargs):
        return {"token": "t", "grant_id": "g_child"}

    def must_ask(self, grant_id: str, what: str) -> None:
        self.asked.append((grant_id, what))


def _mint(policy):
    mode = SimpleNamespace(ceiling="commit", tools=frozenset())
    return grants.mint(policy, SimpleNamespace(id="owner"), run_id="r1", lane=LANE, mode=mode, specs={},
                       ttl_s=60, max_usd=1.0)


def test_unknown_requests_ask_on_an_account_nobody_set_to_run_on_its_own():
    policy = FakePolicy(off=False)
    _mint(policy)
    assert policy.asked == [("g_child", "unknown")]


def test_an_account_the_owner_set_to_run_on_its_own_is_not_stopped_by_unknown_requests():
    policy = FakePolicy(off=True)
    _mint(policy)
    assert policy.asked == []
