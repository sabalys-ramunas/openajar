"""What a rescue reads of the commit's form on a real page (docs/design/rescue.md 13, round 7's R7.1, R7.2 and R7.4):
a mixin of PlaywrightFlowDriver, as runner.fake_requests is the fake driver's.

`form_state(locator, exclude)`: for the form (or dialog) around the element `locator` finds, or that element when it
is one, each control's state (a field's value, checked and selected state, a toggle's pressed state, a menu
button's label, every hidden field's value, the form's action), leaving out the elements `exclude` finds (the
flow's own inputs), across open shadow roots; and how many visible controls there send it (a form's submitters, and
buttons named to post, schedule or pay: core.action_words.sends). A password's value is never read. Read only.

`settle()`: wait for the page to go quiet before a side tab reads a readback (R7.4: a list a script builds after
the page loads is read once it is there).
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

from openajar.core.locator import Locator

SETTLE_MS = 5000  # at most this long for the page's requests to stop, before a side tab reads (R7.4)
SETTLE_AFTER_S = 0.3  # and this much more, for a script that renders from what it fetched
FORM_TIMEOUT_MS = 5000

FORM_JS = """
(el, [skip, words]) => {
  const root = (el.matches && el.matches("form,dialog,[role=dialog],[role=form]")) ? el
    : (el.form || (el.closest && el.closest("form,dialog,[role=dialog],[role=form]")) || el);
  const all = [];
  const walk = (r) => {
    for (const n of r.querySelectorAll("*")) {
      if (all.length > 600) return;
      all.push(n);
      if (n.shadowRoot) walk(n.shadowRoot);
    }
  };
  walk(root);
  const clean = (t) => (t || "").replace(/\\s+/g, " ").trim();
  const label = (n) => clean(n.getAttribute("aria-label") || n.innerText || n.value || "");
  const said = (t) => {
    t = " " + clean(t).toLowerCase() + " ";
    return words.some((w) => {
      const at = t.indexOf(w);
      if (at < 0) return false;
      const ok = (c) => !/[\\p{L}\\p{N}]/u.test(c);
      return ok(t[at - 1] || " ") && ok(t[at + w.length] || " ");
    });
  };
  const seen = (n) => {
    const r = n.getBoundingClientRect(), s = getComputedStyle(n);
    return r.width >= 3 && r.height >= 3 && s.visibility !== "hidden" && s.display !== "none" &&
      r.right > 0 && r.bottom > 0;
  };
  const choices = ["checkbox", "radio", "switch", "option", "tab", "menuitemradio", "menuitemcheckbox", "combobox",
                   "listbox", "slider", "spinbutton"];
  const controls = {}, sending = [];
  if (root.localName === "form") controls["form:action"] = (root.getAttribute("method") || "get") + " " + (root.action || "");
  all.forEach((n, i) => {
    const tag = n.localName, role = (n.getAttribute("role") || "").toLowerCase();
    const type = (n.getAttribute("type") || "").toLowerCase();
    const button = tag === "button" || role === "button" || (tag === "input" && ["submit", "image", "button"].includes(type));
    const submits = (tag === "button" && n.form && (type === "" || type === "submit")) ||
      (tag === "input" && (type === "submit" || type === "image"));
    if (button && seen(n) && (submits || said(label(n)))) sending.push(label(n));
    if (skip.includes(n)) return;
    const key = n.getAttribute("name") ? tag + ":" + n.getAttribute("name") : n.id ? "#" + n.id : tag + ":" + role + ":" + i;
    if (tag === "input" && type === "hidden") { controls["hidden:" + (n.name || n.id || i)] = n.value; return; }
    if (tag === "input" || tag === "textarea" || tag === "select") {
      if (type === "password" || type === "file" || submits || type === "button") return;
      const st = {value: n.value};
      if (type === "checkbox" || type === "radio") st.checked = n.checked;
      if (tag === "select") st.selected = Array.from(n.selectedOptions || []).map((o) => o.value);
      controls[key] = JSON.stringify(st);
      return;
    }
    if (choices.includes(role)) {
      controls[key] = JSON.stringify(["aria-checked", "aria-selected", "aria-pressed", "aria-valuenow"]
        .map((a) => n.getAttribute(a)));
      return;
    }
    if (button && (n.hasAttribute("aria-pressed") || n.hasAttribute("aria-haspopup")))
      controls[key] = JSON.stringify([n.getAttribute("aria-pressed"), label(n)]);
  });
  return {controls, submits: sending.length, sending: sending.slice(0, 8)};
}
"""


def _send_words() -> list[str]:
    from openajar.core.action_words import COMMITS, MONEY, SCHEDULES, normal

    return sorted({normal(w) for table in (COMMITS, MONEY, SCHEDULES) for ws in table.values() for w in ws})


class FormReads:
    """PlaywrightFlowDriver's form reads (the module docstring)."""

    page: Any

    async def settle(self) -> None:
        with suppress(Exception):
            await self.page.wait_for_load_state("networkidle", timeout=SETTLE_MS)
        await asyncio.sleep(SETTLE_AFTER_S)

    async def form_state(self, locator: Locator, exclude: list[Locator] | None = None) -> dict[str, Any] | None:
        self_: Any = self
        try:
            target = await self_._resolve_one(locator, limited=True)
        except Exception:  # noqa: BLE001 - an anchor that is not one element is no form
            return None
        skip: list[Any] = []
        for loc in exclude or []:
            with suppress(Exception):
                for m in await self_._resolve_all(loc, limited=True):
                    handle = await m.loc.element_handle(timeout=FORM_TIMEOUT_MS)
                    if handle is not None:
                        skip.append(handle)
        got = await target.loc.evaluate(FORM_JS, [skip, _send_words()], timeout=FORM_TIMEOUT_MS)
        return got if isinstance(got, dict) else None
