"""Where a flow's CSS selectors are in an outline, for a rescued run's recording (runner.trail.mark_css): the
outline's line of the one element each selector finds on the page now, so the replay of the recording
(runner.flowtest) finds that element by the same CSS as the run did.

An outline keeps refs on the lines an agent can act on only, so an element with a ref is placed by its ref
(the element at the ref's path is the one the selector found); one with none (a paragraph, a badge) by its
text, when exactly one line without a ref says that text, or else by the nearest line with a ref whose element
holds it and says the same text (a count shown inside a link). Read only: nothing on the page is touched.
"""

from __future__ import annotations

from contextlib import suppress
from typing import Any

from openajar.node.flow_match import _norm, inside
from openajar.node.flow_scripts import PATH_JS, ROLE_JS
from openajar.node.snapshot import OutlineLine, parse_line

MAX_SELECTORS = 12  # selectors marked on one page
# the role an outline gives a field ARIA names none for: a password box reads `textbox` in Playwright's outline
_OUTLINE_ROLE_JS = "(el) => (el.localName === 'input' && (el.type || '').toLowerCase() === 'password') ? 'textbox' : ''"
MAX_PROBES = 8      # lines with a ref whose element is read, a selector
EVAL_MS = 3000


def line_text(raw: str, line: OutlineLine) -> str:
    """A line's name and the text after it, as one string (a text line's text)."""
    if line.role is None:
        body = raw.strip().removeprefix("- ")
        return _norm(body.removeprefix("text:").strip().strip('"')) if not body.startswith("/") else ""
    tail = raw[line.attrs_span[1]:] if line.attrs_span is not None else ""
    tail = tail[1:].strip().strip('"') if tail.startswith(":") else ""
    return _norm(" ".join(x for x in (line.name or "", tail) if x))


def _probe_order(lines: list[str], parsed: list[OutlineLine], role: str, text: str) -> list[int]:
    def score(i: int) -> int:
        words = line_text(lines[i], parsed[i])
        return (2 if role and parsed[i].role == role else 0) + (1 if words and text and (words in text or text in words) else 0)

    reffed = [i for i, p in enumerate(parsed) if p.ref and score(i)]
    return sorted(reffed, key=lambda i: (-score(i), i))[:MAX_PROBES]


async def _path_of(page: Any, ref: str) -> str | None:
    node = page.locator(f"aria-ref={ref}")
    if await node.count() != 1:
        return None
    return str(await node.evaluate(PATH_JS, timeout=EVAL_MS))


async def line_of(page: Any, lines: list[str], parsed: list[OutlineLine], css: str) -> int | None:
    return await element_line(page, lines, parsed, page.locator("css=" + css))


async def locator_lines(page: Any, outline: str, targets: list[Any]) -> list[int | None]:
    """The outline's line of each element (Playwright locators that each resolve to one), or None: what a rescue's
    element checks read, placed by the browser rather than by matching names on the outline."""
    lines = outline.splitlines()
    parsed = [parse_line(raw) for raw in lines]
    out: list[int | None] = []
    for target in targets[:MAX_SELECTORS]:
        found = None
        with suppress(Exception):  # an element the page cannot place is not placed
            found = await element_line(page, lines, parsed, target)
        out.append(found)
    return out


async def element_line(page: Any, lines: list[str], parsed: list[OutlineLine], target: Any) -> int | None:
    if await target.count() != 1:
        return None
    path = str(await target.evaluate(PATH_JS, timeout=EVAL_MS))
    role = str(await target.evaluate(ROLE_JS, timeout=EVAL_MS) or "") or str(
        await target.evaluate(_OUTLINE_ROLE_JS, timeout=EVAL_MS) or "")
    text = _norm(str(await target.text_content(timeout=EVAL_MS) or ""))[:200]
    for i in _probe_order(lines, parsed, role, text):
        if await _path_of(page, parsed[i].ref or "") == path:
            return i
    if not text:
        return None
    plain = [i for i, p in enumerate(parsed) if not p.ref and line_text(lines[i], p) == text]
    if len(plain) == 1:
        return plain[0]
    holders = [i for i, p in enumerate(parsed) if p.ref and line_text(lines[i], p).endswith(text)]
    for i in reversed(holders[:MAX_PROBES]):  # the innermost that holds it comes last in page order
        held = await _path_of(page, parsed[i].ref or "")
        if held is not None and inside(held, path):
            return i
    return None


async def css_lines(page: Any, outline: str, selectors: list[str]) -> dict[str, int]:
    """{selector: the outline's line index (outline.splitlines()) of the element it finds}."""
    lines = outline.splitlines()
    parsed = [parse_line(raw) for raw in lines]
    out: dict[str, int] = {}
    for css in selectors[:MAX_SELECTORS]:
        with suppress(Exception):  # a selector the page cannot place marks nothing
            found = await line_of(page, lines, parsed, css)
            if found is not None:
                out[css] = found
    return out
