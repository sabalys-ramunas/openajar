"""The vault login on fields with no form owner (w21, docs/BENCH.md "Real sites, real proxies, 2026-11-29").

practicetestautomation.com's Test Login page keeps its fields in a `<div>` with a button whose click handler
checks them and navigates; Enter in the password field submits nothing, so `login` ended with needs "human"
though both fields were typed. Now the typist clicks the step's continue button, chosen by structure.

The vault's side against the shared scripted typist, and the node's side (which buttons the box offers, and the
whole login) on the saved page in system Chrome, skipped where Chrome cannot start.
"""

from __future__ import annotations

from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from test_vault_support import FakeCtx, FakeTypist, Page, fld, login_form, make_vault, private_home

from openajar.core.models import Signal
from openajar.node import human
from openajar.node.typist import PlaywrightTypist
from openajar.vault.domains import parse_origin
from openajar.vault.errors import TypistAborted
from openajar.vault.login import continue_button, login_flow
from openajar.vault.steps import Action

PTA = "https://practicetestautomation.com"
LOGIN = PTA + "/practice-test-login/"
DONE = PTA + "/logged-in-successfully"
LANE = "test/practice"
USERNAME, PASSWORD = "student", "Password123"
FIXTURE = (Path(__file__).parent.parent / "fixtures" / "site" / "practice-login.html").read_text()

@pytest.fixture
def home(tmp_path):
    return private_home(tmp_path)


async def practice_vault(home, origin: str = PTA):
    v = make_vault(home)
    await v.add_entry(name="practice", kind="password", domain=parse_origin(origin).host, lanes=[LANE],
                      username=USERNAME, secret=PASSWORD)
    return v


def button(locator: str = "submit", origin: str = PTA, **kw: Any) -> Action:
    base: dict[str, Any] = {"tag": "button", "type": "submit", "hint": "submit btn"}
    base.update(kw)
    return Action(locator=locator, frame_origins=(origin,), **base)


class ContinueTypist(FakeTypist):
    """The scripted typist with the node's optional press_continue: `offers[page]` are the buttons the box
    around the fields holds, and a click on one moves to `on_click[page]`."""

    def __init__(self, pages: dict[str, Page], start: str):
        super().__init__(pages, start)
        self.offers: dict[str, list[Action]] = {}
        self.on_click: dict[str, str] = {}
        self.asked: list[list[str]] = []      # the fields each press_continue was given
        self.clicked: list[str] = []
        self.move_after_typing: dict[str, str] = {}
        self.fail_click = False

    async def type_secret(self, f, text: str) -> None:
        await super().type_secret(f, text)
        if f.locator in self.move_after_typing:
            self.current = self.move_after_typing.pop(f.locator)

    async def press_continue(self, fields, choose) -> bool:
        self.asked.append([f.locator for f in fields])
        picked = choose(list(self.offers.get(self.current, [])))
        if picked is None:
            return False
        if self.fail_click:
            raise TypistAborted("typing stopped: the continue button could not be pressed")
        self.clicked.append(picked.locator)
        self.current = self.on_click.get(self.current, self.current)
        return True


class _Markup(HTMLParser):
    """The fixture's forms, inputs and buttons in document order."""

    def __init__(self) -> None:
        super().__init__()
        self.forms = 0
        self.items: list[tuple[str, dict[str, str]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "form":
            self.forms += 1
        elif tag in ("input", "button"):
            self.items.append((tag, {k: v or "" for k, v in attrs}))


def practice_page() -> tuple[list, list[Action]]:
    """The fixture's fields as the typist reads them (no form owner) and the buttons after them."""
    markup = _Markup()
    markup.feed(FIXTURE)
    assert markup.forms == 0
    fields, after, last = [], [], max(i for i, (tag, _) in enumerate(markup.items) if tag == "input")
    for i, (tag, a) in enumerate(markup.items):
        if tag == "input":
            fields.append(fld(a["id"], PTA, type=a.get("type", "text"), name=a.get("name", ""), id=a["id"]))
        elif i > last:
            after.append(button(a.get("id", ""), type=a.get("type") or "submit",
                                hint=" ".join(filter(None, (a.get("id"), a.get("name"), a.get("class"))))))
    return fields, after


def practice_site() -> ContinueTypist:
    fields, after = practice_page()
    t = ContinueTypist({"login": Page(LOGIN, fields), "done": Page(DONE, [])}, "login")
    t.offers["login"] = after
    t.on_click["login"] = "done"
    return t


# ---- the vault's side ------------------------------------------------------------------------------

async def test_the_practice_page_logs_in_with_its_continue_button(home):
    v = await practice_vault(home)
    t = practice_site()
    assert [(f.name, f.form) for f in t.page.fields] == [("username", None), ("password", None)]
    ctx = FakeCtx()
    result = await login_flow(ctx, v, t, lane_id=LANE)
    assert result == {"ok": True, "step": "done", "needs": None, "signal": "ok"}
    assert t.typed_text("username") == [USERNAME] and t.typed_text("password") == [PASSWORD]
    assert t.asked == [["username", "password"]] and t.clicked == ["submit"]
    assert t.pressed == []  # Enter there submits nothing
    blob = repr([result, ctx.traces, ctx.authorized])
    assert USERNAME not in blob and PASSWORD not in blob


async def test_without_the_button_the_practice_page_ends_as_it_did(home):
    """Before the fix: Enter in the password field, the page stays, needs "human"."""
    v = await practice_vault(home)
    fields, _ = practice_page()
    t = FakeTypist({"login": Page(LOGIN, fields)}, "login")  # a typist with no press_continue
    result = await login_flow(FakeCtx(), v, t, lane_id=LANE)
    assert result == {"ok": False, "step": "submitted", "needs": "human", "signal": "ok"}
    assert t.pressed == [("password", "Enter")]


async def test_a_form_page_still_presses_enter(home):
    v = await practice_vault(home)
    t = ContinueTypist({"login": Page(LOGIN, login_form(PTA), on_enter="done"), "done": Page(DONE, [])}, "login")
    t.offers["login"] = [button()]
    result = await login_flow(FakeCtx(), v, t, lane_id=LANE)
    assert result == {"ok": True, "step": "done", "needs": None, "signal": "ok"}
    assert t.pressed == [("pass", "Enter")] and t.asked == [] and t.clicked == []


@pytest.mark.parametrize("offered", [
    [],
    [button("eye", type="button", hint="toggle-password")],             # a plain button: not a submit
    [button("clear", type="reset")],
    [button("google", hint="btn-google social-login")],                 # a "continue with" provider
    [button("other", form="top/form0")],                                # sends another form (form= attribute)
    [button("hidden", visible=False)],
    [button("off", disabled=True)],
    [button("framed", origin="https://widgets.example.net")],
    [button("a"), button("b")],                                         # two: no guess
], ids=["none", "plain", "reset", "provider", "other-form", "hidden", "disabled", "other-origin", "two"])
async def test_a_formless_page_without_its_one_submit_button_is_not_pressed_blindly(home, offered):
    v = await practice_vault(home)
    t = practice_site()
    t.offers["login"] = offered
    result = await login_flow(FakeCtx(), v, t, lane_id=LANE)
    assert result == {"ok": False, "step": "submitted", "needs": "human", "signal": "ok"}
    assert t.clicked == [] and t.pressed == [("password", "Enter")]


async def test_a_formless_username_first_flow_uses_each_steps_button(home):
    v = await practice_vault(home)
    pages = {
        "id": Page(LOGIN, [fld("email", PTA, type="email", name="identifier")]),
        "pw": Page(LOGIN + "pwd", [fld("pass", PTA, type="password", name="password")]),
        "home": Page(PTA + "/", []),
    }
    t = ContinueTypist(pages, "id")
    t.offers = {"id": [button("next")], "pw": [button("signin", tag="input", type="submit", hint="")]}
    t.on_click = {"id": "pw", "pw": "home"}
    result = await login_flow(FakeCtx(), v, t, lane_id=LANE)
    assert result == {"ok": True, "step": "done", "needs": None, "signal": "ok"}
    assert t.asked == [["email"], ["pass"]] and t.clicked == ["next", "signin"] and t.pressed == []


async def test_nothing_is_clicked_once_the_page_left_the_site(home):
    v = await practice_vault(home)
    t = practice_site()
    fields, _ = practice_page()
    t.pages["evil"] = Page("https://practicetestautomation.example.net/login", fields)
    t.offers["evil"] = [button()]
    t.move_after_typing["password"] = "evil"
    result = await login_flow(FakeCtx(), v, t, lane_id=LANE)
    assert result == {"ok": False, "step": "left_site", "needs": "human", "signal": "ok"}
    assert t.asked == [] and t.clicked == []


async def test_a_click_that_fails_hands_over(home):
    v = await practice_vault(home)
    t = practice_site()
    t.fail_click = True
    ctx = FakeCtx()
    result = await login_flow(ctx, v, t, lane_id=LANE)
    assert result == {"ok": False, "step": "password", "needs": "human", "signal": "ok"}
    assert ctx.kinds()[-1] == "vault.abort"


def test_the_continue_button_rule():
    top = parse_origin(PTA)
    only = button()
    assert continue_button([only], top) is only
    assert continue_button([button(tag="input", type="image")], top) is not None
    assert continue_button([button(type="")], top) is not None
    plain = button("eye", type="button")
    assert continue_button([plain, only], top) is only  # a plain button next to it does not count
    assert continue_button([button(tag="input", type="button")], top) is None
    assert continue_button([button(tag="a", type="", hint="")], top) is None
    assert continue_button([button(hint="sso-login")], top) is None
    assert continue_button([only, replace(only, locator="again")], top) is None


# ---- the node's side, in a real browser ------------------------------------------------------------

in_browser = pytest.mark.asyncio(loop_scope="module")  # the browser is the module's, on its loop
DONE_HTML = "<!doctype html><title>Logged In Successfully</title><h1>Logged In Successfully</h1>"
FORMLESS = """<!doctype html><title>Box</title><body><main>{}</main></body>"""
BOXES = {
    # the button after the fields in their own box
    "own": '<div id="box"><input id="user" name="username"><input id="pass" type="password"><button id="go">Go</button>'
           "</div>",
    # the fields' box holds no button: the next box up does, after them
    "card": '<div id="card"><div><input id="user" name="username"><input id="pass" type="password"></div>'
            '<div><button type="button" id="eye">show</button><input id="go" type="submit" value="Sign in"></div></div>',
    # a button before the fields is not offered
    "before": '<div id="box"><button id="back">Back</button><input id="user" name="username">'
              '<input id="pass" type="password"></div>',
    # the box that would hold a button also holds another field: past the login, nothing offered
    "search": '<div><input id="q" type="search"><div><input id="user" name="username">'
              '<input id="pass" type="password"></div><button id="go">Search</button></div>',
    # the only button is a direct child of the body: never a box
    "body": '</main><input id="user" name="username"><input id="pass" type="password"><button id="go">Go</button>',
}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def browser():
    pw = pytest.importorskip("playwright.async_api")
    async with pw.async_playwright() as p:
        try:
            b = await p.chromium.launch(channel="chrome", headless=True)
        except Exception as e:  # noqa: BLE001 - no Chrome here: the vault's tests still run
            pytest.skip(f"no Chrome: {e}")
        yield b
        await b.close()


@pytest_asyncio.fixture(loop_scope="module")
async def page(browser):
    context = await browser.new_context(viewport={"width": 1280, "height": 900})
    page = await context.new_page()

    async def serve(route):
        url = route.request.url
        body = None
        if url.startswith(LOGIN):
            body = FIXTURE
        elif url.startswith(DONE):
            body = DONE_HTML
        elif url.startswith(PTA + "/box/"):
            body = FORMLESS.format(BOXES.get(url.removeprefix(PTA + "/box/"), ""))
        if body is None:
            await route.abort()
        else:
            await route.fulfill(status=200, content_type="text/html", body=body)

    await context.route("**/*", serve)
    yield page
    await context.close()


async def offered_on(page, path: str) -> list[Action]:
    await page.goto(PTA + path)
    t = PlaywrightTypist(page)
    fields = [f for f in await t.fields() if f.id in ("username", "password", "user", "pass")]
    seen: list[list[Action]] = []

    def choose(buttons: list[Action]) -> None:
        seen.append(buttons)

    assert await t.press_continue(fields, choose) is False
    return seen[0]


@in_browser
async def test_the_practice_page_offers_only_its_submit_button(page):
    offered = await offered_on(page, "/practice-test-login/")
    assert [(a.tag, a.type, a.form, a.visible, a.label) for a in offered] == [("button", "submit", None, True, "")]
    assert offered[0].hint == "submit btn" and offered[0].frame_origins == (PTA,)
    assert page.url == LOGIN  # nothing was clicked


@in_browser
@pytest.mark.parametrize(("box", "want"), [
    ("own", ["go"]), ("card", ["eye", "go"]), ("before", []), ("search", []), ("body", []),
])
async def test_the_box_around_the_fields(page, box, want):
    offered = await offered_on(page, f"/box/{box}")
    assert [a.hint for a in offered] == want


@in_browser
async def test_the_practice_page_logs_in_in_a_real_browser(page, home):
    await page.goto(LOGIN)
    v = await practice_vault(home)
    with human.fast_hands(True):
        result = await login_flow(FakeCtx(), v, PlaywrightTypist(page), lane_id=LANE, settle_seconds=5)
    assert result == {"ok": True, "step": "done", "needs": None, "signal": Signal.OK.value}
    assert page.url == DONE


@in_browser
async def test_a_formless_page_with_no_button_of_its_own_still_presses_enter(page, home):
    await page.goto(PTA + "/box/search")
    v = await practice_vault(home)
    with human.fast_hands(True):
        result = await login_flow(FakeCtx(), v, PlaywrightTypist(page), lane_id=LANE, settle_seconds=2)
    assert result == {"ok": False, "step": "submitted", "needs": "human", "signal": Signal.OK.value}
    assert page.url == PTA + "/box/search"
