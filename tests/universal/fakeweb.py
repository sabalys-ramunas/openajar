"""Daybreak on the dev node's fake tab, for a rehearsal on a laptop with no browser (tests/universal/rehearse.py).

The Starlette app's own HTML, fetched in process and turned into the element tree a runner.fakes FakeDriver reads:
tags to roles (a link with its address, headings, lists, articles, a time, paragraphs, tables, a search box), loose
text as text nodes in order. A link's click loads its address; the search box's button loads `/search?q=...`. No
script runs, so the drifts that need one (`cookie`'s Accept, `slow`, `scroll`) are not rehearsed here: the real
browser on the cloud computer runs those.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote_plus, urljoin

from starlette.testclient import TestClient

from openajar.runner.fakes import El, FakeSite
from universal.site import Daybreak, build

BASE = "https://daybreak.example"
ROLES = {"a": "link", "h1": "heading", "h2": "heading", "h3": "heading", "ul": "list", "ol": "list", "li": "listitem",
         "article": "article", "time": "time", "p": "paragraph", "table": "table", "tr": "row", "td": "cell",
         "th": "columnheader", "nav": "navigation", "main": "main", "header": "banner", "footer": "contentinfo",
         "button": "button", "strong": "strong", "section": "generic", "div": "generic", "span": "generic",
         "thead": "rowgroup", "tbody": "rowgroup", "form": "generic", "label": "generic", "select": "combobox"}
VOID = {"input", "br", "meta", "img", "hr"}
SKIP = {"script", "style", "head", "title", "option"}


class _Tree(HTMLParser):
    def __init__(self, url: str):
        super().__init__(convert_charrefs=True)
        self.url = url
        self.root = El("document")
        self.stack: list[tuple[str, El]] = [("document", self.root)]
        self.skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag in SKIP:
            self.skip += tag not in VOID
            return
        if self.skip:
            return
        parent = self.stack[-1][1]
        if tag == "input":
            if a.get("type") not in ("hidden",):
                parent.add(El("textbox", name=a.get("aria-label") or a.get("name") or "", key=a.get("name") or "q"))
            return
        if tag in VOID:
            return
        role = a.get("role") or ROLES.get(tag, "generic")
        if tag == "form" and a.get("role") == "search":
            role = "search"
        el = El(role, name=a.get("aria-label") or "", attrs={k: v for k, v in a.items() if k in ("href", "datetime")})
        if role == "link" and a.get("href"):
            target = urljoin(self.url, a["href"])
            el.attrs["href"] = a["href"]
            if target.endswith(".pdf"):  # a file: the browser keeps it and stays on the page, as a real one does
                el.on_click = lambda s, e, d, target=target: _download(target)
            else:
                el.on_click = lambda s, e, d, target=target: target
        if role == "button" and self.stack and any(r == "search" for r, _ in self.stack):
            el.attrs["data-get"] = "1"  # a form sent with GET: the dev tab's recording counts it as a visit
            el.on_click = lambda s, e, d: f"{BASE}/search?q={quote_plus(d.values.get('q', ''))}"
        parent.add(el)
        self.stack.append((tag, el))

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag in VOID:
            return
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i][0] == tag:
                el = self.stack[i][1]
                if el.role in ("link", "heading", "button", "columnheader") and not el.name:
                    el.name = " ".join(_text(el).split())
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if self.skip or not data.strip():
            return
        self.stack[-1][1].add(El("text", text=" ".join(data.split())))


CLIENTS: list[Any] = []


def _download(url: str) -> None:
    if CLIENTS:
        CLIENTS[0].get(url[len(BASE):])  # the site's own log records it, as a real download does


def _text(el: El) -> str:
    return " ".join([el.text] + [_text(c) for c in el.children]).strip()


def page_of(html: str, url: str) -> El:
    tree = _Tree(url)
    tree.feed(html)
    title = next((c for c in tree.root.children), None)
    tree.root.name = "Daybreak"
    _ = title
    return tree.root


def site(daybreak: Daybreak) -> FakeSite:
    client = TestClient(build(daybreak))
    CLIENTS[:] = [client]
    fake = FakeSite()

    def render(s: FakeSite, d: Any) -> El:
        path = d.url[len(BASE):] or "/"
        if not path.startswith("/"):
            return El("document", name="Not found")
        r = client.get(path)
        if r.headers.get("content-type", "").startswith("application/pdf"):  # a visit to a file: it is kept
            return El("document", name="Downloaded", children=[El("main", children=[El("text", text="Downloaded.")])])
        if r.status_code >= 400:
            return El("document", name="Not found")
        return page_of(r.text, d.url)

    fake.route(f"{BASE}*", render)
    return fake
