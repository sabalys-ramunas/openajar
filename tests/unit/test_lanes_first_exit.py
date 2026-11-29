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
from test_lanes_own_exit import PROXIES, Engine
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
