"""An account lane's first launch behind its own proxy (openajar.node.camoufox.engine, plan_launch): the pin
takes the timezone and the languages of the country the proxy exits in, and a proxy that carries nothing
holds the account with the proxy named, the same as a later launch's self-check does, instead of failing as
an engine error. Measured on real static proxies (docs/BENCH.md, "Many accounts with real static proxies"):
before, a lane exiting in Riga was pinned Europe/Riga with en-US, and a dead proxy's first launch answered
engine_error with "check the logs"."""

from __future__ import annotations

import json

import pytest
from test_lanes import make
from test_lanes_own_exit import PROXIES, Engine, manager
from test_lanes_pin import RIGA, FakeCamoufox, FakeGeo

from openajar.core.errors import LaneQuarantined, ProxyUnreachable
from openajar.core.models import LaneSpec, LaneState, ProxyConfig
from openajar.node.camoufox import engine as ec
from openajar.node.camoufox.engine import EXIT_LOCALE, CamoufoxEngine, load_pin, proxy_why

PROXY = ProxyConfig(label="lv1", host="198.51.100.40", port=3128, username="user-x", password="pass-x")
OWN = {k: p.model_copy(update={"username": f"user-{k}", "password": f"pass-{k}"}) for k, p in PROXIES.items()}
WARSAW = {"country": "PL", "timezone": "Europe/Warsaw", "latitude": 52.2297, "longitude": 21.0122}


class InvalidIP(Exception):  # camoufox.exceptions.InvalidIP, by name
    pass


def tunnel_refused() -> Exception:
    inner = OSError("Tunnel connection failed: 403 Forbidden")
    try:
        try:
            raise inner
        except OSError as e:
            raise ConnectionError(f"HTTPSConnectionPool(host='api.ipify.org', port=443): Max retries exceeded "
                                  f"(Caused by ProxyError('Unable to connect to proxy', {e!r}))") from e
    except ConnectionError as e:
        return e


@pytest.fixture
def plan(tmp_path, monkeypatch):
    """Plan one launch of lane `spec` behind `proxy` with the fake Camoufox and a fake exit lookup."""
    pytest.importorskip("camoufox.fingerprints")
    monkeypatch.setattr(ec, "_host_cores", lambda: 2)

    def run(spec: LaneSpec, proxy: ProxyConfig | None, *, geo: FakeGeo | None = None, resolve=None):
        fp = tmp_path / spec.id.replace("/", "-") / "fingerprint.json"
        fp.parent.mkdir(exist_ok=True)
        fake = resolve or FakeCamoufox()
        engine = CamoufoxEngine(resolve=fake, geo=geo or FakeGeo(where=RIGA), identity_os=["linux"])
        pin = load_pin(fp, spec.id) if fp.exists() else None
        opts = engine.options(spec, profile_dir=fp.parent / "profile", fingerprint_path=fp, display=":150",
                              proxy=proxy)
        got = engine.plan_launch(spec.id, opts, pin)
        if got.pin is not None:
            fp.write_text(json.dumps(got.pin))
        return got, fake, opts

    return run


def test_a_first_launch_behind_its_proxy_takes_the_exits_languages(plan):
    got, fake, _ = plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY)
    assert fake.calls[-1]["locale"] == ["lv-LV", "lv", "en-US", "en"]  # what a browser set up in Latvia has
    assert EXIT_LOCALE not in fake.calls[-1]  # the engine's own marker never reaches Camoufox
    assert (got.pin["locale:language"], got.pin["locale:region"]) == ("lv", "LV")
    assert got.pin["locale:all"] == "lv-LV, lv, en-US, en"
    # every later launch replays the pin: the languages stay, although the lane's own setting says en-US
    again, _, _ = plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY)
    assert not again.first and (again.config["locale:language"], again.config["locale:region"]) == ("lv", "LV")


def test_each_country_gets_its_own_languages(plan):
    got, fake, _ = plan(LaneSpec(id="biz-b/site", proxy_label="pl1"), PROXY, geo=FakeGeo(where=WARSAW))
    assert fake.calls[-1]["locale"] == ["pl-PL", "pl", "en-US", "en"]
    assert (got.pin["locale:language"], got.pin["locale:region"]) == ("pl", "PL")


@pytest.mark.parametrize("spec,proxy", [
    (LaneSpec(id="biz-a/site"), None),                                          # no proxy: the node's own place
    (LaneSpec(id="biz-a/site", proxy_label="lv1", locale="de-DE"), PROXY),      # a locale someone chose
    (LaneSpec(id="env/e1", proxy_label="lv1"), PROXY),                          # an environment's browser
    (LaneSpec(id="biz-a/site", proxy_label="t"), ProxyConfig(label="t", host="127.0.0.1", port=1,
                                                             check_exit=False)),  # an environment's tunnel
])
def test_the_lanes_own_locale_stays_where_no_account_exit_decides(plan, spec, proxy):
    _, fake, _ = plan(spec, proxy)
    assert fake.calls[-1]["locale"] == spec.locale


def test_a_proxy_that_carries_nothing_on_a_first_launch_raises_proxy_unreachable(plan):
    with pytest.raises(ProxyUnreachable) as raised:
        plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY, geo=FakeGeo(fail=tunnel_refused()))
    assert raised.value.why == "it refused the connection onwards (403 Forbidden)"
    assert "user-x" not in str(raised.value) and "pass-x" not in str(raised.value)


def test_camoufoxs_own_failed_exit_lookup_is_the_proxys_too(plan):
    def resolve(**kw):
        raise InvalidIP("Failed to get IP address: HTTPSConnectionPool(host='ipecho.net', port=443): Max retries "
                        "exceeded with url: /plain (Caused by ConnectTimeoutError(...,'Connection to proxy timed "
                        "out. (connect timeout=5)'))")

    with pytest.raises(ProxyUnreachable) as raised:
        plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY, resolve=resolve)
    assert raised.value.why == "it did not answer in time"


@pytest.mark.parametrize("text,why", [
    ("ProxyError('Tunnel connection failed: 407 Proxy Authentication Required')",
     "it refused the connection onwards (407 Proxy Authentication Required)"),
    ("HTTP 407 from the proxy", "it refused the credentials (407)"),
    ("[Errno 111] Connection refused", "it refused the connection"),
    ("[Errno -2] Name or service not known", "its host name does not resolve"),
])
def test_proxy_why_says_what_the_proxy_did_in_a_few_words(text, why):
    assert proxy_why(OSError(text)) == why


# ---- the lane manager: held with the proxy named, the others go on ------------------------------


class DeadOnFirstLaunch(Engine):
    """A first launch through a proxy in `dead` fails the way the engine's exit lookup does."""

    def __init__(self):
        super().__init__()
        self.dead: set[str] = set()
        self.refused: list[str] = []

    async def launch(self, spec, *, profile_dir, fingerprint_path, display, xauthority=None, proxy):
        if proxy is not None and proxy.label in self.dead and not fingerprint_path.exists():
            self.refused.append(spec.id)
            raise ProxyUnreachable(f"{spec.id}: its proxy did not carry the exit lookup",
                                   why="it refused the connection onwards (403 Forbidden)")
        return await super().launch(spec, profile_dir=profile_dir, fingerprint_path=fingerprint_path,
                                    display=display, xauthority=xauthority, proxy=proxy)


async def test_an_account_whose_proxy_is_dead_on_its_first_launch_is_held_and_the_others_go_on(tmp_path):
    engine = DeadOnFirstLaunch()
    mgr, engine, _displays, _clock = make(tmp_path, engine=engine, proxies=OWN, max_warm_lanes=2,
                                          own_proxy_per_account=True)
    engine.dead.add("pb")
    for lane, label in (("biz-a/site", "pa"), ("biz-b/site", "pb"), ("biz-c/site", "pc")):
        await mgr.create(LaneSpec(id=lane, proxy_label=label))
    info = await mgr.open("biz-b/site")  # held, not raised: the same as a self-check that cannot read the exit
    assert info.state == LaneState.QUARANTINED
    reason = info.quarantine_reason
    assert "proxy pb did not carry a request (it refused the connection onwards (403 Forbidden))" in reason
    assert "openajar proxy test pb" in reason and "user-pb" not in reason and "pass-pb" not in reason
    assert engine.refused == ["biz-b/site"] and not [s for lane, _, s in engine.launches if lane == "biz-b/site"]
    refused = [e.detail for e in mgr.store.events("biz-b/site") if e.kind == "switch_refused"]
    assert refused and refused[-1]["proxy"] == "pb"
    for lane in ("biz-a/site", "biz-c/site"):  # each other account opens behind its own exit
        assert (await mgr.open(lane)).state == LaneState.WARM
    with pytest.raises(LaneQuarantined, match="proxy pb did not carry a request"):  # what an agent's call gets
        async with mgr.using("biz-b/site"):
            pass
    engine.dead.discard("pb")  # the proxy answers again: opening it again starts it behind its own exit
    info = await mgr.open("biz-b/site")
    assert info.state == LaneState.WARM and info.exit_ip == OWN["pb"].host


def test_a_pinned_launch_asks_camoufox_for_the_pins_own_languages(plan, caplog):
    plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY)  # pinned in Riga
    caplog.clear()
    again, fake, _ = plan(LaneSpec(id="biz-a/site", proxy_label="lv1"), PROXY)
    assert fake.calls[-1]["locale"] == ["lv-LV", "lv", "en-US", "en"]  # not the lane's default en-US over the pin
    assert not [r for r in caplog.records if "changed the pinned" in r.getMessage()]
    assert (again.config["locale:language"], again.config["locale:region"]) == ("lv", "LV")


# ---- a proxy that stops answering: held, named, and tried again by itself ----------------------


async def test_a_lane_held_for_its_proxy_is_tried_again_by_the_next_call_once_due(tmp_path):
    engine = DeadOnFirstLaunch()
    mgr, engine, _displays, clock = make(tmp_path, engine=engine, proxies=OWN, own_proxy_per_account=True)
    engine.dead.add("pb")
    await mgr.create(LaneSpec(id="biz-b/site", proxy_label="pb"))
    assert (await mgr.open("biz-b/site")).state == LaneState.QUARANTINED
    assert "tried again in 60 s" in mgr.get("biz-b/site").quarantine_reason
    assert not mgr.retry_due("biz-b/site")
    with pytest.raises(LaneQuarantined):  # too soon: refused without a launch
        async with mgr.using("biz-b/site"):
            pass
    assert engine.refused == ["biz-b/site"]
    engine.dead.discard("pb")
    clock.advance(61)
    assert mgr.retry_due("biz-b/site")
    async with mgr.using("biz-b/site") as page:  # no person, no browser_open: the call opens it again
        assert page is not None
    info = mgr.get("biz-b/site")
    assert info.state in (LaneState.WARM, LaneState.ACTIVE) and info.exit_ip == OWN["pb"].host
    assert not mgr.retry_due("biz-b/site")


async def test_a_quarantine_a_person_clears_is_never_retried(tmp_path):
    engine = DeadOnFirstLaunch()
    mgr, engine, _displays, clock = make(tmp_path, engine=engine, proxies=OWN, own_proxy_per_account=True)
    engine.dead.add("pa")
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    await mgr.open("biz-a/site")
    await mgr.quarantine("biz-a/site", "the exit moved", kind="exit_ip_changed")
    clock.advance(3600)
    assert not mgr.retry_due("biz-a/site")


async def test_a_self_check_that_cannot_reach_the_exit_names_the_check_and_retries(tmp_path):
    mgr, engine = manager(tmp_path, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    await mgr.close("biz-a/site")
    engine.down.add("pa")
    info = await mgr.open("biz-a/site")
    assert info.state == LaneState.QUARANTINED
    assert "openajar proxy test pa" in info.quarantine_reason and mgr._lanes["biz-a/site"].retry_at is not None


async def test_a_page_that_fails_because_its_proxy_stopped_answering_holds_the_lane(tmp_path):
    from openajar.core.errors import EngineError

    mgr, engine, _displays, _clock = make(tmp_path, engine=Engine(), proxies=OWN, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    error = EngineError("navigation to https://books.toscrape.com/ failed: Page.goto: NS_ERROR_PROXY_FORBIDDEN")
    mgr.proxy_probe = lambda proxy, timeout: None  # the proxy answers from the node: the site failed, not it
    slow = EngineError("navigation to https://books.toscrape.com/ failed: Page.goto: Timeout 45000ms exceeded.")
    assert await mgr.proxy_failed("biz-a/site", slow) is None
    assert mgr.get("biz-a/site").state == LaneState.WARM

    def refused(proxy, timeout):
        raise OSError("Tunnel connection failed: 403 Forbidden")

    mgr.proxy_probe = refused
    assert await mgr.proxy_failed("biz-a/site", EngineError("navigation to x failed: NS_ERROR_UNKNOWN_HOST")) is None
    held = await mgr.proxy_failed("biz-a/site", error)
    assert isinstance(held, LaneQuarantined) and held.code == "quarantined"
    info = mgr.get("biz-a/site")
    assert info.state == LaneState.QUARANTINED and engine.sessions[-1].closed
    assert "proxy pa did not carry a request (it refused the connection onwards (403 Forbidden))" in held.message
    assert "closed mid-page" in held.message and "openajar proxy test pa" in held.message
    assert "user-pa" not in held.message and "pass-pa" not in held.message
    assert "call again after that" in held.message  # it comes back by itself: no person needed


async def test_the_signal_watch_raises_the_hold_instead_of_the_navigation_error():
    from openajar.core.errors import EngineError
    from openajar.node.lanes.watch import SignalWatch

    held = LaneQuarantined("browser biz-a/site is quarantined (proxy pa did not carry a request ...)")

    class Inner:
        async def navigate(self, page, url):
            raise EngineError(f"navigation to {url} failed: Page.goto: NS_ERROR_PROXY_FORBIDDEN")

    class Lanes:
        def lane_for_page(self, page):
            return "biz-a/site"

        async def proxy_failed(self, lane_id, error):
            return held if "PROXY" in str(error) else None

    with pytest.raises(LaneQuarantined) as raised:
        await SignalWatch(Inner(), Lanes()).navigate(object(), "https://example.org/")
    assert raised.value is held


def test_the_runner_lets_a_run_try_a_lane_whose_proxy_hold_is_due():
    from openajar.runner.dispatch import DispatchMixin

    class Info:
        state = LaneState.QUARANTINED
        quarantine_reason = "self-check could not read the exit IP through proxy pa"

    class Lanes:
        due = False

        def get(self, lane):
            return Info()

        def retry_due(self, lane):
            return self.due

    class Runner(DispatchMixin):
        def __init__(self):
            self.lanes, self.deferred = Lanes(), []

        def _service(self, name):
            return self.lanes

        def _defer(self, run, reason, **kw):
            self.deferred.append(reason)

    class Run:
        lane = "biz-a/site"

    runner = Runner()
    assert runner._lane_ready(Run()) is False and "quarantined" in runner.deferred[-1]
    runner.lanes.due = True
    assert runner._lane_ready(Run()) is True


async def test_a_proxy_that_refuses_one_site_names_it_and_keeps_the_lane_open(tmp_path):
    from openajar.core.errors import EngineError

    mgr, _engine, _displays, _clock = make(tmp_path, engine=Engine(), proxies=OWN, own_proxy_per_account=True)
    await mgr.create(LaneSpec(id="biz-a/site", proxy_label="pa"))
    assert (await mgr.open("biz-a/site")).state == LaneState.WARM
    mgr.proxy_probe = lambda proxy, timeout: None  # it carries ipinfo.io from the node
    error = EngineError("navigation to https://www.irs.gov/pub/irs-pdf/fw9.pdf failed: Page.goto: "
                        "NS_ERROR_PROXY_FORBIDDEN")
    told = await mgr.proxy_failed("biz-a/site", error)
    assert isinstance(told, EngineError) and not isinstance(told, LaneQuarantined)
    assert "proxy pa refuses www.irs.gov" in told.message and "Do not try another account" in told.message
    assert mgr.get("biz-a/site").state == LaneState.WARM  # its other sites still work
