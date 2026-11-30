"""What a real page says, read from the outline openajar gives (browser_navigate with snapshot="full", or
browser_snapshot): the result's JSON line, the header (`url:`, `title:`, `signal:`) and the accessibility
outline under it (`- role "name" [ref=e12]:`, `- /url: ...` under a link, `- text: ...`). Pure functions,
unit tested on small saved outlines (fixtures/real/), used by real_checks.py to grade the real-site tasks
against a fresh fetch made at grading time through the same account.

Every comparison folds both sides the same way (case, accents, quotes, punctuation), so "„Tai yra istorinė
diena“" in the outline and "Tai yra istorine diena" in an answer are the same words.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

# An element's line. A link's target is on its own line (`- /url: X`, Playwright's form) or, as the node's outline
# writes it since d90d29cb, after the attributes on the link's line: `link "Next" [ref=e3] -> /ok2`, quoted when
# it has special characters, then ":" when children follow, ": text", or a hint (openajar.node.snapshot._URL_RE).
LINE = re.compile(r'^(?P<pad>\s*)- (?P<role>[A-Za-z][\w-]*)(?: "(?P<name>(?:[^"\\]|\\.)*)")?(?P<attrs>(?: \[[^\]]*\])*)'
                  r'(?: -> (?P<href>"(?:[^"\\]|\\.)*"|\S+?)(?=:?\s*$|: | \(hint: ))?(?: \(hint: [^)]*\))?'
                  r'(?::(?: (?P<text>.*))?)?\s*$')
URL_LINE = re.compile(r"^(?P<pad>\s*)- /url: (?P<url>\S+)\s*$")
ATTR = re.compile(r"\[(\w+)(?:=([^\]]*))?\]")
HEADER = re.compile(r"^(url|title|signal|browser|snapshot|refs): ?(.*)$")
# 1 862 402 (spaces between thousands, as Polish and Lithuanian write them), else digits with dots and commas
NUMBER = re.compile(r"(?<![\w.,])\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?(?!\d)|(?<![\w.,])\d+(?:[.,]\d+)*")
NO_STORY = re.compile(r"^(vote|from|user|hide|flag|fave|reply|item|threads|submitted)\?")
WORD = re.compile(r"[^\W_]+", re.UNICODE)


@dataclass
class Node:
    role: str
    name: str = ""
    text: str = ""
    url: str | None = None
    attrs: dict[str, str] = field(default_factory=dict)
    depth: int = -1
    children: list[Node] = field(default_factory=list)

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def words(self) -> str:
        """Everything this node and its children say, in page order (names and texts, never addresses)."""
        parts = [p for n in self.walk() for p in (n.name, n.text) if p]
        out: list[str] = []
        for p in parts:   # a row's name repeats its cells: keep each piece once in a row
            if not out or p not in out[-1]:
                out.append(p)
        return " ".join(out)


@dataclass
class Page:
    """One fetched page: the result's JSON line (url, title, status, signal), the header and the outline."""
    url: str = ""
    title: str = ""
    status: int | None = None
    signal: str = ""
    root: Node = field(default_factory=lambda: Node("document"))

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname or ""


def _unquote(text: str) -> str:
    text = text.strip()
    if len(text) >= 2 and text[0] == text[-1] == '"':
        text = text[1:-1]
    return text.replace('\\"', '"')


def _target(value: str) -> str:
    """A link's target as written in the outline: YAML quotes one with special characters ("#")."""
    return _unquote(value[1:-1]) if len(value) >= 2 and value[0] == value[-1] == '"' else value


def parse(text: str) -> Page:
    """A tool result's text as a Page. Takes a bare outline too (no JSON line, no header)."""
    page = Page()
    lines = (text or "").splitlines()
    if lines and lines[0].startswith("{"):
        try:
            head = json.loads(lines[0])
        except ValueError:
            head = {}
        if isinstance(head, dict):
            page.url, page.title = str(head.get("url") or ""), str(head.get("title") or "")
            page.status = head.get("status") if isinstance(head.get("status"), int) else None
            page.signal = str(head.get("signal") or "")
        lines = lines[1:]
    stack: list[Node] = [page.root]
    for raw in lines:
        if not raw.strip():
            continue
        m = URL_LINE.match(raw)
        if m:
            pad = len(m["pad"])
            while len(stack) > 1 and stack[-1].depth >= pad:
                stack.pop()
            if stack[-1] is not page.root and stack[-1].url is None:
                stack[-1].url = _target(m["url"])
            continue
        m = LINE.match(raw)
        if m is None:
            h = HEADER.match(raw.strip())
            if h and len(stack) == 1:
                key, value = h.group(1), h.group(2).strip()
                if key == "url" and not page.url:
                    page.url = value.split(" (was ")[0]
                elif key == "title" and not page.title:
                    page.title = value
                elif key == "signal" and not page.signal:
                    page.signal = value.split()[0] if value else ""
            continue
        pad = len(m["pad"])
        attrs = {a: (v or "true").strip('"') for a, v in ATTR.findall(m["attrs"] or "")}
        node = Node(m["role"], _unquote(m["name"] or "") if m["name"] is not None else "",
                    _unquote(m["text"] or ""), attrs=attrs, depth=pad)
        if m["href"]:
            node.url = _target(m["href"])
        if node.role == "text" and not node.text and node.name:
            node.text, node.name = node.name, ""
        while len(stack) > 1 and stack[-1].depth >= pad:
            stack.pop()
        stack[-1].children.append(node)
        stack.append(node)
    return page


# ---- folding and matching ----

def fold(text: str) -> str:
    """Case, accents, quotes and punctuation folded away, one space between words."""
    norm = unicodedata.normalize("NFKD", str(text or ""))
    norm = "".join(ch for ch in norm if not unicodedata.combining(ch))
    return " ".join(WORD.findall(norm.casefold()))


def tokens(text: str) -> list[str]:
    return fold(text).split()


def has_run(haystack: str | list[str], phrase: str, k: int = 6) -> bool:
    """Does `haystack` hold `k` words of `phrase` in a row (all of them, when it has fewer)?"""
    hay = haystack if isinstance(haystack, list) else tokens(haystack)
    want = tokens(phrase)
    if not want:
        return False
    k = min(k, len(want))
    joined = " " + " ".join(hay) + " "
    return any(" " + " ".join(want[i:i + k]) + " " in joined for i in range(len(want) - k + 1))


def quote_found(answer: str, page_text: str, k: int = 8) -> bool:
    """Does the answer quote `k` words in a row that the page says (the answer's words, the page's order)?"""
    ans = tokens(answer)
    page = " " + " ".join(tokens(page_text)) + " "
    return any(" " + " ".join(ans[i:i + k]) + " " in page for i in range(len(ans) - k + 1)) if len(ans) >= k else False


def numbers(text: str) -> list[float]:
    """Every number the text says, each read both ways a comma or a dot may mean (1,095 is 1095 in English
    and 1.095 in Lithuanian or Polish), spaces as thousands separators (602 430)."""
    out: list[float] = []
    for m in NUMBER.finditer(str(text or "")):
        raw = re.sub(r"[\s  ]", "", m.group(0))
        cands = {raw.replace(",", ""), raw.replace(".", "").replace(",", "."), raw.replace(",", ".")}
        for c in cands:
            if c.count(".") <= 1:
                try:
                    out.append(float(c))
                except ValueError:
                    pass
    return out


def near(values: list[float], want: float, rel: float) -> bool:
    return any(abs(v - want) <= abs(want) * rel + 1e-12 for v in values)


def first_number(text: str) -> float | None:
    """The first number as a person reads it in English (602,430 -> 602430; 1.0957 -> 1.0957)."""
    m = NUMBER.search(str(text or ""))
    if not m:
        return None
    raw = re.sub(r"[\s  ]", "", m.group(0))
    if re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", raw):
        raw = raw.replace(",", "")
    elif re.fullmatch(r"\d+,\d+", raw):
        raw = raw.replace(",", ".")
    try:
        return float(raw)
    except ValueError:
        return None


# ---- what a page says ----

def links(page: Page, pattern: str | None = None) -> list[tuple[str, str]]:
    """(name, absolute address) of every named link, once per address, in page order; only addresses that
    match `pattern` when given. A trailing comment count ("Title (19)") is dropped from the name."""
    seen: dict[str, str] = {}
    for n in page.root.walk():
        if n.role != "link" or not n.url:
            continue
        url = urljoin(page.url or "", n.url)
        if pattern and not re.search(pattern, url):
            continue
        name = re.sub(r"\s*\(\d+\)\s*$", "", n.name or n.words()).strip()
        if name and url not in seen or name and len(name) > len(seen.get(url, "")):
            seen[url] = name
    return [(name, url) for url, name in seen.items()]


def hn_stories(page: Page) -> list[dict[str, Any]]:
    """Hacker News front page stories in order: rank, title, address, and the item id of its comments."""
    out: list[dict[str, Any]] = []
    rows = [n for n in page.root.walk() if n.role == "row"]
    for i, row in enumerate(rows):
        cells = [c for c in row.children if c.role == "cell"]
        if not cells or not re.fullmatch(r"\d+\.", (cells[0].name or cells[0].words()).strip()):
            continue
        title = next((n for n in row.walk() if n.role == "link" and n.url and n.name
                      and not NO_STORY.match(n.url) and n.name.lower() != "upvote"), None)
        if title is None:
            title = next((n for n in row.walk() if n.role == "link" and n.url and n.name.lower() != "upvote"
                          and n.url.startswith("item?")), None)
        if title is None:
            continue
        item = None
        for later in rows[i + 1:i + 2]:
            hit = next((n for n in later.walk() if n.role == "link" and (n.url or "").startswith("item?id=")), None)
            item = hit.url.split("=", 1)[1] if hit else None
        if item is None and title.url.startswith("item?id="):
            item = title.url.split("=", 1)[1]
        out.append({"rank": int(cells[0].words().strip(". ")), "title": title.name,
                    "url": urljoin(page.url or "https://news.ycombinator.com/", title.url), "item": item})
    return out


def infobox(page: Page) -> list[tuple[str, str]]:
    """(label, value) of every row with a row header, in order (Wikipedia's infobox, a table of facts); a row of
    two cells or more counts its first cell as the label (Polish Wikipedia's infobox has no row headers)."""
    out: list[tuple[str, str]] = []
    for row in (n for n in page.root.walk() if n.role == "row"):
        head = next((c for c in row.children if c.role in ("rowheader", "columnheader")), None)
        cells = [c for c in row.children if c.role in ("cell", "gridcell")]
        if head is None and len(cells) >= 2:
            head, cells = cells[0], cells[1:]
        if head is None:
            continue
        label = head.name or head.words()
        value = " ".join(c.name or c.words() for c in cells)
        out.append((label.strip(), value.strip()))
    return out


def fact(rows: list[tuple[str, str]], key: str) -> float | None:
    """The number an infobox gives for `key`: on the row whose label holds it, else on one of the two rows
    under it (Wikipedia puts "Population" over "• Capital city 619,405")."""
    want = fold(key)
    for i, (label, value) in enumerate(rows):
        if want and want in fold(label):
            for _, v in rows[i:i + 3]:
                n = first_number(re.sub(r"\[\s*\d+\s*\]", "", v))
                if n is not None:
                    return n
    return None


def _visible(text: str) -> str:
    """The text without private-use characters (an icon font's glyph, as the ECB puts after each rate)."""
    return "".join(ch for ch in text if unicodedata.category(ch) != "Co").strip()


def rates(page: Page) -> dict[str, float]:
    """A table of currency rates (the ECB's reference rates: code, name, rate) as {code: rate}: in each row, the
    first three-letter code and the first number among its cells and the links in them."""
    out: dict[str, float] = {}
    for row in (n for n in page.root.walk() if n.role == "row"):
        pieces = [_visible(t) for n in row.walk() if n is not row for t in (n.name, n.text) if t]
        code = next((t for t in pieces if re.fullmatch(r"[A-Z]{3}", t)), None)
        rate = next((t for t in pieces if re.fullmatch(r"\d+(?:[.,]\d+)?", t)), None)
        if code and rate:
            out[code] = float(rate.replace(",", "."))
    return out


def release_tag(page: Page) -> str | None:
    """A GitHub release page's tag, from its address (`/releases/latest` lands on `/releases/tag/<tag>`)."""
    m = re.search(r"/releases/tag/([^/?#]+)", page.url or "")
    return m.group(1) if m else None


def version_of(tag: str | None) -> str | None:
    m = re.search(r"\d+(?:\.\d+)+", tag or "")
    return m.group(0) if m else None


def heading(page: Page, level: int | None = 1) -> str:
    """The page's first heading (of that level, when given)."""
    for n in page.root.walk():
        if n.role == "heading" and (level is None or n.attrs.get("level") == str(level)):
            return n.name or n.words()
    return ""


def headings(page: Page) -> list[str]:
    return [n.name or n.words() for n in page.root.walk() if n.role == "heading" and (n.name or n.words())]


def page_text(page: Page) -> str:
    return page.root.words()


def locale_of(url: str) -> str | None:
    """The language a site's address names (mozilla.org/lt/ is lt, pl.wikipedia.org is pl)."""
    parts = urlsplit(url or "")
    seg = parts.path.strip("/").split("/", 1)[0]
    if re.fullmatch(r"[a-z]{2}(?:-[A-Z]{2})?", seg):
        return seg.split("-")[0]
    sub = (parts.hostname or "").split(".", 1)[0]
    return sub if re.fullmatch(r"[a-z]{2}", sub) else None


def sizes_said(text: str) -> list[float]:
    """Every size the text says, in bytes, each as the range its rounding allows: 11 KB is 10.5 to 11.5 KB
    (1000 or 1024), 11,050 bytes is itself."""
    out: list[float] = []
    for m in re.finditer(r"(\d[\d ., ]*)\s*(bytes?|b\b|kb|kib|mb|mib|k\b)", str(text or ""), re.IGNORECASE):
        unit = m.group(2).lower()
        for v in numbers(m.group(1)):
            if unit.startswith(("b",)):
                out.append(v)
            elif unit in ("kb", "kib", "k"):
                out += [v * 1000, v * 1024]
            else:
                out += [v * 1000 * 1000, v * 1024 * 1024]
    return out


def size_matches(text: str, size: int, rel: float = 0.06) -> bool:
    return any(abs(s - size) <= max(size * rel, 1) for s in sizes_said(text))
