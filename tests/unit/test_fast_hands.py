"""Fast hands on an environment's own app (human.fast_hands, interaction.urls.fast_hands_for)."""

from __future__ import annotations

import pytest

from openajar.node import human, human_fields
from openajar.node.interaction import urls

# ---- which pages get fast hands ------------------------------------------------------------------


@pytest.mark.parametrize("url", [
    "http://localhost:3000/", "http://app.localhost/", "http://127.0.0.1:8080/x", "http://127.9.9.9/",
    "http://[::1]:5173/", "http://10.1.2.3/", "http://172.20.0.4:3000/", "http://192.168.1.10/",
    "http://[fd00::5]/", "https://localhost/",
])
async def test_the_environments_own_addresses_are_its_app(url):
    assert await urls.is_own_app(url)


@pytest.mark.parametrize("url", [
    "https://example.com/", "http://8.8.8.8/", "http://169.254.169.254/latest/meta-data", "http://100.64.0.1/",
    "about:blank", "file:///etc/passwd", "http:///nohost", "",
])
async def test_public_and_metadata_addresses_are_not(url, monkeypatch):
    monkeypatch.setattr(urls, "_addresses", _resolver({"example.com": {"93.184.215.14"}}))
    assert not await urls.is_own_app(url)


def _resolver(table: dict[str, set[str]]):
    async def resolve(host: str) -> frozenset[str]:
        return frozenset(table.get(host, ()))
    return resolve


async def test_a_name_is_decided_by_what_it_resolves_to(monkeypatch):
    asked: list[str] = []
    table = _resolver({"app.internal": {"10.0.0.7"}, "web": {"172.18.0.3"}, "mixed.internal": {"10.0.0.7", "93.184.215.14"},
                       "intranet.example.com": {"10.0.0.9"}})

    async def resolve(host):
        asked.append(host)
        return await table(host)

    monkeypatch.setattr(urls, "_addresses", resolve)
    assert await urls.is_own_app("http://app.internal:3000/")
    assert await urls.is_own_app("http://web:8080/")  # a compose service's name
    assert not await urls.is_own_app("http://mixed.internal/")  # any public address: a real site
    assert not await urls.is_own_app("http://nowhere.lan/")  # does not resolve: not known to be the app
    # a public name is a site's whatever it resolves to, and is never looked up from the node (its resolver would
    # learn what the environment's browser visits, past the browser's own proxy)
    assert not await urls.is_own_app("https://localhost.example.com/")
    assert not await urls.is_own_app("https://intranet.example.com/")
    assert "localhost.example.com" not in asked and "intranet.example.com" not in asked


async def test_the_machines_own_public_address_counts_only_for_its_own_lane():
    assert await urls.is_own_app("http://203.0.113.7:3000/", frozenset({"203.0.113.7"}))
    assert not await urls.is_own_app("http://203.0.113.7:3000/")


class _Guard:
    lane_id = "env/app-browser"


class _Frame:
    def __init__(self, url: str):
        self.url = url


class _Target:
    def __init__(self, frame_url: str):
        self.frame_url = frame_url

    async def owner_frame(self):
        return _Frame(self.frame_url)


class _Ctx:
    pass


class _LanePage:
    def __init__(self, url: str):
        self.url = url
        self.context = _Ctx()


@pytest.fixture
def fast_lane(monkeypatch):
    from openajar.node.egress import guard as guard_mod

    monkeypatch.setattr(guard_mod, "_GUARDS", _Guards())
    monkeypatch.setattr(urls, "FAST_HANDS_LANES", {"env/app-browser"})
    monkeypatch.setattr(urls, "LANE_OWN_ADDRESSES", {})


class _Guards:
    def get(self, ctx):
        return _Guard() if isinstance(ctx, _Ctx) else None


async def test_fast_hands_need_the_lane_and_the_app_page_and_the_targets_frame(fast_lane, monkeypatch):
    page = _LanePage("http://localhost:3000/")
    assert await urls.fast_hands_for(page)
    assert await urls.fast_hands_for(page, _Target("http://localhost:3000/form"))
    # a public frame inside the app (a payment form) keeps the human plan
    assert not await urls.fast_hands_for(page, _Target("https://js.stripe.com/v3/frame"))
    assert not await urls.fast_hands_for(_LanePage("https://github.com/"))
    monkeypatch.setattr(urls, "FAST_HANDS_LANES", set())  # the owner turned it off (or not an environment)
    assert not await urls.fast_hands_for(page)


def test_the_owner_setting_turns_fast_hands_on_and_off(monkeypatch):
    from openajar.environments.models import EnvSettings

    monkeypatch.setattr(urls, "FAST_HANDS_LANES", set())
    monkeypatch.setattr(urls, "LANE_OWN_ADDRESSES", {})
    assert EnvSettings().fast_hands is True
    urls.set_fast_hands("env/a-browser", EnvSettings().fast_hands, ("203.0.113.7", ""))
    assert urls.FAST_HANDS_LANES == {"env/a-browser"}
    assert urls.LANE_OWN_ADDRESSES == {"env/a-browser": frozenset({"203.0.113.7"})}
    urls.set_fast_hands("env/b-browser", EnvSettings(fast_hands=False).fast_hands)
    assert "env/b-browser" not in urls.FAST_HANDS_LANES
    urls.set_fast_hands("env/a-browser", False)  # the environment closed
    assert urls.FAST_HANDS_LANES == set() and urls.LANE_OWN_ADDRESSES == {}


# ---- what fast hands do ----------------------------------------------------------------------------


class _Mouse:
    def __init__(self, log):
        self.log = log

    async def move(self, x, y):
        self.log.append(("move",))

    async def down(self):
        self.log.append(("down",))

    async def up(self):
        self.log.append(("up",))


class _Keyboard:
    def __init__(self, log):
        self.log = log

    async def type(self, text):
        self.log.append(("type", text))

    async def insert_text(self, text):
        self.log.append(("insert", text))

    async def press(self, key, delay=0):
        self.log.append(("press", key, delay))


class _InputPage:
    def __init__(self):
        self.log: list[tuple] = []
        self.mouse, self.keyboard = _Mouse(self.log), _Keyboard(self.log)

    async def wait_for_timeout(self, ms):
        self.log.append(("wait", ms))

    async def evaluate(self, js, *args):
        return {"w": 1280, "h": 800}


class _Box:
    """A button in view that every point hits."""

    async def bounding_box(self):
        return {"x": 100, "y": 100, "width": 80, "height": 30}

    async def evaluate(self, js, *args):
        return True


async def test_a_fast_click_has_no_pause_no_hold_and_no_drift(monkeypatch):
    page = _InputPage()
    monkeypatch.setattr(human, "_inner_size", _size)
    with human.fast_hands(True):
        await human.click(page, _Box())
        human.begin_idle(page)
    assert [e for e in page.log if e[0] == "wait"] == []
    assert [e[0] for e in page.log] == ["move", "down", "up"]


async def _size(page):
    return 1280.0, 800.0


async def test_fast_typing_inserts_each_run_with_enter_and_tab_as_keys():
    page = _InputPage()
    with human.fast_hands(True):
        await human.type_text(page, "Buy oat milk 😀\nnext\tdone", typos=True)
    assert page.log == [("insert", "Buy oat milk 😀"), ("press", "Enter", 0), ("insert", "next"),
                        ("press", "Tab", 0), ("insert", "done")]


async def test_a_fast_press_and_select_happen_at_once():
    page = _InputPage()
    picked = []

    class _Select:
        async def evaluate(self, js, *args):
            if "options" in js:
                return {"tag": "select", "multiple": False, "size": 0, "selectedIndex": 0,
                        "options": [{"label": "Small", "disabled": False}, {"label": "Large", "disabled": False}]}
            return True

        async def select_option(self, index):
            picked.append(index)

    with human.fast_hands(True):
        await human.press(page, "Enter")
        await human_fields.select_option(page, _Select(), "Large")
    assert page.log == [("press", "Enter", 0)]
    assert picked == [1]


async def test_without_fast_hands_the_human_plan_is_unchanged():
    page = _InputPage()
    assert not human.is_fast()
    await human.press(page, "Enter")
    assert page.log[0][0] == "wait"  # the look before the key
    assert 50 <= page.log[-1][2] <= 130  # a held key
