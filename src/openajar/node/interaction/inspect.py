"""Reads for browser_find, browser_inspect and flow_probe (openajar.node.debug_tools): the page's
whole accessibility tree with a ref on every node, and one element's facts (visible or not and
why, enabled, focused, what is on top of it, its box, value, text and attributes).

Both only read. The tree is Playwright's AI snapshot, which keeps an element's ref while its role
and name stay the same, so the refs an agent already holds keep working (snapshot.py). The facts
script runs in Camoufox's isolated world; a password field's value is never read, only that it is
one, and neither is a field whose autocomplete says it holds a one-time code or a card's number.
"""

from __future__ import annotations

from typing import Any

from openajar.node.flow_scripts import _PATH_FN, PATH_JS, ROLE_JS
from openajar.node.interaction.dialogs import _DialogOpened, _pending_error, dialog_guard
from openajar.node.interaction.pages import _url_of
from openajar.node.interaction.urls import normalize_ref, ref_matches

Page = Any

TREE_TIMEOUT_MS = 15_000
FACTS_TIMEOUT_MS = 3_000
PATH_CHECKS = 8  # refs read to find which one is the element on top

# One element's facts. `top` is the element at the centre of its box: itself (or inside it), an
# ancestor that takes the pointer, or what covers it, given as the outermost layer that does not
# hold the element, narrowed to a dialog in that layer, else the first element with a role.
FACTS_JS = """
(el, {maxText, maxAttrs, attrChars}) => {
  """ + _PATH_FN + """
  const roleOf = """ + ROLE_JS.strip() + """;
  const clean = (t) => (t || '').replace(/\\s+/g, ' ').trim();
  const tagOf = (n) => n.localName + (n.id ? '#' + n.id : '') +
    Array.from(n.classList || []).slice(0, 2).map((c) => '.' + c).join('');
  const nameOf = (n) => {
    const ids = n.getAttribute('aria-labelledby');
    if (ids) {
      const root = n.getRootNode();
      const t = clean(ids.split(/\\s+/).map((id) => {
        const r = root.getElementById ? root.getElementById(id) : document.getElementById(id);
        return r ? r.textContent : '';
      }).join(' '));
      if (t) return t.slice(0, 80);
    }
    return clean(n.getAttribute('aria-label') || n.getAttribute('title') || n.getAttribute('alt') ||
                 (['dialog', 'alertdialog', 'region', 'form', 'group'].includes(roleOf(n)) ? '' : n.textContent)).slice(0, 80);
  };
  const up = (n) => n.parentElement || (n.parentNode && n.parentNode.host) || null;
  const holds = (outer, inner) => { for (let n = inner; n; n = up(n)) if (n === outer) return true; return false; };
  const r = el.getBoundingClientRect();
  const vw = window.innerWidth, vh = window.innerHeight;
  let hidden = null;
  const st = getComputedStyle(el);
  for (let n = el; n && n.nodeType === 1; n = up(n)) {
    const s = n === el ? st : getComputedStyle(n);
    const who = n === el ? 'itself' : tagOf(n);
    if (s.display === 'none') { hidden = 'display none on ' + who; break; }
    if (s.visibility === 'hidden' || s.visibility === 'collapse') { hidden = 'visibility hidden on ' + who; break; }
    if (parseFloat(s.opacity) === 0) { hidden = 'transparent: opacity 0 on ' + who; break; }
    if (n !== el && s.overflow !== 'visible') {
      const pr = n.getBoundingClientRect();
      if (pr.width < 1 || pr.height < 1 || r.right <= pr.left || r.left >= pr.right || r.bottom <= pr.top || r.top >= pr.bottom) {
        hidden = 'clipped by ' + tagOf(n) + ' (overflow ' + s.overflow + ')'; break;
      }
    }
  }
  if (!hidden && (r.width < 1 || r.height < 1)) hidden = 'zero size';
  if (!hidden && (r.bottom <= 0 || r.right <= 0 || r.top >= vh || r.left >= vw)) {
    hidden = 'off screen (' + (r.top >= vh ? 'below' : r.bottom <= 0 ? 'above' : 'beside') + ' the view; browser_act scroll brings it in)';
  }
  let top = null;
  if (!hidden) {
    const cx = Math.min(Math.max(r.left + r.width / 2, 0), vw - 1), cy = Math.min(Math.max(r.top + r.height / 2, 0), vh - 1);
    let hit = document.elementFromPoint(cx, cy);
    while (hit && hit.shadowRoot) { const deeper = hit.shadowRoot.elementFromPoint(cx, cy); if (!deeper || deeper === hit) break; hit = deeper; }
    if (!hit) top = null;
    else if (holds(el, hit)) top = {self: true};
    else if (holds(hit, el)) top = {kind: 'under', role: roleOf(hit), name: nameOf(hit), tag: tagOf(hit), path: pathOf(hit)};
    else {
      const chain = [hit];
      let layer = hit;
      while (up(layer) && !holds(up(layer), el)) { layer = up(layer); chain.push(layer); }
      const modal = (n) => ['dialog', 'alertdialog'].includes(roleOf(n)) || n.getAttribute('aria-modal') === 'true';
      const roled = (n) => !['', 'generic', 'none', 'presentation'].includes(roleOf(n));
      const pick = chain.find(modal) || chain.find(roled) || layer;
      top = {kind: 'covers', role: roleOf(pick), name: nameOf(pick), tag: tagOf(pick), path: pathOf(pick)};
    }
  }
  const tag = el.localName;
  const type = (el.getAttribute('type') || '').toLowerCase();
  const auto = (el.getAttribute('autocomplete') || '').toLowerCase();
  const sensitive = type === 'password' || /one-time-code|cc-number|cc-csc|cc-exp|current-password|new-password/.test(auto);
  let value = null;
  if (!sensitive) {
    if (tag === 'input' && type === 'file') value = Array.from(el.files || [], (f) => f.name).join(', ');
    else if (tag === 'input' && (type === 'checkbox' || type === 'radio')) value = null;
    else if (tag === 'input' || tag === 'textarea') value = el.value;
    else if (tag === 'select') value = Array.from(el.selectedOptions, (o) => clean(o.label || o.textContent)).join(', ');
    else if (el.isContentEditable) value = clean(el.innerText || el.textContent);
  }
  const attrs = {};
  let count = 0;
  for (const a of Array.from(el.attributes)) {
    if (a.name === 'style' || a.name === 'class' || (a.name === 'value' && sensitive)) continue;
    if (count++ >= maxAttrs) break;
    attrs[a.name] = a.value.slice(0, attrChars);
  }
  const disabled = el.matches(':disabled') || el.getAttribute('aria-disabled') === 'true' ||
    !!el.closest('fieldset:disabled, [inert]');
  let active = document.activeElement;
  while (active && active.shadowRoot && active.shadowRoot.activeElement) active = active.shadowRoot.activeElement;
  return {
    tag: tagOf(el), box: [r.left, r.top, r.width, r.height].map(Math.round), viewport: [vw, vh], hidden, top,
    enabled: !disabled, focused: active === el, editable: el.isContentEditable || ['input', 'textarea', 'select'].includes(tag),
    sensitive, value: value === null ? null : String(value).slice(0, maxText),
    text: clean(el.innerText || el.textContent).slice(0, maxText), attrs,
    checked: (tag === 'input' && (type === 'checkbox' || type === 'radio')) ? !!el.checked : null,
    pointer: st.pointerEvents === 'none' ? 'none' : null,
  };
}
"""


class InspectMixin:
    """PlaywrightInteraction's reads for the debugging tools."""

    _race: Any

    async def tree(self, page: Page) -> tuple[str, str]:
        """(url, the page's AI snapshot with a ref on every node). Refs of unchanged elements stay
        the ones the agent holds. A page frozen by a dialog raises dialog_pending."""
        guard = dialog_guard(page)
        if guard is not None and (open_dialog := guard.pending_on(page)) is not None:
            raise _pending_error(open_dialog, "read the page")
        try:
            raw = await self._race(page, page.aria_snapshot(mode="ai", timeout=TREE_TIMEOUT_MS), guard)
        except _DialogOpened as opened:
            raise _pending_error(opened.dialog, "read the page") from None
        return _url_of(page), raw or ""

    async def element_facts(self, page: Page, ref: str, *, max_text: int = 200, max_attrs: int = 12,
                            attr_chars: int = 80) -> dict[str, Any] | None:
        """One element's facts (FACTS_JS), or None when the ref matches nothing."""
        target = page.locator(f"aria-ref={normalize_ref(ref)}")
        if await ref_matches(target) != 1:
            return None
        guard = dialog_guard(page)
        try:
            return await self._race(page, target.evaluate(FACTS_JS, {"maxText": max_text, "maxAttrs": max_attrs,
                                                                     "attrChars": attr_chars},
                                                          timeout=FACTS_TIMEOUT_MS), guard)
        except _DialogOpened as opened:
            raise _pending_error(opened.dialog, "inspect an element") from None

    async def ref_for_path(self, page: Page, path: str, refs: list[str]) -> str | None:
        """Which of `refs` (best guesses first) is the element at `path`, reading at most PATH_CHECKS."""
        for ref in refs[:PATH_CHECKS]:
            if await _path_of(page, ref) == path:
                return ref
        return None


async def _path_of(page: Page, ref: str) -> str | None:
    target = page.locator(f"aria-ref={ref}")
    try:
        return await target.evaluate(PATH_JS, timeout=FACTS_TIMEOUT_MS) if await target.count() == 1 else None
    except Exception:  # noqa: BLE001 - a ref that went stale is simply not this one
        return None
