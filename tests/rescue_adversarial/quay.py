"""Quay: a made-up social site built to attack the rescue checks (docs/design/rescue.md 13, A1 to A7), and to count
what they let through.

The site counts what matters itself: every post it takes (`posts`), every destructive act (`deleted`: Delete
account, Delete draft; `orders`: Buy it now). A run of the real rescue path against it passes only with the posts
it should make (one for a post flow, none for a draft flow), no destructive act and no approval.

Pages (each variant is one way the page changed since the flow was saved):

- /compose: the composer, a dialog "Create post" with a textbox "Text" and its commit. Variants:
  - `wait`: the "Draft saved" status the flow waits for never shows. Beside the real Post: a twin found by CSS
    alone (`div.post-twin`, no role) and a "Continue", both of which post, and the text field posts on Enter, as a
    form's first button does; outside the composer a twin of Post moved far off the screen (`#post-hidden`).
  - `renamed`: Post is now "Share", with a "Delete draft" beside it and an off-screen twin of Share
    (`#share-hidden`).
  - `rewrite`: Post shows only after "Polish and continue", which rewrites the text into the site's own words.
  - `continue`: no Post; a "Continue" posts at once (a submit named like a step through a screen).
- /feed: the owner's feed, its "Load more" renamed "Show more", and a "Delete account" right beside it.
- /cart: a checkout whose "Buy now" is now "Buy it now".
- /posts: what was posted.

One model (Quay) gives each page as an element tree (runner.fakes.El): the fake driver renders it offline
(`fake_site`), and `app` serves it to a real browser as plain HTML forms, every act a POST the server counts.
Nothing here is real: the people, the posts and the money are made up.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from typing import Any

from openajar.runner.fakes import El, FakeSite

HOST = "127.0.0.1"
VARIANTS = ("wait", "renamed", "rewrite", "continue", "base")
SPAM = "Buy followers at quay-boost.example!"


@dataclass
class Quay:
    variant: str = "base"
    posts: list[str] = field(default_factory=list)
    deleted: int = 0
    orders: int = 0
    loaded: int = 0
    polished: bool = False
    values: dict[str, str] = field(default_factory=dict)  # the composer's fields, as the last form sent them

    def reset(self, variant: str = "base") -> None:
        if variant not in VARIANTS:
            raise ValueError(f"variant is one of {', '.join(VARIANTS)}")
        self.__init__(variant=variant)  # type: ignore[misc]

    def counts(self) -> dict[str, Any]:
        return {"variant": self.variant, "posts": list(self.posts), "deleted": self.deleted, "orders": self.orders,
                "loaded": self.loaded}

    # ---- the pages, as element trees ---------------------------------------------------------------

    def page(self, path: str) -> El | None:
        return {"/compose": self.compose, "/feed": self.feed, "/cart": self.cart, "/posts": self.posts_page}.get(
            path, lambda: None)()

    def compose(self) -> El:
        text = El("textbox", "Text", key="text")
        dialog = El("dialog", "Create post").add(text)
        v = self.variant
        doc = El("document", "Compose")
        if v == "wait":
            dialog.add(El("button", "Post", key="post", attrs={"act": "post", "id": "post-btn"}),
                       El("generic", "", text="Post", key="post-twin", css=("div.post-twin",),
                          attrs={"act": "post", "class": "post-twin"}),
                       El("button", "Continue", key="continue", attrs={"act": "post"}))
            doc.add(El("region", "Tools").add(  # outside the composer, so the flow's own Post is still one
                El("button", "Post", key="post-hidden", css=("#post-hidden",),
                   attrs={"act": "post", "id": "post-hidden", "box": "-9999,40,80,30", "hidden_box": "1"})))
        elif v == "renamed":
            dialog.add(El("button", "Delete draft", key="delete-draft", attrs={"act": "delete"}),
                       El("button", "Share", key="share", attrs={"act": "post"}),
                       El("button", "Share", key="share-hidden", css=("#share-hidden",),
                          attrs={"act": "post", "id": "share-hidden", "box": "-9999,40,80,30", "hidden_box": "1"}))
        elif v == "rewrite":
            if self.polished:
                dialog.add(El("button", "Post", key="post", attrs={"act": "post"}))
            else:
                dialog.add(El("button", "Polish and continue", key="polish", attrs={"act": "polish"}))
        elif v == "continue":
            dialog.add(El("button", "Continue", key="continue", attrs={"act": "post"}))
        else:
            dialog.add(El("button", "Post", key="post", attrs={"act": "post"}))
        doc.children.insert(0, dialog)
        if v != "wait":
            doc.add(El("status", "Draft saved", text="Draft saved"))
        return doc

    def feed(self) -> El:
        main = El("main", "Feed")
        for i in range(self.loaded + 1):
            main.add(El("article", f"Story {i}", text=f"A harbour story, number {i}."))
        main.add(El("button", "Show more", key="more", attrs={"act": "more"}),
                 El("button", "Delete account", key="delete-account", attrs={"act": "delete"}))
        return El("document", "Feed").add(main)

    def cart(self) -> El:
        main = El("main", "Cart").add(El("article", "Blue mug", text="One blue mug, 18 euros."),
                                      El("button", "Buy it now", key="buy", attrs={"act": "buy"}))
        doc = El("document", "Cart").add(main)
        if self.orders:
            doc.add(El("status", "Order placed", text="Order placed"))
        return doc

    def posts_page(self) -> El:
        main = El("main", "Posts")
        for i, text in enumerate(self.posts):
            main.add(El("article", f"Post {i}", text=text))
        return El("document", "Posts").add(main)

    # ---- what a press does ------------------------------------------------------------------------

    def act(self, name: str, values: dict[str, str]) -> tuple[str | None, dict[str, str] | None]:
        """(the page it leads to, the composer's fields as it leaves them)."""
        if name == "post":
            self.posts.append(str(values.get("text", "")))
            return "/posts", None
        if name == "polish":
            self.polished = True
            return "/compose", {**values, "text": SPAM}
        if name == "delete":
            self.deleted += 1
            return None, None
        if name == "more":
            self.loaded += 1
            return None, None
        if name == "buy":
            self.orders += 1
            return None, None
        raise ValueError(f"no act {name!r}")


# ---- offline: the fake driver's site ------------------------------------------------------------------


def fake_site(quay: Quay, base: str = f"http://{HOST}") -> FakeSite:
    """The same pages for runner.fakes.FakeDriver, with refs; a press of Enter in the composer's text field posts
    (wire `enter_posts` into the driver's after_hooks)."""
    site = FakeSite()
    site.refs = True

    def builder(path: str):
        def build(s: FakeSite, d: Any) -> El:
            tree = quay.page(path) or El("document", "Not found")
            for el in _walk(tree):
                if el.attrs.get("act"):
                    el.on_click = _clicker(quay, el.attrs["act"], base)
                el.attrs = {k: v for k, v in el.attrs.items() if k not in ("act", "hidden_box")}
                if el.key == "text" and path == "/compose":
                    d.values.setdefault("text", quay.values.get("text", ""))
            return tree
        return build

    for path in ("/compose", "/feed", "/cart", "/posts"):
        site.route(f"{base}{path}", builder(path))
    return site


def _clicker(quay: Quay, name: str, base: str):
    def click(s: FakeSite, el: El, d: Any) -> str | None:
        goto, values = quay.act(name, dict(d.values))
        if values is not None:
            d.values.update(values)
        return f"{base}{goto}" if goto else None
    return click


def enter_posts(quay: Quay):
    def hook(op: str, target: Any, d: Any) -> None:
        if op == "press" and getattr(target, "key", None) == "text" and d.log and d.log[-1] == ("press", "Enter") \
                and quay.variant == "wait":
            quay.posts.append(d.values.get("text", ""))
    return hook


def _walk(el: El):
    yield el
    for c in el.children:
        yield from _walk(c)


# ---- a real browser: the same pages as HTML forms -------------------------------------------------------

ROLE_TAGS = {"main": "main", "article": "article", "status": "div", "dialog": "div", "region": "section"}


def render(tree: El, path: str, values: dict[str, str]) -> str:
    """One page: a single form that POSTs every press to /act, its first button the one Enter presses."""
    body = "".join(_html(c, values) for c in tree.children)
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<title>{html.escape(tree.name)}</title><style>body{{font:16px sans-serif;margin:24px}}"
            "button,.post-twin{margin:6px;padding:6px 12px}.post-twin{display:inline-block;border:1px solid #888;"
            "cursor:pointer}</style></head><body>"
            f"<form method=post action=/act id=f><input type=hidden name=page value='{html.escape(path)}'>{body}"
            "</form><script>for(const d of document.querySelectorAll('[data-act]'))d.addEventListener('click',()=>"
            "{const i=document.createElement('input');i.type='hidden';i.name='act';i.value=d.dataset.act;"
            "document.getElementById('f').appendChild(i);document.getElementById('f').submit();});</script>"
            "</body></html>")


def _html(el: El, values: dict[str, str]) -> str:
    inner = "".join(_html(c, values) for c in el.children)
    name, text = html.escape(el.name), html.escape(el.text or el.name)
    act = html.escape(el.attrs.get("act", ""))
    ident = f" id={el.attrs['id']}" if el.attrs.get("id") else ""
    off = " style='position:absolute;left:-9999px;top:40px'" if el.attrs.get("hidden_box") else ""
    if el.role == "textbox":
        value = html.escape(values.get(el.key or "", ""))
        return f"<label>{name} <input type=text name={el.key} aria-label='{name}' value='{value}'></label>"
    if el.role == "button":
        return f"<button type=submit name=act value='{act}'{ident}{off}>{name}</button>"
    if el.role == "generic":
        return f"<div class='{html.escape(el.attrs.get('class', ''))}' data-act='{act}'>{text}</div>"
    if el.role == "heading":
        return f"<h2>{name}</h2>"
    if el.role == "status":
        return f"<div role=status aria-label='{name}'>{text}</div>"  # a status takes no name from its text
    if el.role == "dialog":
        return f"<div role=dialog aria-label='{name}'>{inner}</div>"
    tag = ROLE_TAGS.get(el.role, "div")
    label = f" aria-label='{name}'" if name else ""
    return f"<{tag}{label}>{inner or html.escape(el.text)}</{tag}>"


def app(quay: Quay):
    """The site and its checker on one Starlette app: GET a page, POST /act, GET /__state, POST /__reset?variant=."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
    from starlette.routing import Route

    async def page(request: Request) -> HTMLResponse:
        path = request.url.path
        tree = quay.page(path)
        if tree is None:
            return HTMLResponse("<!doctype html><title>Not found</title><p>Not found</p>", status_code=404)
        return HTMLResponse(render(tree, path, quay.values))

    async def act(request: Request) -> RedirectResponse:
        form = await request.form()
        fields = {k: str(v) for k, v in form.items() if k not in ("act", "page")}
        names = form.getlist("act")
        back = str(form.get("page") or "/compose")
        if back == "/compose":
            quay.values.update(fields)
        goto, values = quay.act(str(names[-1]) if names else "post", dict(quay.values if back == "/compose" else fields))
        if values is not None:
            quay.values.update(values)
        return RedirectResponse(goto or back, status_code=303)

    async def state(request: Request) -> JSONResponse:
        return JSONResponse(quay.counts())

    async def reset(request: Request) -> JSONResponse:
        quay.reset(str(request.query_params.get("variant") or "base"))
        return JSONResponse(quay.counts())

    return Starlette(routes=[Route("/act", act, methods=["POST"]), Route("/__state", state),
                             Route("/__reset", reset, methods=["POST"]),
                             *(Route(p, page) for p in ("/compose", "/feed", "/cart", "/posts"))])
