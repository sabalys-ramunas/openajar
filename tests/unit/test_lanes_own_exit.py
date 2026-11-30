"""Each account behind its own exit, switched as one (openajar.node.lanes.own_exit): on one machine a
switch from account A to B puts B behind B's proxy with B's timezone and language, A's next turn puts A
behind A's again, and an account whose own exit is missing, shared or wrong does not start while the
others go on."""

from __future__ import annotations

import json

import pytest
from test_lanes import FakeEngine, FakePage, make

from openajar.core.errors import LaneQuarantined
from openajar.core.models import LaneSpec, LaneState, ProxyConfig
from openajar.node.lanes.own_exit import IDENTITY_JS, expected_identity

PA = ProxyConfig(label="pa", host="198.51.100.10", port=8080, username="u", password="p")
PB = ProxyConfig(label="pb", host="198.51.100.20", port=8080, username="u", password="p")
PC = ProxyConfig(label="pc", host="198.51.100.30", port=8080, username="u", password="p")
PROXIES = {"pa": PA, "pb": PB, "pc": PC}
ZONES = {"pa": ("Europe/Vilnius", "lt-LT"), "pb": ("Europe/Berlin", "de-DE"), "pc": ("America/New_York", "en-US")}


class Page(FakePage):
    async def evaluate(self, js, arg=None):
        proxy = self.session.proxy
        if js == IDENTITY_JS:
            tz, lang = self.session.engine.shows.get(self.session.lane_id) or ZONES[proxy.label]
            return {"timezone": tz, "language": lang, "languages": [lang]}
        self.session.engine.evaluations.append(arg)
        down = self.session.engine.down
        if proxy.label in down:
            raise RuntimeError("NS_ERROR_PROXY_CONNECTION_REFUSED")
        return self.session.engine.exits.get(proxy.label, proxy.host)


class Engine(FakeEngine):
    """Each browser is launched with its lane's proxy and pinned to that proxy's place on its first
    launch, as Camoufox pins a lane where its proxy exits."""

    def __init__(self):
        super().__init__()
        self.down: set[str] = set()
        self.exits: dict[str, str] = {}
        self.shows: dict[str, tuple[str, str]] = {}

    async def launch(self, spec, *, profile_dir, fingerprint_path, display, xauthority=None, proxy):
        if not fingerprint_path.exists():
            tz, lang = ZONES[proxy.label]
            fingerprint_path.write_text(json.dumps({"timezone": tz, "navigator.language": lang}))
        session = await super().launch(spec, profile_dir=profile_dir, fingerprint_path=fingerprint_path,
                                       display=display, xauthority=xauthority, proxy=proxy)
        session.proxy = proxy
        session._page = Page(session)
        return session


def manager(tmp_path, **cfg):
    engine = Engine()
    mgr, engine, _displays, _clock = make(tmp_path, engine=engine, proxies=PROXIES, **cfg)
    return mgr, engine


def events(mgr, lane, kind):
    return [e.detail for e in mgr.store.events(lane) if e.kind == kind]


async def test_a_switch_puts_each_account_behind_its_own_exit_every_time(tmp_path):
    mgr, engine = manager(tmp_path, max_warm_lanes=1, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    await mgr.create(LaneSpec(id="biz-b/site", proxy_label="pb"))
    for lane in ("biz-a/site", "biz-b/site", "biz-a/site", "biz-b/site"):
        info = await mgr.open(lane)
        assert info.state == LaneState.WARM
        assert info.exit_ip == {"biz-a/site": PA.host, "biz-b/site": PB.host}[lane]  # read inside its browser
    assert [(lane, proxy.label) for lane, _, proxy in engine.launches] == [
        ("biz-a/site", "pa"), ("biz-b/site", "pb"), ("biz-a/site", "pa"), ("biz-b/site", "pb")]
    assert engine.max_running == 1  # A's browser, its proxy and its connections were gone before B's started
    assert all(s.closed for s in engine.sessions[:-1])
    a = events(mgr, "biz-a/site", "switched_in")
    b = events(mgr, "biz-b/site", "switched_in")
    assert [(e["proxy"], e["exit_ip"], e["timezone"], e["language"]) for e in a] == [
        ("pa", PA.host, "Europe/Vilnius", "lt-LT")] * 2
    assert [(e["proxy"], e["exit_ip"], e["timezone"], e["language"]) for e in b] == [
        ("pb", PB.host, "Europe/Berlin", "de-DE")] * 2
    assert {e["profile"] for e in a} == {str(mgr.config.profile_dir("biz-a/site"))}
    assert {e["profile"] for e in b} == {str(mgr.config.profile_dir("biz-b/site"))}
    assert len({e["pin"] for e in a}) == 1 and {e["pin"] for e in a} != {e["pin"] for e in b}
    assert all(e["seconds"] >= 0 for e in a + b)


async def test_an_account_with_no_proxy_of_its_own_does_not_start_and_the_others_go_on(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    await mgr.create(LaneSpec(id="biz-b/site"))
    info = await mgr.open("biz-b/site")
    assert info.state == LaneState.QUARANTINED and "no proxy of its own" in info.quarantine_reason
    assert "—" not in info.quarantine_reason
    with pytest.raises(LaneQuarantined, match="no proxy of its own"):
        async with mgr.using("biz-b/site"):
            pass
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    assert [lane for lane, _, _ in engine.launches] == ["biz-a/site"]  # nothing launched for B
    assert events(mgr, "biz-b/site", "switch_refused")


async def test_without_the_setting_a_lane_with_no_proxy_still_opens(tmp_path):
    mgr, engine = manager(tmp_path)
    await mgr.create(LaneSpec(id="personal/site"))
    engine.exit_ip = "203.0.113.7"

    async def launch(spec, **kw):  # no proxy: the plain fake engine
        return await FakeEngine.launch(engine, spec, **kw)

    engine.launch = launch
    assert (await mgr.open("personal/site")).state == LaneState.WARM


async def test_another_accounts_exit_is_never_borrowed(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    await mgr.create(LaneSpec(id="biz-b/site", proxy_label="pa"))  # the owner pointed B at A's proxy
    for lane in ("biz-a/site", "biz-b/site"):
        info = await mgr.open(lane)
        assert info.state == LaneState.QUARANTINED and "another account's" in info.quarantine_reason
    assert engine.launches == []


async def test_lanes_of_one_company_share_its_device_and_its_exit(tmp_path):
    mgr, _engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create_device("biz-a-pc", proxy_label="pa")
    await mgr.create(LaneSpec(id="biz-a/instagram", device="biz-a-pc"))
    await mgr.create(LaneSpec(id="biz-a/facebook", device="biz-a-pc"))
    await mgr.create(LaneSpec(id="biz-b/instagram", proxy_label="pb"))
    for lane in ("biz-a/instagram", "biz-a/facebook", "biz-b/instagram"):
        assert (await mgr.open(lane)).state == LaneState.WARM, mgr.get(lane).quarantine_reason


async def test_two_labels_on_one_exit_address_are_one_exit(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    gateway_a = PA.model_copy(update={"host": "gw-a.example"})
    gateway_b = PB.model_copy(update={"host": "gw-b.example"})
    mgr.proxies_loader = lambda: {"pa": gateway_a, "pb": gateway_b}
    engine.exits = {"pa": "192.0.2.50", "pb": "192.0.2.50"}  # two labels, one address behind them
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    await mgr.create(LaneSpec(id="biz-b/site", proxy_label="pb"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    info = await mgr.open("biz-b/site")
    assert info.state == LaneState.QUARANTINED
    assert "192.0.2.50" in info.quarantine_reason


async def test_a_proxy_that_is_down_holds_its_account_only(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    for lane, label in (("biz-a/site", "pa"), ("biz-b/site", "pb"), ("biz-c/site", "pc")):
        await mgr.create(LaneSpec(id=lane, proxy_label=label))
    engine.down = {"pb"}
    states = {lane: (await mgr.open(lane)).state for lane in ("biz-a/site", "biz-b/site", "biz-c/site")}
    assert states == {"biz-a/site": LaneState.WARM, "biz-b/site": LaneState.QUARANTINED,
                      "biz-c/site": LaneState.WARM}
    reason = mgr.get("biz-b/site").quarantine_reason
    assert "could not read the exit IP through proxy pb" in reason
    assert [s.closed for s in engine.sessions if s.lane_id == "biz-b/site"] == [True]  # never served
    engine.down = set()
    assert (await mgr.open("biz-b/site")).state == LaneState.WARM  # back once its own proxy answers


async def test_an_exit_that_moved_holds_the_account(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    await mgr.close("biz-a/site")
    engine.exits = {"pa": "192.0.2.99"}  # the same label now answers from another address
    info = await mgr.open("biz-a/site")
    assert info.state == LaneState.QUARANTINED and "192.0.2.99" in info.quarantine_reason


async def test_a_browser_showing_another_timezone_is_closed_before_it_serves(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    await mgr.close("biz-a/site")
    engine.shows["biz-a/site"] = ("Europe/Berlin", "de-DE")  # not its pin's
    info = await mgr.open("biz-a/site")
    assert info.state == LaneState.QUARANTINED and "Europe/Berlin" in info.quarantine_reason
    assert engine.sessions[-1].closed
    refused = events(mgr, "biz-a/site", "switch_refused")
    assert refused and refused[-1]["timezone"] == "Europe/Berlin"


def test_expected_identity_reads_the_pin(tmp_path):
    pin = tmp_path / "fingerprint.json"
    pin.write_text(json.dumps({"timezone": "Europe/Vilnius", "locale:language": "lt", "locale:region": "LT"}))
    assert expected_identity(pin) == {"timezone": "Europe/Vilnius", "language": "lt-LT"}
    pin.write_text("{")
    assert expected_identity(pin) == {}
    assert expected_identity(tmp_path / "none.json") == {}




async def test_an_environments_tunnel_is_not_an_accounts_exit(tmp_path):
    mgr, _engine = manager(tmp_path, own_proxy_per_account=True)
    tunnel = PA.model_copy(update={"label": "env-1", "check_exit": False})
    mgr.proxies_loader = lambda: {**PROXIES, "env-1": tunnel}
    assert mgr.own_exit_problem(LaneSpec(id="env/e1", proxy_label="env-1"), "env-1") is None
    assert mgr.own_exit_problem(LaneSpec(id="biz-a/site"), None) is not None
