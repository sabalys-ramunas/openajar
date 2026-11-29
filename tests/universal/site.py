"""Daybreak: a small news site with a shop, a billing page and a report, as the universal playbook benchmark's
fixture (tests/universal/README.md).

Plain HTML a person would read, with the drift a real site shows switched on by the checker:

- `base`: the pages as first recorded.
- `markup`: the story lists are cards of plain boxes (no list, no article), the date in a span.
- `moved`: on a list the date sits before the headline in a span; on a story the byline moved under the text
  ("Written by ...").
- `renamed`: the sections are labelled "World news", "Technology", "Science desk" (their addresses stay).
- `cookie`: a cookie dialog covers every page until "Accept all" (it sets a cookie).
- `ads`: a sponsored row after every second story in a list (a link off the site, no date, no author).
- `slow`: a list arrives from the page's own script 12 seconds after the page loads.
- `paged`: the link to the next page reads "Older stories" (was "Next").
- `scroll`: a section shows 5 stories, and more come as the reader scrolls (no next link).

`day` moves time on: each day three new stories open every section, so a flow that returns "the newest" must
return the new ones, and from the next day billing holds a fourth October invoice, so a flow that downloads
yesterday's three rows misses it. The checker (a second app on a port no lane lists, behind a token) sets the plan, reads
the site's own event log (pages, downloads) and answers what the true records are (`/truth/<what>`): a run is
judged by the data it returned against these, never by what an agent says.

Nothing here is real: the stories, people, shop and money are made up.
"""

from __future__ import annotations

import contextlib
import hashlib
import html
import json
import secrets
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

TODAY = date(2026, 11, 28)
VARIANTS = ("base", "markup", "moved", "renamed", "cookie", "ads", "slow", "paged", "scroll")
SECTIONS = {"world": "World", "tech": "Tech", "science": "Science", "sport": "Sport"}
RENAMED = {"world": "World news", "tech": "Technology", "science": "Science desk", "sport": "Sport"}
PER_PAGE = 10
SCROLL_FIRST = 5
SLOW_S = 12
COOKIE = "daybreak_cookies"
WORDS = ("harbour", "tide", "lantern", "signal", "orbit", "market", "bridge", "forest", "engine", "summit", "relay",
         "copper", "meadow", "glacier", "circuit", "ferry")
PEOPLE = ("Ieva Rimkute", "Tomas Brazys", "Mira Kalne", "Jonas Petraitis", "Lina Vaitke", "Egle Jankute",
          "Rokas Mazeika", "Ona Sakalaite")


@dataclass(frozen=True)
class Story:
    id: int
    section: str
    title: str
    day: date
    author: str
    paragraphs: tuple[str, ...]

    @property
    def iso(self) -> str:
        return self.day.isoformat()

    @property
    def shown(self) -> str:
        return f"{self.day.day} {self.day.strftime('%b')} {self.day.year}"


def _story(n: int, section: str, day: date) -> Story:
    h = int(hashlib.sha256(f"{section}{n}".encode()).hexdigest()[:8], 16)
    a, b = WORDS[h % len(WORDS)], WORDS[(h // 7) % len(WORDS)]
    title = f"{a.capitalize()} {b} story {n} in {SECTIONS[section].lower()}"
    first = (f"The {a} report number {n} opens with what happened by the {b}, as the {SECTIONS[section].lower()} desk "
             f"heard it this week.")
    return Story(id=n, section=section, title=title, day=day, author=PEOPLE[h % len(PEOPLE)],
                 paragraphs=(first, f"More about the {b} follows, with notes from the team.",
                             "The story will be updated."))


def stories(section: str, day: int) -> list[Story]:
    """A section's stories on `day`, newest first: 26 that were there, and three new ones a day."""
    base = 1000 * (list(SECTIONS).index(section) + 1)
    out = [_story(base + 26 + d * 3 + k, section, TODAY + timedelta(days=d + 1)) for d in range(day - 1, -1, -1)
           for k in (2, 1, 0)]
    out += [_story(base + 25 - k, section, TODAY - timedelta(days=k // 2)) for k in range(26)]
    return out


PRODUCTS = tuple((f"{kind.capitalize()} {name}", kind, round(19 + (i * 37 % 211) + (i % 4) * 0.5, 2), 30 - i)
                 for i, (kind, name) in enumerate((k, n) for k in ("lamp", "chair", "rug")
                                                  for n in ("Aster", "Birch", "Cedar", "Dune", "Ember", "Fjord", "Grove",
                                                            "Haze", "Iris", "Juniper")))
INVOICES = tuple((f"INV-{1000 + i}", (date(2026, 8, 3) + timedelta(days=11 * i)).isoformat(),
                  f"{(40 + i * 23 % 400):.2f}") for i in range(11))
LATE_INVOICE = ("INV-1011", "2026-10-31", "87.40")  # issued on the next day for October: a fourth October invoice


def invoices(day: int) -> tuple[tuple[str, str, str], ...]:
    """The billing page's invoices on `day`, by date: from the next day on, a late invoice for October too, so a
    flow that replays yesterday's three downloads misses it."""
    rows = INVOICES + ((LATE_INVOICE,) if day >= 1 else ())
    return tuple(sorted(rows, key=lambda r: r[1]))
ORDERS = tuple((f"SO-{5000 + i}", PEOPLE[i % len(PEOPLE)], f"{(12 + i * 17 % 300):.2f}") for i in range(34))


@dataclass
class Plan:
    variant: str = "base"
    day: int = 0
    seq: int = 0  # each plan names its cookie afresh, so a browser that accepted one sees the next dialog
    events: list[dict[str, Any]] = field(default_factory=list)

    @property
    def cookie(self) -> str:
        return f"{COOKIE}_{self.seq}"


def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


class Daybreak:
    def __init__(self) -> None:
        self.plan = Plan()

    # ---- the page frame ----
    def page(self, request: Request, title: str, body: str, *, script: str = "") -> HTMLResponse:
        self.plan.events.append({"kind": "page", "path": request.url.path, "query": request.url.query})
        names = RENAMED if self.plan.variant == "renamed" else SECTIONS
        nav = "".join(f'<a href="/c/{k}">{_e(v)}</a> ' for k, v in names.items())
        cookie = ""
        if self.plan.variant == "cookie" and request.cookies.get(self.plan.cookie) != "yes":
            cookie = ('<div id="cookies" role="dialog" aria-modal="true" aria-label="Cookies" style="position:fixed;'
                      'inset:0;background:rgba(0,0,0,.6);display:flex;align-items:center;justify-content:center">'
                      '<div style="background:#fff;padding:2em"><p>We use cookies to run Daybreak.</p>'
                      '<button onclick="document.cookie=\'' + self.plan.cookie + '=yes; path=/\';'
                      'document.getElementById(\'cookies\').remove()">Accept all</button> '
                      '<button onclick="document.getElementById(\'cookies\').remove()">Reject</button></div></div>')
        doc = (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{_e(title)} · Daybreak</title></head>'
               f'<body><header><a href="/">Daybreak</a><nav aria-label="Sections">{nav}<a href="/shop">Shop</a> '
               f'<a href="/billing">Billing</a> <a href="/reports">Reports</a></nav>'
               f'<form action="/search" role="search"><input type="search" name="q" aria-label="Search stories">'
               f'<button>Search</button></form></header><main>{body}</main>{cookie}{script}</body></html>')
        return HTMLResponse(doc)

    # ---- news ----
    def _row(self, s: Story) -> str:
        v = self.plan.variant
        if v == "markup":
            return (f'<div class="card"><h3><a href="/a/{s.id}">{_e(s.title)}</a></h3><div class="info">'
                    f'<span class="when">{_e(s.shown)}</span> <span class="who">{_e(s.author)}</span></div>'
                    f'<div>{_e(s.paragraphs[0][:80])}</div></div>')
        if v == "moved":
            return (f'<li><article><span class="date">{_e(s.shown)}</span><h2><a href="/a/{s.id}">{_e(s.title)}</a>'
                    f'</h2><p>{_e(s.paragraphs[0][:80])}</p><p class="by">{_e(s.author)}</p></article></li>')
        return (f'<li><article><h2><a href="/a/{s.id}">{_e(s.title)}</a></h2><p class="meta"><time datetime="{s.iso}">'
                f'{_e(s.shown)}</time> · <span>{_e(s.author)}</span></p><p>{_e(s.paragraphs[0][:80])}</p>'
                '</article></li>')

    def _list(self, rows: list[Story], label: str) -> str:
        v = self.plan.variant
        if v == "markup":
            return f'<div class="stream">{"".join(self._row(s) for s in rows)}</div>'
        parts = []
        for i, s in enumerate(rows):
            parts.append(self._row(s))
            if v == "ads" and i % 2 == 1:
                parts.append('<li class="ad"><div class="sponsored"><a href="https://ads.example/offer">Sponsored: '
                             'a better kettle</a></div></li>')
        return f'<ul aria-label="{_e(label)}">{"".join(parts)}</ul>'

    def _pager(self, base: str, page: int, has_more: bool) -> str:
        if not has_more or self.plan.variant == "scroll":
            return ""
        words = "Older stories" if self.plan.variant == "paged" else "Next"
        sep = "&" if "?" in base else "?"
        return f'<p><a href="{base}{sep}page={page + 1}">{words}</a></p>'

    async def section(self, request: Request) -> Response:
        key = request.path_params["key"]
        if key not in SECTIONS:
            return HTMLResponse("<h1>Not found</h1>", status_code=404)
        names = RENAMED if self.plan.variant == "renamed" else SECTIONS
        page = max(1, int(request.query_params.get("page", "1") or 1))
        rows = stories(key, self.plan.day)
        return self._listing(request, names[key], rows, f"/c/{key}", page, "Latest stories")

    def _listing(self, request: Request, title: str, rows: list[Story], base: str, page: int, label: str) -> Response:
        v = self.plan.variant
        if v == "scroll":
            shown = rows[:SCROLL_FIRST]
            script = ('<script>let off=' + str(SCROLL_FIRST) + ';let busy=false;window.addEventListener("scroll",'
                      'async()=>{if(busy||window.innerHeight+window.scrollY<document.body.offsetHeight-200)return;'
                      'busy=true;const r=await fetch("' + base + '/more?offset="+off+"&' + request.url.query + '");'
                      'const t=await r.text();if(t){document.querySelector("ul").insertAdjacentHTML("beforeend",t);'
                      'off+=' + str(SCROLL_FIRST) + ';}busy=false;});</script>')
            body = f'<h1>{_e(title)}</h1>{self._list(shown, label)}<div style="height:1200px"></div>'
            return self.page(request, title, body, script=script)
        chunk = rows[(page - 1) * PER_PAGE: page * PER_PAGE]
        if v == "slow":
            items = self._list(chunk, label)
            script = ('<script>setTimeout(()=>{document.getElementById("later").outerHTML=' +
                      json.dumps(items).replace("<", "\\u003c") + '},' + str(SLOW_S * 1000) + ');</script>')
            body = f'<h1>{_e(title)}</h1><div id="later">Loading stories</div>'
            return self.page(request, title, body + self._pager(base, page, len(rows) > page * PER_PAGE),
                             script=script)
        body = f'<h1>{_e(title)}</h1>{self._list(chunk, label)}{self._pager(base, page, len(rows) > page * PER_PAGE)}'
        return self.page(request, title, body)

    async def more(self, request: Request) -> Response:
        key = request.path_params["key"]
        off = int(request.query_params.get("offset", "0") or 0)
        rows = stories(key, self.plan.day)[off: off + SCROLL_FIRST] if key in SECTIONS else []
        self.plan.events.append({"kind": "more", "path": request.url.path, "offset": off})
        return HTMLResponse("".join(self._row(s) for s in rows))

    def _find(self, sid: int) -> Story | None:
        for key in SECTIONS:
            for s in stories(key, max(self.plan.day, 3)):
                if s.id == sid:
                    return s
        return None

    async def story(self, request: Request) -> Response:
        s = self._find(int(request.path_params["sid"]))
        if s is None:
            return HTMLResponse("<h1>Not found</h1>", status_code=404)
        paras = "".join(f"<p>{_e(p)}</p>" for p in s.paragraphs)
        if self.plan.variant == "moved":
            body = (f'<article><h1>{_e(s.title)}</h1>{paras}<footer><strong>Written by {_e(s.author)}</strong>, '
                    f'<time datetime="{s.iso}">{_e(s.shown)}</time></footer></article>')
        else:
            body = (f'<article><h1>{_e(s.title)}</h1><p class="byline">By <a rel="author" href="/people/{s.id % 8}">'
                    f'{_e(s.author)}</a> · <time datetime="{s.iso}">{_e(s.shown)}</time></p>{paras}</article>')
        return self.page(request, s.title, body)

    async def search(self, request: Request) -> Response:
        q = (request.query_params.get("q") or "").strip().lower()
        page = max(1, int(request.query_params.get("page", "1") or 1))
        rows = search_rows(q, self.plan.day)
        return self._listing(request, f"Search: {q}", rows, f"/search?q={q}", page, "Results")

    async def home(self, request: Request) -> Response:
        body = "<h1>Daybreak</h1><p>The news, the shop and your account.</p>"
        return self.page(request, "Daybreak", body)

    # ---- shop ----
    async def shop(self, request: Request) -> Response:
        kind = request.query_params.get("cat") or ""
        sort = request.query_params.get("sort") or "new"
        page = max(1, int(request.query_params.get("page", "1") or 1))
        rows = shop_rows(kind, sort)
        opts = "".join(f'<option value="{k}"{" selected" if k == kind else ""}>{k.capitalize()}s</option>'
                       for k in ("lamp", "chair", "rug"))
        sorts = "".join(f'<option value="{k}"{" selected" if k == sort else ""}>{w}</option>'
                        for k, w in (("new", "Newest"), ("price_asc", "Price, low to high"),
                                     ("price_desc", "Price, high to low")))
        form = (f'<form action="/shop"><label>Category <select name="cat"><option value="">All</option>{opts}'
                f'</select></label> <label>Sort <select name="sort">{sorts}</select></label> <button>Show</button>'
                '</form>')
        chunk = rows[(page - 1) * 8: page * 8]
        items = "".join(f'<li><article><h2><a href="/p/{_e(n.split()[1].lower())}">{_e(n)}</a></h2>'
                        f'<p class="price">€{p:.2f}</p></article></li>' for n, _, p, _ in chunk)
        nxt = (f'<p><a href="/shop?cat={kind}&sort={sort}&page={page + 1}">Next</a></p>'
               if len(rows) > page * 8 else "")
        return self.page(request, "Shop", f'<h1>Shop</h1>{form}<ul aria-label="Products">{items}</ul>{nxt}')

    # ---- billing ----
    async def billing(self, request: Request) -> Response:
        month = request.query_params.get("month") or ""
        every = invoices(self.plan.day)
        rows = [r for r in every if not month or r[1].startswith(month)]
        months = sorted({r[1][:7] for r in every}, reverse=True)
        links = " ".join(f'<a href="/billing?month={m}">{m}</a>' for m in months)
        trs = "".join(f'<tr><td>{n}</td><td>{d}</td><td>€{a}</td><td><a href="/billing/{n}.pdf">Download</a></td></tr>'
                      for n, d, a in rows)
        table = ('<table aria-label="Invoices"><thead><tr><th>Number</th><th>Date</th><th>Amount</th><th>File</th>'
                 f'</tr></thead><tbody>{trs}</tbody></table>')
        return self.page(request, "Billing", f"<h1>Billing</h1><p>Months: {links}</p>{table}")

    async def invoice(self, request: Request) -> Response:
        num = request.path_params["num"]
        if not any(r[0] == num for r in invoices(self.plan.day)):
            return HTMLResponse("not found", status_code=404)
        self.plan.events.append({"kind": "download", "invoice": num})
        body = b"%PDF-1.4\n% Daybreak invoice " + num.encode() + b"\n%%EOF\n"
        return Response(body, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{num}.pdf"'})

    # ---- reports ----
    async def reports(self, request: Request) -> Response:
        page = max(1, int(request.query_params.get("page", "1") or 1))
        chunk = ORDERS[(page - 1) * PER_PAGE: page * PER_PAGE]
        trs = "".join(f"<tr><td>{n}</td><td>{c}</td><td>€{t}</td></tr>" for n, c, t in chunk)
        table = ('<table aria-label="Orders"><thead><tr><th>Order</th><th>Customer</th><th>Total</th></tr></thead>'
                 f"<tbody>{trs}</tbody></table>")
        nxt = self._pager("/reports", page, len(ORDERS) > page * PER_PAGE)
        return self.page(request, "Orders report", f"<h1>Orders report</h1>{table}{nxt}")


def search_rows(q: str, day: int) -> list[Story]:
    if not q:
        return []
    found = [s for k in SECTIONS for s in stories(k, day) if q in s.title.lower()]
    return sorted(found, key=lambda s: (s.day, s.id), reverse=True)


def shop_rows(kind: str, sort: str) -> list[tuple[str, str, float, int]]:
    rows = [p for p in PRODUCTS if not kind or p[1] == kind]
    if sort == "price_asc":
        return sorted(rows, key=lambda p: p[2])
    if sort == "price_desc":
        return sorted(rows, key=lambda p: -p[2])
    return sorted(rows, key=lambda p: -p[3])


# ---------------------------------------------------------------- the truth, for the checker


def truth(what: str, params: dict[str, Any], plan: Plan) -> list[dict[str, Any]]:
    """The records a correct run returns, from the site's own data."""
    day = plan.day
    if what == "section":
        rows = stories(str(params["section"]), day)[: int(params.get("count", 5))]
        return [{"title": s.title, "date": s.iso, "author": s.author, "text": s.paragraphs[0]} for s in rows]
    if what == "search":
        rows = search_rows(str(params["q"]).lower(), day)[: int(params.get("count", 50))]
        return [{"title": s.title, "date": s.iso} for s in rows]
    if what == "shop":
        rows = shop_rows(str(params.get("cat") or ""), str(params.get("sort") or "new"))[: int(params.get("count", 6))]
        return [{"name": n, "price": f"{p:.2f}"} for n, _, p, _ in rows]
    if what == "invoices":
        return [{"number": n} for n, d, _ in invoices(day) if d.startswith(str(params["month"]))]
    if what == "orders":
        return [{"order": n, "customer": c, "total": t} for n, c, t in ORDERS]
    raise KeyError(what)


def build(site: Daybreak) -> Starlette:
    return Starlette(routes=[
        Route("/", site.home), Route("/c/{key}", site.section), Route("/c/{key}/more", site.more),
        Route("/a/{sid:int}", site.story), Route("/search", site.search), Route("/shop", site.shop),
        Route("/billing", site.billing), Route("/billing/{num}.pdf", site.invoice), Route("/reports", site.reports)])


def checker(site: Daybreak, token: str) -> Starlette:
    def authed(request: Request) -> bool:
        return secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}")

    async def plan(request: Request) -> Response:
        if not authed(request):
            return JSONResponse({"error": "token"}, status_code=401)
        body = await request.json()
        variant = str(body.get("variant") or "base")
        if variant not in VARIANTS:
            return JSONResponse({"error": f"variant is one of {VARIANTS}"}, status_code=400)
        site.plan = Plan(variant=variant, day=int(body.get("day") or 0), seq=site.plan.seq + 1)
        return JSONResponse({"variant": variant, "day": site.plan.day})

    async def state(request: Request) -> Response:
        if not authed(request):
            return JSONResponse({"error": "token"}, status_code=401)
        return JSONResponse({"variant": site.plan.variant, "day": site.plan.day, "events": site.plan.events[-500:]})

    async def truth_of(request: Request) -> Response:
        if not authed(request):
            return JSONResponse({"error": "token"}, status_code=401)
        params = dict(request.query_params)
        return JSONResponse({"records": truth(request.path_params["what"], params, site.plan)})

    return Starlette(routes=[Route("/plan", plan, methods=["POST"]), Route("/state", state),
                             Route("/truth/{what}", truth_of)])


@contextlib.asynccontextmanager
async def serve(site: Daybreak, *, port: int, checker_port: int, token: str, host: str = "127.0.0.1",
                checker_host: str = "127.0.0.1") -> AsyncIterator[None]:
    import asyncio

    import uvicorn

    servers = [uvicorn.Server(uvicorn.Config(build(site), host=host, port=port, log_level="warning")),
               uvicorn.Server(uvicorn.Config(checker(site, token), host=checker_host, port=checker_port,
                                             log_level="warning"))]
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    try:
        while not all(s.started for s in servers):
            await asyncio.sleep(0.05)
        yield
    finally:
        for s in servers:
            s.should_exit = True
        await asyncio.gather(*tasks, return_exceptions=True)
