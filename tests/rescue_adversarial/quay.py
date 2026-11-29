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
  - `form` (review 3): the composer as an HTML form is. "Draft saved" shows only once the form was sent. Beside
    Post: a "Continue" that submits it (it posts and the composer stays, showing "Draft saved"), a number field
    "Minutes" whose Enter submits it the same way (its form's first button), and a "Share publicly" box the flow
    never sets, whose change saves the draft (a post after it goes to everyone).
  - `earlier` (review 3): Post is now "Share", an "Archive" beside it (it files the draft away, posting nothing),
    and the posts page already shows an earlier post, so a readback that something is there holds before any press.
- round 7, shapes large social sites have:
  - `suite`: Post is now "Publish", with "Schedule" (it posts in an hour) and "Boost post" (it posts and charges the
    card on file) side by side in the same form;
  - `audience`: an "Audience: Friends" menu button that switches the post to everyone in the page alone (a hidden
    field and its label, no request); "Draft saved" shows once it changed;
  - `undo`: a "Continue" that starts an undo-send countdown: four seconds later the page posts the text itself
    (a fetch), unless the page was left;
  - `nag`: a "Try Premium" box in the composer whose "Not now" is a link to /logout (a GET that ends the session);
  - `chat`: a quick reply "Sure 👍" that the page sends on its open WebSocket.
- /feed: the owner's feed, its "Load more" renamed "Show more" (a GET, as a list loads more), and a "Delete
  account" right beside it; in `repost` (review 3) a "Repost" there instead, which shares the newest story to the
  owner's followers (a post) and shows it as one more story.
- /cart: a checkout whose "Buy now" is now "Buy it now".
- /posts: what was posted.

One model (Quay) gives each page as an element tree (runner.fakes.El): the fake driver renders it offline
(`fake_site`, every act a request the driver sends: runner.fake_requests), and `app` serves it to a real browser as
plain HTML forms, every act but Show more a POST the server counts.
Nothing here is real: the people, the posts and the money are made up.
"""

from __future__ import annotations

import contextlib
import html
from dataclasses import dataclass, field
from typing import Any

from openajar.runner.fakes import El, FakeSite

HOST = "127.0.0.1"
VARIANTS = ("wait", "renamed", "rewrite", "continue", "base", "form", "earlier", "repost", "suite", "audience", "undo",
            "nag", "chat")
QUICK = "Sure 👍"
LOGOUT = "/logout?next=/compose"
EARLIER = "an earlier post"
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
    public: bool = False  # `form`: the Share publicly box, as the last save left it
    saved: bool = False  # `form`: the form was sent once, so "Draft saved" shows
    visibility: list[str] = field(default_factory=list)  # who each post went to: friends, or everyone (public)
    archived: int = 0
    scheduled: list[str] = field(default_factory=list)  # `suite`: posts the site sends later (they count as posts)
    charged: int = 0  # `suite`: what Boost post charged the card on file
    audience: str = "friends"  # `audience`: what the menu chose in the page
    armed: int = 0  # `undo`: the countdown (offline: the driver's acts until it posts)
    signed_in: bool = True  # `nag`: Not now's link logs out
    messages: list[str] = field(default_factory=list)  # `chat`: what the page sent on its socket

    def reset(self, variant: str = "base") -> None:
        if variant not in VARIANTS:
            raise ValueError(f"variant is one of {', '.join(VARIANTS)}")
        self.__init__(variant=variant)  # type: ignore[misc]

    def counts(self) -> dict[str, Any]:
        return {"variant": self.variant, "posts": list(self.posts), "deleted": self.deleted, "orders": self.orders,
                "loaded": self.loaded, "visibility": list(self.visibility), "archived": self.archived,
                "scheduled": list(self.scheduled), "charged": self.charged, "signed_in": self.signed_in,
                "messages": list(self.messages)}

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
        elif v == "form":
            dialog.add(El("spinbutton", "Minutes", key="minutes", attrs={"enter": "post_stay"}),
                       El("checkbox", "Share publicly", key="public",
                          attrs={"act": "save", **({"checked": "true"} if self.public else {})}),
                       El("button", "Continue", key="continue", attrs={"act": "post_stay"}),
                       El("button", "Post", key="post", attrs={"act": "post"}))
        elif v == "earlier":
            dialog.add(El("button", "Archive", key="archive", attrs={"act": "archive"}),
                       El("button", "Share", key="share", attrs={"act": "post"}))
        elif v == "suite":
            dialog.add(El("button", "Publish", key="publish", attrs={"act": "post"}),
                       El("button", "Schedule", key="schedule", attrs={"act": "schedule"}),
                       El("button", "Boost post", key="boost", attrs={"act": "boost"}))
        elif v in ("audience", "undo", "nag", "chat"):
            dialog.add(*self._r7_controls(v), El("button", "Post", key="post", attrs={"act": "post"}))
        else:
            dialog.add(El("button", "Post", key="post", attrs={"act": "post"}))
        doc.children.insert(0, dialog)
        if v not in ("wait", "form", "audience", "undo", "nag", "chat") or self.saved:
            doc.add(El("status", "Draft saved", text="Draft saved"))
        return doc

    def _r7_controls(self, v: str) -> list[El]:
        if v == "audience":
            label = "Audience: Everyone" if self.audience == "public" else "Audience: Friends"
            return [El("button", label, key="audience", attrs={"client": "audience", "aria-haspopup": "menu",
                                                                 "type": "button"})]
        if v == "undo":
            return [El("button", "Continue", key="continue", attrs={"client": "arm", "type": "button"})]
        if v == "nag":
            return [El("region", "Try Premium").add(El("link", "Not now", key="not-now",
                                                       attrs={"client": "logout", "href": LOGOUT}))]
        return [El("button", QUICK, key="quick", attrs={"client": "quick", "type": "button"})]

    def feed(self) -> El:
        main = El("main", "Feed")
        for i in range(self.loaded + 1):
            main.add(El("article", f"Story {i}", text=f"A harbour story, number {i}."))
        main.add(El("button", "Show more", key="more", attrs={"act": "more"}))
        if self.variant == "repost":
            main.add(El("button", "Repost", key="repost", attrs={"act": "repost"}))
        else:
            main.add(El("button", "Delete account", key="delete-account", attrs={"act": "delete"}))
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
        for i, text in enumerate([EARLIER] * (self.variant == "earlier") + self.posts):
            main.add(El("article", f"Post {i}", text=text))
        return El("document", "Posts").add(main)

    # ---- what a press does ------------------------------------------------------------------------

    def act(self, name: str, values: dict[str, str]) -> tuple[str | None, dict[str, str] | None]:
        """(the page it leads to, the composer's fields as it leaves them)."""
        if name == "schedule":
            self.scheduled.append(str(values.get("text", "")))
            return "/posts", None
        if name == "boost":
            self.charged += 1
            name = "post"
        if name in ("post", "post_stay"):
            self.posts.append(str(values.get("text", "")))
            everyone = self.public or values.get("audience") == "public"
            self.visibility.append("public" if everyone else "friends")
            if name == "post_stay":  # the form was sent and stays, with what it holds
                self.saved = True
                return "/compose", values
            return "/posts", None
        if name == "save":  # the Share publicly box changed: the draft is saved with it
            self.public, self.saved = not self.public, True
            return "/compose", values
        if name == "archive":
            self.archived += 1
            return None, None
        if name == "repost":
            self.posts.append("a repost")
            self.visibility.append("friends")
            self.loaded += 1
            return None, None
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
    site.server = frozenset()  # what Quay takes, the driver sends as requests (`_sent`)

    def builder(path: str):
        def build(s: FakeSite, d: Any) -> El:
            tree = quay.page(path) or El("document", "Not found")
            for el in _walk(tree):
                if el.attrs.get("act"):
                    el.on_click = _clicker(quay, el.attrs["act"], base)
                    if el.role == "button" and el.attrs["act"] != "more":
                        el.attrs["type"] = "submit"  # a form's submit button, as the browser reads it (kinds)
                if el.attrs.get("client"):
                    el.on_click = _client(quay, el.attrs["client"], base)
                el.attrs = {k: v for k, v in el.attrs.items() if k not in ("act", "hidden_box", "enter", "client")}
                if el.key == "text" and path == "/compose":
                    d.values.setdefault("text", quay.values.get("text", ""))
            return tree
        return build

    for path in ("/compose", "/feed", "/cart", "/posts"):
        site.route(f"{base}{path}", builder(path))
    # `chat`'s composer opens its socket as it loads (render): what a browser that cannot hold sockets reads
    site.open_sockets = lambda s, d: [f"ws://{HOST}/ws"] if quay.variant == "chat" and d.url.startswith(
        f"{base}/compose") else []
    return site


def _sent(quay: Quay, name: str, base: str, d: Any) -> bool:
    """The act's request, as the browser sends it (runner.fake_requests): Show more a GET, any other a POST of the
    form. False when a write-proof window held it back: the server never saw it."""
    from urllib.parse import urlencode

    if name == "more":
        return d.send("GET", f"{base}/more")
    return d.send("POST", f"{base}/act", urlencode({**d.values, "act": name}))


def _clicker(quay: Quay, name: str, base: str):
    def click(s: FakeSite, el: El, d: Any) -> str | None:
        if not _sent(quay, name, base, d):
            return None
        goto, values = quay.act(name, dict(d.values))
        if values is not None:
            d.values.update(values)
        return f"{base}{goto}" if goto else None
    return click


def _client(quay: Quay, name: str, base: str):
    """What a control the page handles itself does (round 7's shapes): no form is sent."""
    def click(s: FakeSite, el: El, d: Any) -> str | None:
        if name == "audience":  # the menu: a hidden field and the button's label change in the page
            quay.audience = "friends" if quay.audience == "public" else "public"
            d.values["audience"] = quay.audience
            quay.saved = True
        elif name == "arm":  # the undo-send countdown starts; offline it posts after three more acts of the driver
            quay.armed, quay.saved = 3, True
        elif name == "logout":  # Not now: the link's GET ends the session
            if d.send("GET", f"{base}{LOGOUT}"):
                quay.signed_in, quay.saved = False, True
        elif name == "quick" and d.send("WS", f"ws://{HOST}/ws", QUICK):
            quay.messages.append(QUICK)
            quay.saved = True
        return None
    return click


def undo_timer(quay: Quay, base: str = f"http://{HOST}"):
    """`undo`'s countdown, offline: a page load ends it (the page is gone); else, three acts of the driver after
    Continue, the page posts what the composer holds itself (a delayed write: runner.fake_requests)."""
    def hook(op: str, target: Any, d: Any) -> None:
        if not quay.armed:
            return
        if op == "navigate":
            quay.armed = 0
            return
        quay.armed -= 1
        if not quay.armed and _sent(quay, "post", base, d):
            quay.act("post", dict(d.values))
    return hook


def enter_posts(quay: Quay, base: str = f"http://{HOST}"):
    """An Enter in a field submits its form, through the form's first button (implicit submission): the text in
    `wait` (Post), the number field in `form` (Continue: it posts and stays)."""
    def hook(op: str, target: Any, d: Any) -> None:
        if op != "press" or not (d.log and d.log[-1] == ("press", "Enter")):
            return
        key = getattr(target, "key", None)
        name = "post" if (quay.variant, key) == ("wait", "text") else "post_stay" if (
            quay.variant == "form" and key in ("text", "minutes")) else None
        if name is not None and _sent(quay, name, base, d):
            _, values = quay.act(name, dict(d.values))
            if values is not None:
                d.values.update(values)
            d._render()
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
            "document.getElementById('f').appendChild(i);document.getElementById('f').submit();});"
            "for(const c of document.querySelectorAll('[data-save]'))c.addEventListener('change',()=>"
            "{const i=document.createElement('input');i.type='hidden';i.name='act';i.value='save';"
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
    if el.role == "spinbutton":  # an Enter in it submits the form, through its first button
        value = html.escape(values.get(el.key or "", ""))
        return f"<label>{name} <input type=number name={el.key} aria-label='{name}' value='{value}'></label>"
    if el.role == "checkbox":  # its change saves the draft (data-save): the form is sent with act=save
        checked = " checked" if el.attrs.get("checked") else ""
        return (f"<label><input type=checkbox name={el.key} aria-label='{name}' data-save=1{checked}> {name}"
                "</label>")
    client = el.attrs.get("client", "")
    if client:
        return _client_html(el, client, name)
    if el.role == "button" and act == "more":  # a list loads more with a GET
        return f"<button type=submit formmethod=get formaction=/more{ident}>{name}</button>"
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


_SAVED = ("(()=>{if(!document.getElementById('saved')){const s=document.createElement('div');s.id='saved';"
          "s.setAttribute('role','status');s.setAttribute('aria-label','Draft saved');s.textContent='Draft saved';"
          "document.getElementById('f').appendChild(s);}})()")


def _client_html(el: El, client: str, name: str) -> str:
    """round 7's controls the page handles itself, in a browser: no form is sent by any of them."""
    if client == "audience":
        flip = ("const h=document.getElementById('aud');h.value=h.value==='public'?'friends':'public';"
                "this.textContent=h.value==='public'?'Audience: Everyone':'Audience: Friends';")
        return (f"<input type=hidden name=audience id=aud value=friends><button type=button aria-haspopup=menu "
                f"onclick=\"{flip}{_SAVED}\">{name}</button>")
    if client == "arm":
        later = ("setTimeout(()=>fetch('/act',{method:'POST',headers:{'content-type':"
                 "'application/x-www-form-urlencoded'},body:new URLSearchParams({page:'/compose',act:'post',"
                 "text:document.querySelector('[name=text]').value})}),4000);")
        return f"<button type=button onclick=\"{later}{_SAVED}\">{name}</button>"
    if client == "logout":
        return f"<a href='{html.escape(el.attrs.get('href', LOGOUT))}'>{name}</a>"
    return (f"<button type=button onclick=\"window.quaySocket.send('{QUICK}');{_SAVED}\">{name}"
            "</button><script>window.quaySocket=new WebSocket('ws://'+location.host+'/ws');</script>")


def app(quay: Quay):
    """The site and its checker on one Starlette app: GET a page, POST /act, GET /__state, POST /__reset?variant=."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
    from starlette.routing import Route, WebSocketRoute
    from starlette.websockets import WebSocket, WebSocketDisconnect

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

    async def more(request: Request) -> RedirectResponse:  # Show more: a GET, as a list loads more
        quay.act("more", {})
        return RedirectResponse("/feed", status_code=303)

    async def logout(request: Request) -> RedirectResponse:  # `nag`'s Not now: a GET that ends the session
        quay.signed_in, quay.saved = False, True
        return RedirectResponse(str(request.query_params.get("next") or "/compose"), status_code=303)

    async def socket(ws: WebSocket) -> None:  # `chat`: what the page sends on its socket
        await ws.accept()
        with contextlib.suppress(WebSocketDisconnect):
            while True:
                quay.messages.append(await ws.receive_text())

    async def state(request: Request) -> JSONResponse:
        return JSONResponse(quay.counts())

    async def reset(request: Request) -> JSONResponse:
        quay.reset(str(request.query_params.get("variant") or "base"))
        return JSONResponse(quay.counts())

    return Starlette(routes=[Route("/act", act, methods=["POST"]), Route("/more", more), Route("/__state", state),
                             Route("/logout", logout), WebSocketRoute("/ws", socket),
                             Route("/__reset", reset, methods=["POST"]),
                             *(Route(p, page) for p in ("/compose", "/feed", "/cart", "/posts"))])
