"""Ways the dev site breaks on demand, for rescue (docs/design/rescue.md 9) and the first-run demo.

Each lane's site has two switches in its state, set by clicking on https://social.example/dev/switches
or by a test:

- `popup`: a cookie dialog covers the feed (the page behind it is not in the tree, as a modal's is)
  until its "Reject all" is pressed;
- `names`: buttons renamed, {"New post": "Create"} or {"Share": "Post now"}, the way a site renames
  a button in a redesign.

`caption_flow` is the seeded flow they break: open the composer, type a caption, Share, and prove the
post on the profile. The owner vouched that opening the composer and typing publish nothing, so the
Share click is the one step that may publish.
"""

from __future__ import annotations

from typing import Any

from openajar.runner.fakes import BASE, El, FakeDriver, FakeSite

SWITCHES_URL = f"{BASE}/dev/switches"
RENAMES = {"New post": "Create", "Share": "Post now"}  # what the switch page's buttons rename to


def name_of(site: FakeSite, name: str) -> str:
    return str((site.state.get("names") or {}).get(name, name))


def home(site: FakeSite, driver: FakeDriver) -> El:
    """social_site's feed, under the switches."""
    doc = El("document", "Home")
    if site.state.get("popup"):
        def reject(s: FakeSite, el: El, d: FakeDriver) -> None:
            s.state["popup"] = False

        return doc.add(El("dialog", "Cookies").add(
            El("paragraph", text="We use cookies to run this site."),
            El("button", "Reject all", on_click=reject)))
    return doc.add(El("main").add(
        El("heading", "Feed"),
        El("button", name_of(site, "New post"), on_click=lambda s, el, d: f"{BASE}/compose"),
    ))


def switches(site: FakeSite, driver: FakeDriver) -> El:
    def toggle_popup(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["popup"] = not s.state.get("popup")

    def rename(old: str):
        def go(s: FakeSite, el: El, d: FakeDriver) -> None:
            names = dict(s.state.get("names") or {})
            if old in names:
                names.pop(old)
            else:
                names[old] = RENAMES[old]
            s.state["names"] = names
        return go

    names = site.state.get("names") or {}
    main = El("main", "Switches").add(
        El("heading", "Break the dev site"),
        El("checkbox", "Cookie popup on the feed", attrs={"aria-checked": "true" if site.state.get("popup") else "false"},
           on_click=toggle_popup))
    for old, new in RENAMES.items():
        main.add(El("checkbox", f"Rename {old} to {new}", attrs={"aria-checked": "true" if old in names else "false"},
                    on_click=rename(old)))
    return El("document", "Switches").add(main)


def install(site: FakeSite) -> None:
    site.state.setdefault("popup", False)
    site.state.setdefault("names", {})
    site.route(f"{BASE}/", home)
    site.route(SWITCHES_URL, switches)


def caption_flow(**over: Any) -> dict[str, Any]:
    flow = {
        "id": "biz-a.social.caption", "title": "Post a caption", "lane": "biz-a/social", "effect": "commit",
        "domain": "social.example",
        "params": {"type": "object", "additionalProperties": False, "required": ["caption"],
                   "properties": {"caption": {"type": "string", "maxLength": 2200, "description": "post text",
                                              "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{BASE}/u/biz-a"},
            {"type": "wait_for", "state": "any", "locator": {"role": "article", "within": {"role": "main"}},
             "save_as": "posts_before"},
            {"type": "navigate", "url": f"{BASE}/"},
            {"type": "click", "locator": {"role": "button", "name": "New post"}, "publishes": False},
            {"type": "fill", "locator": {"role": "textbox", "name": "Write a caption..."}, "param": "caption",
             "publishes": False},
            {"type": "click", "locator": {"role": "button", "name": "Share", "within": {"role": "dialog"}},
             "writes": True},
            {"type": "readback", "url": f"{BASE}/u/biz-a",
             "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "changed_by": 1, "baseline": "posts_before"}},
        ],
    }
    flow.update(over)
    return flow
