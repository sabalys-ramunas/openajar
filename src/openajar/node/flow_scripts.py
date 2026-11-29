"""The read-only scripts the flow driver runs in the page: element paths in the composed DOM tree
(shadow roots included), roles and names, element state and the ancestors a recorded locator
anchors on. They never mark or change the page.
"""

from __future__ import annotations

# ---------------------------------------------------------------- browser scripts (read only)

# Path of an element in the composed tree: child indexes from the document down, with -1 for
# a step into a shadow root. Stable while the DOM does not change; never stored on the page.
_PATH_FN = """
const pathOf = (el) => {
  const p = [];
  let n = el;
  while (n) {
    const parent = n.parentNode;
    if (!parent) break;
    p.push(Array.prototype.indexOf.call(parent.childNodes, n));
    if (parent.nodeType === 11 && parent.host) { p.push(-1); n = parent.host; } else { n = parent; }
  }
  return p.reverse().join('/');
};
"""

PATHS_JS = "(els) => { " + _PATH_FN + " return els.map(pathOf); }"
ATTR_ROWS_JS = "(els, name) => { " + _PATH_FN + " return els.map((e) => [pathOf(e), e.getAttribute(name)]); }"
# The same rows up to a limit, read in the page so that the rest never cross to the node.
LIMITED_ROWS_JS = "(els, {limit, chars, name}) => { " + _PATH_FN + """
  const rows = [];
  let size = 0;
  for (const el of els) {
    if (rows.length >= limit || size >= chars) break;
    const row = [pathOf(el), name ? el.getAttribute(name) : null];
    size += row[0].length + (row[1] || '').length;
    rows.push(row);
  }
  return rows;
}"""
PATH_JS = "(el) => { " + _PATH_FN + " return pathOf(el); }"

# The ARIA role of an element found by CSS: the explicit role, else the implicit one for the tags
# that matter as anchors and targets (role-matched elements take the role from Playwright).
ROLE_JS = """
(el) => {
  const explicit = (el.getAttribute('role') || '').trim().split(/\\s+/)[0];
  if (explicit) return explicit.toLowerCase();
  const tag = el.localName;
  const named = () => el.hasAttribute('aria-label') || el.hasAttribute('aria-labelledby') || el.hasAttribute('title');
  const sectioned = () => !!(el.parentElement && el.parentElement.closest('article, aside, main, nav, section'));
  switch (tag) {
    case 'a': case 'area': return el.hasAttribute('href') ? 'link' : '';
    case 'article': return 'article';
    case 'aside': return 'complementary';
    case 'button': return 'button';
    case 'dialog': return 'dialog';
    case 'details': case 'fieldset': case 'optgroup': return 'group';
    case 'footer': return sectioned() ? '' : 'contentinfo';
    case 'header': return sectioned() ? '' : 'banner';
    case 'form': return named() ? 'form' : '';
    case 'h1': case 'h2': case 'h3': case 'h4': case 'h5': case 'h6': return 'heading';
    case 'img': return el.getAttribute('alt') === '' ? 'presentation' : 'img';
    case 'input': {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (['button', 'submit', 'reset', 'image'].includes(t)) return 'button';
      if (t === 'checkbox' || t === 'radio') return t;
      if (t === 'range') return 'slider';
      if (t === 'number') return 'spinbutton';
      if (t === 'search') return el.hasAttribute('list') ? 'combobox' : 'searchbox';
      if (['email', 'tel', 'text', 'url', ''].includes(t)) return el.hasAttribute('list') ? 'combobox' : 'textbox';
      return '';
    }
    case 'li': return 'listitem';
    case 'main': return 'main';
    case 'nav': return 'navigation';
    case 'ol': case 'ul': case 'menu': return 'list';
    case 'option': return 'option';
    case 'p': return 'paragraph';
    case 'progress': return 'progressbar';
    case 'search': return 'search';
    case 'section': return named() ? 'region' : '';
    case 'select': return (el.multiple || el.size > 1) ? 'listbox' : 'combobox';
    case 'table': return 'table';
    case 'tr': return 'row';
    case 'td': return 'cell';
    case 'th': return 'columnheader';
    case 'textarea': return 'textbox';
    default: return el.isContentEditable ? 'textbox' : 'generic';
  }
}
"""

# The target's own state. `exclude` holds the paths of nested elements with the target's role:
# their text is not the target's. Password values are never read, only their length.
STATE_JS = """
(el, {exclude, maxText, maxAttrs}) => {
  """ + _PATH_FN + """
  const path = pathOf(el);
  const skip = new Set(exclude);
  const parts = [];
  const lineParts = [];   // the same text with its line breaks: br, block edges, pre-* newlines
  let size = 0;
  const push = (t, l) => { if (size < maxText) { parts.push(t); lineParts.push(l); size += t.length; } };
  const keepsBreaks = (st) => st.whiteSpace.startsWith('pre') || st.whiteSpace === 'break-spaces';
  const walk = (node, nodePath, visible, pre) => {
    const kids = node.childNodes;
    for (let i = 0; i < kids.length && size < maxText; i++) {
      const c = kids[i];
      if (c.nodeType === 3) { if (visible) push(c.data, pre ? c.data : c.data.replace(/\\s+/g, ' ')); continue; }
      if (c.nodeType !== 1) continue;
      const tag = c.localName;
      if (['script', 'style', 'template', 'noscript', 'textarea'].includes(tag)) continue;
      const cp = nodePath + '/' + i;
      if (skip.has(cp)) { push(' ', ' '); continue; }
      const st = getComputedStyle(c);
      if (st.display === 'none') continue;
      const block = tag === 'br' || !st.display.startsWith('inline');
      if (block) push(' ', '\\n');
      walk(c, cp, st.visibility === 'visible', keepsBreaks(st));
      if (block && tag !== 'br') push(' ', '\\n');
    }
    if (!kids.length && node.shadowRoot) walk(node.shadowRoot, nodePath + '/-1', visible, pre);
  };
  const rootStyle = getComputedStyle(el);
  walk(el, path, rootStyle.visibility === 'visible', keepsBreaks(rootStyle));
  const text = parts.join('').replace(/\\s+/g, ' ').trim();
  const lines = lineParts.join('');
  const attrs = {};
  for (const a of Array.from(el.attributes).slice(0, maxAttrs)) attrs[a.name] = a.value.slice(0, 500);
  const tag = el.localName;
  const type = (el.getAttribute('type') || '').toLowerCase();
  let value = null;
  let sensitive = false;
  if (tag === 'input') {
    if (type === 'password') { sensitive = true; attrs['value_length'] = String(el.value.length); }
    else if (type === 'file') value = Array.from(el.files || [], (f) => f.name).join(', ');
    else value = el.value;
    if (type === 'checkbox' || type === 'radio') attrs['checked'] = String(el.checked);
  } else if (tag === 'textarea') {
    value = el.value;
  } else if (tag === 'select') {
    value = Array.from(el.selectedOptions, (o) => (o.label || o.textContent || '').trim()).join(', ');
  } else if (el.isContentEditable) {
    value = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
  } else {
    value = el.getAttribute('value');
  }
  if (el.matches(':disabled')) attrs['disabled'] = 'true';
  return {path, text, lines, value, attrs, sensitive};
}
"""

_IS_CONNECTED_JS = "(el) => el.isConnected"

_UPLOAD_KIND_JS = """
(el) => {
  const r = el.getBoundingClientRect();
  const st = getComputedStyle(el);
  return {
    fileInput: el.localName === 'input' && (el.getAttribute('type') || '').toLowerCase() === 'file',
    visible: r.width >= 2 && r.height >= 2 && st.visibility === 'visible' && st.display !== 'none',
  };
}
"""

# Anchor-capable ancestors of an element, nearest first, with their name from the author
# (aria-labelledby, aria-label, title): the only names these container roles can have.
_ANCESTORS_JS = """
(el, roles) => {
  """ + _PATH_FN + """
  const roleOf = """ + ROLE_JS.strip() + """;
  const clean = (t) => (t || '').replace(/\\s+/g, ' ').trim();
  const out = [];
  let n = el.parentElement || (el.parentNode && el.parentNode.host);
  while (n && n.nodeType === 1 && n !== document.documentElement && n !== document.body) {
    const role = roleOf(n);
    if (roles.includes(role)) {
      let name = '';
      const ids = n.getAttribute('aria-labelledby');
      if (ids) {
        const root = n.getRootNode();
        name = clean(ids.split(/\\s+/).map((id) => {
          const ref = root.getElementById ? root.getElementById(id) : document.getElementById(id);
          return ref ? ref.textContent : '';
        }).join(' '));
      }
      if (!name) name = clean(n.getAttribute('aria-label'));
      if (!name) name = clean(n.getAttribute('title'));
      out.push({role, name, path: pathOf(n)});
    }
    n = n.parentElement || (n.parentNode && n.parentNode.host);
  }
  return out;
}
"""


_STABLE_ATTRS_JS = """
(el) => ({id: el.id || '', testid: el.getAttribute('data-testid') || '', name: el.getAttribute('name') || '',
          tag: el.localName})
"""


# What is on top at the failed target's centre (or at the page's centre when the target is not there): the
# outermost positioned layer above that point which does not hold the target, at least 5% of the view (with
# no target: fixed, raised by z-index and a quarter of the view, so a layout panel is never named), with
# the close-like elements inside it (own text, aria-label or title matching `words`, any tag: a page's
# "Close" is often a paragraph). Each as a CSS path the page itself checked unique. None when nothing
# positioned covers the point. Read only; for the rescue brief (openajar.node.locate.cover_blocker).
COVER_JS = """
([target, words]) => {
  """ + _PATH_FN + """
  const re = new RegExp(words, 'i');
  const vw = window.innerWidth, vh = window.innerHeight;
  const up = (n) => n.parentElement || (n.parentNode && n.parentNode.host) || null;
  const holds = (o, i) => { for (let n = i; n; n = up(n)) if (n === o) return true; return false; };
  const clean = (t) => (t || '').replace(/\\s+/g, ' ').trim();
  const roleOf = """ + ROLE_JS.strip() + """;
  let x = vw / 2, y = vh / 2;
  if (target) {
    const r = target.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) {
      x = Math.min(Math.max(r.left + r.width / 2, 0), vw - 1);
      y = Math.min(Math.max(r.top + r.height / 2, 0), vh - 1);
    }
  }
  let hit = document.elementFromPoint(x, y);
  while (hit && hit.shadowRoot) { const d = hit.shadowRoot.elementFromPoint(x, y); if (!d || d === hit) break; hit = d; }
  if (!hit || (target && holds(target, hit))) return null;
  // with the target on the page, anything positioned that sits over it; with no target, only what floats
  // over the whole page (fixed, raised, a quarter of the view), never a layout panel at the centre
  const floats = (s, r) => target ? ['fixed', 'absolute', 'sticky'].includes(s.position) && r.width * r.height >= 0.05 * vw * vh
    : s.position === 'fixed' && (parseInt(s.zIndex, 10) || 0) > 0 && r.width * r.height >= 0.25 * vw * vh;
  let layer = null;
  for (let n = hit; n && n !== document.body && n !== document.documentElement; n = up(n)) {
    if (target && holds(n, target)) break;
    if (floats(getComputedStyle(n), n.getBoundingClientRect())) layer = n;
  }
  if (!layer) return null;
  const unique = (sel) => { try { return document.querySelectorAll(sel).length === 1; } catch (e) { return false; } };
  const cssOf = (el) => {
    const parts = [];
    for (let n = el; n && n.nodeType === 1 && n !== document.documentElement; n = n.parentElement) {
      if (n.id && unique('#' + CSS.escape(n.id))) { parts.unshift('#' + CSS.escape(n.id)); break; }
      const same = n.parentElement ? Array.from(n.parentElement.children).filter((c) => c.localName === n.localName) : [];
      parts.unshift(same.length > 1 ? n.localName + ':nth-of-type(' + (same.indexOf(n) + 1) + ')' : n.localName);
    }
    const sel = parts.join(' > ');
    return unique(sel) ? sel : null;
  };
  const close = [];
  for (const el of layer.querySelectorAll('*')) {
    if (close.length >= 4) break;
    const own = clean(Array.from(el.childNodes).filter((c) => c.nodeType === 3).map((c) => c.textContent).join(' '));
    const text = clean(el.getAttribute('aria-label') || el.getAttribute('title') || own).slice(0, 40);
    if (!text || !re.test(text)) continue;
    const r = el.getBoundingClientRect();
    const css = cssOf(el);
    if (r.width > 0 && r.height > 0 && css) close.push({text, css});
  }
  const css = cssOf(layer);
  if (!css) return null;
  return {role: roleOf(layer), name: clean(layer.getAttribute('aria-label') || '').slice(0, 80), tag: layer.localName,
          text: clean(layer.innerText || layer.textContent).slice(0, 80), css, path: pathOf(layer), close};
}
"""


# How a person would reach this element: "unseen" (no size, hidden, transparent, or wholly outside the document:
# left: -9999px), "covered" (something else is on top at its middle and takes the click) or "ok" (also when its
# middle is off the viewport: a click scrolls it into view first). Read only.
REACH_JS = """
(el) => {
  const r = el.getBoundingClientRect();
  // a box of a pixel or two, as a visually hidden element is made (review 3, item 15)
  if (r.width < 3 || r.height < 3) return "unseen";
  // nearly transparent or hidden, on the element or any ancestor (opacity and filter: opacity() multiply down the
  // tree, across shadow roots)
  let alpha = 1;
  const filtered = (f) => {
    const m = /opacity\\(\\s*([\\d.]+)(%?)\\s*\\)/.exec(f || "");
    return m ? Number(m[1]) / (m[2] ? 100 : 1) : 1;
  };
  for (let n = el; n && n.nodeType === 1; n = n.parentElement || (n.getRootNode() && n.getRootNode().host)) {
    const s = getComputedStyle(n);
    if (s.visibility === "hidden" || s.display === "none") return "unseen";
    alpha *= Number(s.opacity) * filtered(s.filter);
    // clipped to nothing: clip: rect(0 0 0 0) or a clip-path that leaves no area
    const clip = (s.clip || "").replace(/\\s+/g, "");
    if (/^rect\\(0(px)?,?0(px)?,?0(px)?,?0(px)?\\)$/.test(clip)) return "unseen";
    const path = s.clipPath || "";
    if (/inset\\(\\s*(50%|100%)/.test(path) || /circle\\(\\s*0/.test(path) || /polygon\\(\\s*0(px)?\\s+0(px)?\\s*\\)/.test(path))
      return "unseen";
  }
  if (alpha < 0.1) return "unseen";
  const st = getComputedStyle(el);
  if (st.visibility === "hidden" || Number(st.opacity) === 0) return "unseen";
  const d = document.documentElement, b = document.body;
  const dw = Math.max(d.scrollWidth, b ? b.scrollWidth : 0), dh = Math.max(d.scrollHeight, b ? b.scrollHeight : 0);
  const x = r.left + scrollX, y = r.top + scrollY;
  if (x + r.width <= 0 || y + r.height <= 0 || x >= dw || y >= dh) return "unseen";
  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
  if (cx < 0 || cy < 0 || cx > innerWidth || cy > innerHeight) return "ok";
  // contains across shadow roots: document.elementFromPoint answers a shadow root's host (P6)
  const holds = (a, n) => { for (let x = n; x; x = x.parentNode || x.host) if (x === a) return true; return false; };
  const mine = (n) => n === el || holds(el, n) || holds(n, el);
  const top = (el.getRootNode().elementFromPoint ? el.getRootNode() : document).elementFromPoint(cx, cy);
  if (top && !mine(top)) return "covered";
  // a layer that takes no clicks (pointer-events: none) but hides it (P7): every element at the point, layers that
  // take no clicks included, read top down until the element; an opaque one above it means a person sees none of it
  const hitter = el.getRootNode().elementsFromPoint ? el.getRootNode() : document;
  const lift = document.createElement("style");
  lift.textContent = "*{pointer-events:auto !important}";
  let stack = [];
  try {
    (document.head || document.documentElement).appendChild(lift);
    stack = hitter.elementsFromPoint(cx, cy);
  } catch (e) { stack = []; } finally { lift.remove(); }
  const opaque = (n) => {
    const s = getComputedStyle(n);
    if (s.visibility === "hidden" || Number(s.opacity) * filtered(s.filter) < 0.5) return false;
    if (["IMG", "VIDEO", "CANVAS", "IFRAME"].includes(n.tagName) || (s.backgroundImage || "none") !== "none") return true;
    const m = /rgba?\\(([^)]+)\\)/.exec(s.backgroundColor || "");
    if (!m) return false;
    const parts = m[1].split(/[ ,\\/]+/).filter(Boolean);
    return parts.length < 4 || Number(parts[3]) >= 0.5;
  };
  for (const n of stack) {
    if (mine(n)) break;
    if (opaque(n)) return "unseen";
  }
  return "ok";
}
"""


# What kind of control this is, past its role: "file" for a file input, or a button, label or link wired to one
# (it holds one, it is its label, or it names one by `for` or aria-controls), "submit" for a form's submitter, else
# "". Read only.
KIND_JS = """
(el) => {
  const file = (e) => !!e && e.localName === "input" && (e.getAttribute("type") || "").toLowerCase() === "file";
  if (file(el) || (el.querySelector && el.querySelector("input[type=file]"))) return "file";
  if (el.localName === "label" && file(el.control)) return "file";
  const label = el.closest && el.closest("label");
  if (label && file(label.control)) return "file";
  for (const a of ["for", "aria-controls"]) {
    const id = el.getAttribute(a);
    if (id && file(document.getElementById(id))) return "file";
  }
  // a submitter of a form (rescue's `control` check): a submit button, or an input of type submit or image
  const t = (el.getAttribute("type") || "").toLowerCase();
  const form = (() => { try { return el.form || null; } catch (e) { return null; } })();
  if (form && ((el.localName === "button" && (t === "" || t === "submit")) ||
               (el.localName === "input" && (t === "submit" || t === "image")))) return "submit";
  return "";
}
"""

