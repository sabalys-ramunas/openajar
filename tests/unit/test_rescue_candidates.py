"""The brief's candidates where a name gives nothing to go on (docs/design/rescue.md 4.3), from the live suite on
`rescue/join` (docs/BENCH.md, "After the join"):

- sauce/cart: a step found by CSS alone (`#add-to-cart-sauce-labs-backpack`) had no candidate at all, so the
  rescuer gave up. Now the kind of element the step acts on, the words its CSS names and the item an element
  sits in rank the page, with no model.
- pst/search: "Find" became "Search", no word shared, and the top candidate was another button. Of equal
  candidates the one beside the element the run's last step acted on (the box it typed into) comes first.
"""

from __future__ import annotations

from rescue_support import LANE, OWNER, SITE

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite, Harness


def shop_site() -> FakeSite:
    site = FakeSite()
    site.refs = True
    site.state = {"submit": "Search", "searched": None}

    def search(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["searched"] = d.values.get("q", "")

    def page(s: FakeSite, d: FakeDriver) -> El:
        banner = El("banner", "Shop").add(El("button", "Sign in"), El("button", "Language"))
        main = El("main", "Shop").add(El("textbox", "Search", key="q"), El("button", "X"),
                                     El("button", s.state["submit"], on_click=search), El("button", "Filters"))
        if s.state["searched"] is not None:
            main.add(El("heading", f"Searched for: {s.state['searched']}"))
        for name in ("Sauce Labs Backpack", "Sauce Labs Bike Light"):
            item = El("generic", "").add(El("link", name), El("button", "Add to cart",
                                                               css=(f"#add-{name.lower().replace(' ', '-')}",)))
            main.add(item)
        return El("document", "Shop").add(banner, main)

    site.route(f"{SITE}/shop", page)
    return site


def flow(click_locator: dict) -> dict:
    return {
        "id": "biz-a.site.search", "lane": LANE, "effect": "read", "domain": "site.example",
        "params": {"type": "object", "properties": {}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/shop"},
            {"type": "type", "locator": {"role": "textbox", "name": "Search"}, "text": "pliers", "publishes": False},
            {"type": "click", "locator": click_locator, "publishes": False},
            {"type": "readback", "locator": {"role": "heading", "name": "Searched for: pliers"},
             "condition": {"kind": "exists"}},
        ],
    }


def harness(tmp_path) -> Harness:
    return Harness(tmp_path, site=shop_site(), rescue_default="caller", rescue_scheduled="caller")


async def test_a_renamed_button_that_shares_no_word_ranks_the_one_beside_the_box_the_run_typed_into(tmp_path):
    h = harness(tmp_path)
    fv = h.save(flow({"role": "button", "name": "Find"}), by=OWNER)
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    top = h.runner.describe(run)["rescue"]["candidates"][0]
    assert top["text"].startswith('button "Search"') and "next to the last step's element" in top["why"]


async def test_a_step_found_by_css_alone_gets_candidates_in_its_brief(tmp_path):
    h = harness(tmp_path)
    fv = h.save(flow({"css": "#add-to-cart-sauce-labs-backpack"}), by=OWNER)
    run = await h.run(fv.id, {})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    found = h.runner.describe(run)["rescue"]["candidates"]
    assert found, "a css locator's brief names candidates"
    first_two = [c["text"] for c in found[:2]]
    assert any(t.startswith('button "Add to cart"') for t in first_two) and any("Backpack" in t for t in first_two)
    assert all(not c["text"].startswith("textbox") for c in found)  # a click is not meant for a text box
