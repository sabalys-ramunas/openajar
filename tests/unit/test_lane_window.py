"""`openajar lane fill-window` (openajar.node.lane_window): an older pin's small window is made to fill
its screen when the owner asks. Only the window changes, a device's lanes change together, the pin as it
was is kept, and nothing changes without a yes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_devices import device_mgr
from test_lanes import FakeEngine
from test_node_panel import TOKEN, Node, bearer
from typer.testing import CliRunner

from openajar.cli import app
from openajar.core.errors import ConfirmRequired, InvalidRequest
from openajar.core.models import LaneSpec, LaneState
from openajar.node.devices import PIN_META
from openajar.node.lane_window import filled_pin, window_gap

SMALL = {"navigator.platform": "Linux x86_64", "screen.width": 1920, "screen.height": 1080,
         "screen.availWidth": 1920, "screen.availHeight": 1080, "window.outerWidth": 676,
         "window.outerHeight": 1070, "window.screenX": 0, "window.screenY": 0, "webGl:renderer": "Mesa",
         "timezone": "Europe/Vilnius", PIN_META: {"version": 2, "geo": {"ip": "198.51.100.7"}}}


class SmallWindowEngine(FakeEngine):
    """Pins a 676x1070 window on a 1920x1080 screen on a first launch, as openajar before 0.10.0 could."""

    def __init__(self):
        super().__init__()
        self.windows: list[tuple[str, int]] = []

    async def launch(self, spec, *, profile_dir, fingerprint_path, display, xauthority=None, proxy):
        if not fingerprint_path.exists():
            fingerprint_path.parent.mkdir(parents=True, exist_ok=True)
            fingerprint_path.write_text(json.dumps(SMALL, indent=1))
        self.windows.append((spec.id, json.loads(fingerprint_path.read_text())["window.outerWidth"]))
        return await super().launch(spec, profile_dir=profile_dir, fingerprint_path=fingerprint_path,
                                    display=display, xauthority=xauthority, proxy=proxy)


def pin(path: Path) -> dict:
    return json.loads(path.read_text())


async def two_lanes_on_a_device(tmp_path):
    engine = SmallWindowEngine()
    mgr, *_ = device_mgr(tmp_path, engine=engine)
    await mgr.create_device("biz-a-pc", proxy_label="lt1")
    for name in ("ads", "facebook"):
        await mgr.create(LaneSpec(id=f"biz-a/{name}", device="biz-a-pc"))
        await mgr.open(f"biz-a/{name}")
    return mgr, engine


def test_only_the_window_changes_in_the_pin():
    filled = filled_pin(SMALL)
    assert (filled["window.outerWidth"], filled["window.outerHeight"]) == (1920, 1080)
    assert filled[PIN_META] == {**SMALL[PIN_META], "maximized": True}
    changed = {k for k in filled if filled[k] != SMALL.get(k)}
    assert changed == {"window.outerWidth", "window.outerHeight", PIN_META} and set(filled) == set(SMALL)
    assert window_gap(SMALL) == ("676x1070", "1920x1080")
    assert window_gap(filled) is None and window_gap(None) is None
    assert window_gap({"window.outerWidth": 676}) is None  # it does not say how large its screen is


async def test_without_a_yes_nothing_changes_and_the_browser_stays_open(tmp_path):
    mgr, _engine = await two_lanes_on_a_device(tmp_path)
    before = mgr.config.device_pin_path("biz-a-pc").read_bytes()
    plan = mgr.plan_fill_window("biz-a/ads")
    assert plan["confirm"] and (plan["from"], plan["to"]) == ("676x1070", "1920x1080")
    assert plan["lanes"] == ["biz-a/ads", "biz-a/facebook"] and "biz-a/facebook too" in plan["warnings"][-1]
    with pytest.raises(ConfirmRequired, match="--yes"):
        await mgr.fill_window("biz-a/ads")
    assert mgr.config.device_pin_path("biz-a-pc").read_bytes() == before
    assert mgr.get("biz-a/ads").state == LaneState.WARM


async def test_a_devices_lanes_get_the_new_window_together_and_the_old_pin_is_kept(tmp_path):
    mgr, engine = await two_lanes_on_a_device(tmp_path)
    device_pin = mgr.config.device_pin_path("biz-a-pc")
    before = device_pin.read_bytes()
    done = await mgr.fill_window("biz-a/ads", confirm=True)
    assert done["done"] and done["closed"] == ["biz-a/ads", "biz-a/facebook"]
    assert Path(done["kept"]).read_bytes() == before and "before-window" in done["kept"]
    assert device_pin.read_bytes() == mgr.config.fingerprint_path("biz-a/ads").read_bytes() \
        == mgr.config.fingerprint_path("biz-a/facebook").read_bytes()
    assert pin(device_pin) == filled_pin(SMALL)
    assert {mgr.get(f"biz-a/{n}").state for n in ("ads", "facebook")} == {LaneState.COLD}
    mgr.repair_device_pins()  # a restart keeps the new window
    assert pin(device_pin)["window.outerWidth"] == 1920
    await mgr.open("biz-a/facebook")
    assert engine.windows[-1] == ("biz-a/facebook", 1920)
    again = await mgr.fill_window("biz-a/ads", confirm=True)  # it fills it: nothing closes
    assert "done" not in again and mgr.get("biz-a/facebook").state == LaneState.WARM


async def test_a_lane_of_its_own_changes_alone_also_while_a_person_has_it(tmp_path):
    engine = SmallWindowEngine()
    mgr, *_ = device_mgr(tmp_path, engine=engine)
    await mgr.create(LaneSpec(id="personal/reddit", proxy_label="lt2"))
    assert "never launched" in mgr.plan_fill_window("personal/reddit")["changes"][0]
    await mgr.open("personal/reddit")
    await mgr.take_control("personal/reddit", by="owner")
    done = await mgr.fill_window("personal/reddit", confirm=True)
    assert done["lanes"] == ["personal/reddit"] and done["device"] is None
    assert pin(mgr.config.fingerprint_path("personal/reddit"))["window.outerWidth"] == 1920


async def test_a_torn_pin_is_refused_and_left_as_it_is(tmp_path):
    mgr, _engine = await two_lanes_on_a_device(tmp_path)
    device_pin = mgr.config.device_pin_path("biz-a-pc")
    device_pin.write_text("{")
    with pytest.raises(InvalidRequest, match="window was not changed"):
        await mgr.fill_window("biz-a/ads", confirm=True)
    assert device_pin.read_text() == "{"


def test_the_lane_check_names_the_command_and_stays_ok():
    from openajar.stealth.lanecheck import _small_window

    data: dict = {}
    assert "openajar lane fill-window biz-a/ads" in _small_window("biz-a/ads", SMALL, data)
    assert data["window"] == {"size": "676x1070", "fills_at": "1920x1080"}
    assert _small_window("biz-a/ads", filled_pin(SMALL), data) == "" == _small_window("biz-a/ads", None, data)


def test_the_command_goes_through_a_running_agentosd_and_needs_a_yes(monkeypatch, tmp_path):
    from openajar.commands import lanes

    sent = []
    plan = {"lane": "biz-a/ads", "device": None, "lanes": ["biz-a/ads"], "from": "676x1070", "to": "1920x1080",
            "changes": ["its window grows"], "warnings": ["its browser closes"], "confirm": True}

    def request(cfg, method, path, body=None, **kw):
        sent.append((method, path, body, kw.get("person", False)))
        return plan if method == "GET" else {"plan": {**plan, "done": True, "kept": "/x.bak"}, "lane": {}}

    monkeypatch.setattr(lanes, "initialized_config", lambda: None)
    monkeypatch.setattr(lanes, "daemon_request", request)
    runner = CliRunner()
    refused = runner.invoke(app, ["lane", "fill-window", "biz-a/ads"])
    assert refused.exit_code != 0 and "--yes" in refused.output and len(sent) == 1
    done = runner.invoke(app, ["lane", "fill-window", "biz-a/ads", "--yes"])
    assert done.exit_code == 0 and "1920x1080" in done.output and "/x.bak" in done.output
    assert sent[-1] == ("POST", "/api/lanes/biz-a/ads/window", {"confirm": True}, True)


def test_the_api_needs_a_person(tmp_path):
    node = Node(tmp_path)
    try:
        with node.client() as c:
            path = "/api/lanes/biz-a/instagram/window"
            assert c.get(path, headers=bearer(TOKEN)).json()["confirm"] is False
            refused = c.post(path, json={"confirm": True}, headers=bearer(TOKEN))
            assert refused.json()["error"]["code"] == "presence_required"
            assert c.post(path, json={"confirm": True}, headers=node.sign_in(c)).status_code == 200
    finally:
        node.close()
