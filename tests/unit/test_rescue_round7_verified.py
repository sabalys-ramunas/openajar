"""Round 7 as verified on real sites (the live suite on a Hetzner VM, Camoufox): two rescues round 6 made that round 7
refused, each closed here without letting any write through.

- practicesoftwaretesting.com's API sends every search and filter with the HTTP QUERY method (the IETF's safe method
  with a body). The window read only GET, HEAD and OPTIONS as reads, so the relocated filter click, held to R7.1's
  strict rule (no text, no recorded request), was refused for a "write". A QUERY is a read now, unless the lane's
  rules name it a write.
- saucedemo.com's cart flow declares no commit, so each click that may publish is one: R7.2 read the form of the very
  step the rescue moved (the Login button), then held the next one (the cart's button, on the next page) to it, could
  not read it there and stopped with inputs_changed. A form's read is held only at the commit it was read for."""

from __future__ import annotations

import pytest
from rescue_support import ctx_for, harness, new_approvals, owner_flow
from test_rescue_review4_guard import commit_scope, routed, scope

from openajar.core.models import RunStatus
from openajar.node.egress import write_window as ww
from openajar.runner.fakes import El, FakeDriver, FakeSite
from openajar.runner.rescue.tools import run_rescue

API = "https://api.site.example/products"
BODY = b'{"page":1,"between":"price,1,100","categories":["hand-tools"]}'
RECORD = ww.WriteScope(why="record", site="site.example", path="3")


# ---- QUERY -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("sc", [scope(), commit_scope(), scope(why="quiet", quiet=True)], ids=["added", "commit", "quiet"])
async def test_a_query_is_a_read_for_the_real_guard_and_the_fake_driver(tmp_path, sc):
    route, log = await routed(tmp_path, sc, "QUERY", API, BODY, headers={"content-type": "application/json"})
    assert route.aborted is None and not log.blocked, (route.aborted, log.blocked)
    driver = FakeDriver(FakeSite())
    async with driver.write_window(sc) as fake:
        went = driver.send("QUERY", API, BODY)
    assert went and not fake.blocked
    post, plog = await routed(tmp_path, sc, "POST", API, BODY, headers={"content-type": "application/json"})
    assert post.aborted or plog.blocked  # a write with the same body is still held


def test_a_query_the_lanes_rules_name_a_write_is_one_and_never_the_recorded_commit():
    verdict, _ = ww.window_verdict(scope(), "QUERY", API, lambda: BODY, committed=False, site_write=True)
    assert verdict == ww.ABORT
    assert ww.window_verdict(RECORD, "QUERY", API, lambda: BODY, committed=False)[0] == ww.GO  # a search, no commit
    assert ww.window_verdict(RECORD, "POST", API, lambda: BODY, committed=False)[0] == ww.COMMIT


# ---- the commit a form read is held to ---------------------------------------------------------------------------

SITE = "https://site.example"


def shop_site() -> FakeSite:
    """/login: a form with Username, Password and a button `login` (Login, or Sign in once renamed) that opens /shop;
    /shop: the backpack's Add to cart, and the cart's badge."""
    site = FakeSite()
    site.refs = True
    site.state = {"login": "Login", "cart": 0}

    def sign_in(s: FakeSite, el: El, d: FakeDriver) -> str:
        return f"{SITE}/shop"

    def add(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["cart"] += 1

    site.route(f"{SITE}/login", lambda s, d: El("document", "Login").add(El("form", "Login").add(
        El("textbox", "Username", key="user"), El("textbox", "Password", key="password"),
        El("button", s.state["login"], on_click=sign_in))))
    site.route(f"{SITE}/shop", lambda s, d: El("document", "Shop").add(El("main", "Products").add(
        El("button", "Add to cart", key="add", on_click=add), El("status", "Cart", text=str(s.state["cart"])))))
    return site


def cart_flow() -> dict:
    """The live suite's saucedemo cart flow in small: it declares no commit, so each click that may publish is one."""
    return {
        "id": "biz-a.site.cart", "lane": "biz-a/site", "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "properties": {"password": {"type": "string"}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/login"},
            {"type": "type", "locator": {"role": "textbox", "name": "Username"}, "text": "standard_user"},
            {"type": "type", "locator": {"role": "textbox", "name": "Password"}, "param": "password"},
            {"type": "click", "locator": {"role": "button", "name": "Login"}},
            {"type": "click", "locator": {"role": "button", "name": "Add to cart"}},
            {"type": "readback", "locator": {"role": "status", "name": "Cart"},
             "condition": {"kind": "text", "equals": "1"}},
        ],
    }


async def test_a_commit_is_held_only_to_the_form_read_for_it_not_to_the_one_a_rescue_moved(tmp_path):
    h = harness(tmp_path, site=shop_site(), approvals=new_approvals())
    fv = owner_flow(h, cart_flow())
    h.site.state["login"] = "Sign in"
    run = await h.run(fv.id, {"password": "secret_sauce"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    ref = next(c["ref"] for c in brief["candidates"] if "Sign in" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    assert out["status"] == "queued", out
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, done.error
    assert h.site.state["cart"] == 1
