"""The live view's card for the person (needs.js): why the agent waits, what to do, and one main button.

needs.js is a plain function of the lane's state, so node runs it here, without a browser.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from openajar.core.pauses import NEEDS
from openajar.node import viewer_app

ASSETS = Path(viewer_app.__file__).parent / "viewer" / "assets"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="needs node to run the page's script")


def hold(reason: str | None, state: str = "paused", **more) -> dict:
    return {"state": state, "by": "node", "reason": reason, "hold_until": None, "takeback_requested": False, **more}


def need(**v) -> dict | None:
    return needs([v])[0]


def needs(cases: list[dict]) -> list[dict | None]:
    base = {"laneState": "warm", "ended": None, "canControl": True, "person": True, "mine": False, "refused": False,
            "canLogin": True}
    js = (f"import {{ needOf }} from {json.dumps((ASSETS / 'needs.js').as_uri())};"
          "const cases = JSON.parse(process.argv[1]);"
          "console.log(JSON.stringify(cases.map((c) => needOf({ ...c, clock: () => '14:20' }))));")
    out = subprocess.run([NODE, "--input-type=module", "-e", js, json.dumps([{**base, **c} for c in cases])],
                         capture_output=True, text=True, timeout=30, check=True)
    return json.loads(out.stdout)


def action(card: dict | None, which: str = "primary") -> str | None:
    return ((card or {}).get(which) or {}).get("action")


def test_a_check_goes_sign_in_then_take_over_then_hand_back():
    captcha = "needs_human:captcha on x.com"
    out, ready, mine, still = needs([
        {"control": hold(captcha), "person": False},
        {"control": hold(captcha)},
        {"control": hold(captcha, "human"), "mine": True},
        {"control": hold(captcha), "refused": True},
    ])
    assert [action(c) for c in (out, ready, mine, still)] == ["sign_in", "take", "hand_back", "take"]
    assert out["title"] == ready["title"] == "Robot check on x.com"
    assert "come back to this page" in out["text"] and out.get("secondary") is None  # a link alone may do nothing more
    assert still["title"] == "The robot check is still there" and "stays off" in still["text"]


def test_every_check_openajar_holds_for_has_its_own_words():
    cards = needs([{"control": hold(f"needs_human:{what} on x.com")} for what in NEEDS])
    assert len({c["title"] for c in cards}) == len(NEEDS) and all("The agent needs you" not in c["title"] for c in cards)
    unknown = need(control=hold("needs_human:something_new"))
    assert unknown["title"] == "The agent needs you" and action(unknown) == "take"


def test_a_signed_out_site_offers_the_login_form_and_only_where_there_is_one():
    form, none = needs([{"control": hold("needs_human:logged_out on x.com")},
                        {"control": hold("needs_human:logged_out on x.com"), "canLogin": False}])
    assert (action(form), action(form, "secondary")) == ("login", "take")
    assert (action(none), action(none, "secondary")) == ("take", "hand_back")


def test_nothing_is_asked_when_there_is_nothing_to_do():
    assert needs([
        {"control": {"state": "agent"}},
        {"control": hold(None, "human", by="owner"), "mine": True},
        {"control": hold("needs_human:captcha", "human", by="other")},                          # someone else does it
        {"control": hold("needs_human:captcha", "human", takeback_requested=True), "mine": True},  # the banner asks
        {"control": hold(None, by="owner")},                                                     # a person's own stop
        {"control": {"state": "agent"}, "ended": "frozen"},
    ]) == [None] * 6
    rest = need(control=hold("backoff:rate_limited on x.com", hold_until="2026-12-23T14:20:00Z"))
    assert rest["tone"] == "info" and "by itself at 14:20" in rest["text"] and action(rest) is None


def test_a_link_that_only_watches_gets_the_reason_and_no_button():
    card = need(control=hold("needs_human:captcha on x.com"), canControl=False, person=False)
    assert card["title"] == "Robot check on x.com" and action(card) is None and "only watch" in card["text"]


def test_not_signed_in_always_leads_to_the_sign_in():
    cards = needs([
        {"control": hold(None, by="owner"), "person": False},
        {"control": hold(None, "human", by="someone"), "person": False},
        {"control": hold("quarantined:proxy"), "laneState": "quarantined", "person": False},
        {"control": {"state": "agent"}, "ended": "expired", "person": False},
    ])
    assert [action(c) for c in cards] == ["sign_in"] * 4
    assert action(need(control={"state": "agent"}, ended="expired")) == "reopen"


def test_the_page_shows_the_card_and_the_login_form_uses_the_owners_link():
    page, js = (ASSETS.parent / "page.html").read_text(), (ASSETS / "viewer.js").read_text()
    login = (ASSETS / "login.js").read_text()
    assert 'id="need-primary"' in page and 'id="btn-zoom"' in page and "interactive-widget=resizes-content" in page
    assert "location.assign(boot.paths.sign_in)" in js and "Boolean(data.warning)" in js
    # an owner who opened an agent's link acts on their own, whichever of the two scripts starts first
    assert "boot.owner && new URL(location.href).searchParams.get('t') !== state.token" in js
    assert "return now && now !== opened ? now : boot.token;" in login
    assert "body.append(choiceList" not in login  # `append(null)` writes the word "null"
