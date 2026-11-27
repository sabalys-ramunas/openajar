"""What the debugging tools (browser_find, browser_inspect, flow_probe) read on the dev node's fake
tab, and a page made to need them.

`/settings` has two "Save" buttons (one per section, so a bare locator is ambiguous), a cookie
banner laid over the first section until it is accepted, a button with no size, one in a section
that is transparent, and a password field. `element_facts` answers browser_inspect the way the
real interaction does (openajar.node.interaction.inspect), from the tab's element tree and the
layout render_page draws: hidden and why, enabled, the element on top at its centre, its box,
value (never a password's), text and attributes.
"""

from __future__ import annotations

from typing import Any

from openajar.runner.fakes import BASE, El, FakeDriver, FakeSite, own_text

SETTINGS_URL = f"{BASE}/settings"
BANNER = "0,40,960,170"  # x, y, width, height: over the Profile section's Save, not the next one


def settings_page(site: FakeSite, driver: FakeDriver) -> El:
    def accept(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["cookies_accepted"] = True

    def saved(section: str) -> Any:
        def save(s: FakeSite, el: El, d: FakeDriver) -> None:
            s.state.setdefault("saved", []).append(section)
        return save

    main = El("main", "Settings").add(
        El("heading", "Settings"),
        El("region", "Profile").add(
            El("textbox", "Display name", key="display_name"),
            El("button", "Save", key="save-profile", attrs={"data-testid": "save-profile"}, on_click=saved("profile")),
        ),
        El("region", "Notifications").add(
            El("checkbox", "Email me", key="email_me", attrs={"aria-checked": "false"}),
            El("button", "Save", key="save-notifications", attrs={"data-testid": "save-notifications"},
               on_click=saved("notifications")),
        ),
        El("region", "Security").add(
            El("textbox", "Password", key="password", attrs={"type": "password"}),
            El("button", "Show password", key="show-password", attrs={"data-size": "0"}),
        ),
        El("group", "Danger zone", attrs={"data-opacity": "0"}).add(
            El("button", "Delete account", key="delete-account", attrs={"disabled": "true"}),
        ),
    )
    root = El("document", "Settings").add(main)
    if not site.state.get("cookies_accepted"):
        root.add(El("dialog", "Cookies", attrs={"data-overlay": BANNER}).add(
            El("text", text="This site uses cookies."),
            El("button", "Accept", key="accept-cookies", on_click=accept),
        ))
    return root


def _ancestors(el: El) -> list[El]:
    out, cur = [], el.parent
    while cur is not None:
        out.append(cur)
        cur = cur.parent
    return out


def _named(el: El) -> str:
    return f'{el.role} "{el.name}"' if el.name else el.role


def _all(root: El) -> list[El]:
    out, stack = [], [root]
    while stack:
        node = stack.pop()
        out.append(node)
        stack.extend(reversed(node.children))
    return out


def _hidden(el: El, box: tuple[int, int, int, int] | None, height: int) -> str | None:
    for node in [el, *_ancestors(el)]:
        if node.attrs.get("data-opacity") == "0":
            return "transparent: opacity 0 on " + ("itself" if node is el else _named(node))
    if box is None:
        return "off screen (below the view; browser_act scroll brings it in)"
    if box[2] < 1 or box[3] < 1:
        return "zero size"
    if box[1] >= height:
        return "off screen (below the view; browser_act scroll brings it in)"
    return None


def _on_top(el: El, root: El, box: tuple[int, int, int, int], boxes: dict[int, Any],
            refs: dict[str, El]) -> dict[str, Any]:
    cx, cy = box[0] + box[2] / 2, box[1] + box[3] / 2
    mine = {id(a) for a in _ancestors(el)}
    for node in reversed(_all(root)):  # later is on top, as render_page draws it
        rect = node.attrs.get("data-overlay")
        if not rect or node is el or id(node) in mine or el in _all(node):
            continue
        x, y, w, h = (int(v) for v in rect.split(","))
        if x <= cx < x + w and y <= cy < y + h:
            ref = next((r for r, e in refs.items() if e is node), None)
            return {"kind": "covers", "role": node.role, "name": node.name, "tag": node.role, "ref": ref}
    return {"self": True}


def element_facts(driver: FakeDriver, el: El, boxes: dict[int, tuple[int, int, int, int]],
                  refs: dict[str, El], *, height: int, width: int, max_text: int = 200,
                  max_attrs: int = 12, attr_chars: int = 80) -> dict[str, Any]:
    """The facts browser_inspect shows for one element of the fake tab."""
    box = boxes.get(id(el))
    hidden = _hidden(el, box, height)
    sensitive = el.attrs.get("type") == "password"
    value = None if sensitive or el.role != "textbox" else driver.values.get(el.key or el.name, "")
    attrs = {k: v[:attr_chars] for k, v in list(el.attrs.items())[:max_attrs]
             if not (k == "value" and sensitive)}
    return {
        "tag": el.role, "box": list(box) if box else None, "viewport": [width, height], "hidden": hidden,
        "top": None if hidden or box is None else _on_top(el, driver.root, box, boxes, refs),
        "enabled": el.attrs.get("disabled") != "true" and el.attrs.get("aria-disabled") != "true",
        "focused": False, "editable": el.role == "textbox", "sensitive": sensitive,
        "value": value[:max_text] if isinstance(value, str) else None,
        "text": (own_text(el) or ("" if el.role == "textbox" else el.name))[:max_text], "attrs": attrs,
        "checked": el.attrs.get("aria-checked") == "true" if el.role == "checkbox" else None, "pointer": None,
    }
