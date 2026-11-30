"""What the offline driver's page sends (runner.fakes.FakeDriver), so the write-proof window (docs/design/rescue.md
13, D7.1) holds offline as it holds on a real browser: the same verdict (openajar.node.egress.write_window.judge)
on the same facts, a method, a URL and a body.

A FakeSite's `state` is what its server holds, and by the tests' habit some of what its page shows. The keys in
`FakeSite.server` (SERVER_KEYS unless a test names others) are the server's: a click handler or an after-hook
that changes one of them sent a write, a POST to the page's URL. What the POST carries is what a browser's would
(round 7, W14): a click on a form's submitter (a button of type submit or image, or a button with no type inside a
form or a dialog, as HTML makes it) sends the form, that is what the page's fields hold, the form's own hidden
fields (`FakeSite.form`, FORM_KEYS unless a test names others: an audience chosen in the page, who posts) and the
submitter; any other control's write carries only what it changed (a like names the like). An after-hook's write
(the page reacting to an input: an Enter that submits) sends the form too. Any other key is the page's own (a
screen shown, a list loaded with a GET). A page can also send a request itself (`FakeDriver.send`), to its own site
or to another one (a consent vendor), with any method (a GET that logs out) and any body (one that is not text).

The keys in `FakeSite.sockets` (SOCKET_KEYS unless a test names others) that are not the server's travel on the
page's open WebSocket: a change of one is a message (method "WS") the window judges like any write (R7.3). With
`FakeDriver.holds_sockets` False the driver is a browser that cannot hold them (Camoufox takes route_web_socket and
routes nothing): a message leaves and the window judges it after the fact (write_window.leaked), and a rescue's step
does not act while the page holds one open to the site (`FakeSite.open_sockets`, write_window.unheld_socket). While a
rescue's own step acts on such a browser the guard's send gate holds every socket message in the page (guard_window):
it never leaves, and one to the site is a socket the step opened, which fails the step before it acted
(write_window.opened). `FakeDriver.gates_sockets` False is a page the gate does not reach (a worker's socket, a frame
or popup the click opened): its messages leave and are judged after the fact as before. A click
that sends the page to another URL is a navigation (a GET the window reads: one a rescue's added step sets off is
aborted, and the page stays). A write a hook makes later, when the driver next acts, is a delayed write.

While a window is open, a write it refuses never reaches the server: the server's keys are put back as they were
before the handler ran (the request was aborted before it left), and what the page's own keys changed stays, as
it would in a browser. `requests` holds every write that left, `held` every one a window held back.

`form_state` reads a form as the node's driver does (FlowDriver.form_state, R7.1 and R7.2): each control's state
in the commit's form or anchor, the form's hidden fields, and how many controls there send the form.
"""

from __future__ import annotations

import contextlib
import copy
import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any

# what a test site's server holds: what a press that posts, likes, deletes, buys or saves changes
SERVER_KEYS = frozenset({"posts", "likes", "deleted", "delete", "archived", "visibility", "sent", "saved", "orders",
                         "submitted", "discarded", "comments", "follows", "reposts", "messages", "charged"})
# what a test site's page keeps in its forms' own fields (a hidden input, the audience a menu chose, who posts):
# sent with the form's submission, and read by form_state
FORM_KEYS = frozenset({"public", "as_page", "audience"})
# what a test site's page sends on its open WebSocket (a chat's message), when the server's keys leave it out
SOCKET_KEYS = frozenset({"messages"})
_FORMS = ("form", "dialog")
_CHOICES = frozenset({"textbox", "searchbox", "combobox", "checkbox", "radio", "switch", "option", "listbox",
                      "slider", "spinbutton", "menuitemradio", "menuitemcheckbox"})
_CHOICE_ATTRS = ("checked", "aria-checked", "aria-pressed", "aria-selected", "selected", "value")
_MISSING = object()


@dataclass
class FakeRequest:
    method: str
    url: str
    body: bytes | None = None
    why: str | None = None
    nav: bool = False


class FakeRequestsMixin:
    """FakeDriver's requests (the module docstring)."""

    site: Any
    url: str
    values: dict[str, str]

    def _requests_init(self) -> None:
        self.requests: list[FakeRequest] = []  # every write that left
        self.held: list[FakeRequest] = []  # every write a window held back
        self.window: Any = None  # the open write_window.WindowLog, or None
        self.holds_sockets = True  # False: a browser that cannot hold what the page sends on a socket (the docstring)
        self.gates_sockets = True  # on such a browser, the guard's send gate reaches the page's sockets (the docstring)

    def _server_keys(self) -> frozenset[str]:
        keys = getattr(self.site, "server", None)
        return frozenset(keys) if keys is not None else SERVER_KEYS

    def _form_keys(self) -> frozenset[str]:
        keys = getattr(self.site, "form", None)
        return frozenset(keys) if keys is not None else FORM_KEYS

    def _socket_keys(self) -> frozenset[str]:
        keys = getattr(self.site, "sockets", None)
        return (frozenset(keys) if keys is not None else SOCKET_KEYS) - self._server_keys()

    def _hidden(self) -> dict[str, Any]:
        return {k: self.site.state[k] for k in sorted(self._form_keys()) if k in self.site.state}

    def _body(self, changed: dict[str, Any], submitter: Any = None, *, form: bool = True) -> bytes:
        """What the write carries: the form (the page's fields, its hidden fields, the submitter) for a form's
        submission, else only what it changed (the module docstring)."""
        doc: dict[str, Any] = {"changed": changed}
        if form:
            doc["form"] = {**self.values, **self._hidden()}
        if submitter is not None and submitter.key:  # a submitter with a name sends it (HTML's name=value)
            doc["submitter"] = submitter.key
        return json.dumps(doc, default=str, ensure_ascii=False).encode()

    def send(self, method: str, url: str, body: bytes | str | None = None) -> bool:
        """The page sends a request itself: True when it left, False when a window held it back."""
        raw = body.encode() if isinstance(body, str) else body
        return self._leave(FakeRequest(method.upper(), url, raw))

    def _leave(self, req: FakeRequest) -> bool:
        from openajar.node.egress import write_window as ww

        if self.window is not None and req.method == "WS" and not self.holds_sockets and self.window.gated:
            # the send gate held it in the page; none to the site was open as the step began (unheld_socket), so the
            # step opened this one
            req.why = ww.opened(self.window, req.url) or "the send gate held it while a rescue's step acted"
            self.held.append(req)
            return False
        if self.window is not None and req.method == "WS" and not self.holds_sockets:
            ww.leaked(self.window, req.method, req.url, lambda: req.body)  # it left: judged after the fact
        elif self.window is not None:
            headers = {"content-type": "application/json"} if (req.body or b"")[:1] == b"{" else {}
            verdict = ww.decide(self.window, req.method, req.url, lambda: req.body, nav=req.nav, headers=headers)
            if verdict in (ww.ABORT, ww.DROP):
                req.why = self.window.blocked[-1]["why"] if self.window.blocked else None
                self.held.append(req)
                return False
        if req.method not in ww.SAFE_METHODS:
            self.requests.append(req)
        return True

    def _page_acts(self, act: Callable[[], Any], element: Any = None) -> Any:
        """Run what the page does on an input (a click handler on `element`, an after-hook); a change it made to the
        server's keys is a write it sent, and a change to a socket key a message on the page's socket, each judged by
        the window (the module docstring)."""
        keys, sockets = self._server_keys(), self._socket_keys()
        state = self.site.state
        before = {k: copy.deepcopy(state[k]) if k in state else _MISSING for k in keys | sockets}
        out = act()
        changed = {k: state.get(k) for k in keys if state.get(k, _MISSING) != before[k]}
        sent = {k: state.get(k) for k in sockets if state.get(k, _MISSING) != before[k]}
        submitter = element if element is not None and self.submits(element) else None
        body = self._body(changed, submitter, form=element is None or submitter is not None)
        if changed and not self._leave(FakeRequest("POST", self.url, body)):
            self._put_back(changed, before)
        ws = "wss://" + self.url.split("://", 1)[-1]
        if sent and not self._leave(FakeRequest("WS", ws, json.dumps(sent, default=str, ensure_ascii=False).encode())):
            self._put_back(sent, before)
        return out

    def _put_back(self, changed: dict[str, Any], before: dict[str, Any]) -> None:
        for k in changed:  # aborted before it left: the server never saw it
            if before[k] is _MISSING:
                self.site.state.pop(k, None)
            else:
                self.site.state[k] = before[k]

    @staticmethod
    def submits(el: Any) -> bool:
        """Is this element a form's submitter: a button of type submit or image, or a button with no type inside a
        form or a dialog (HTML's default for a button in a form)?"""
        if el.role != "button":
            return False
        kind = str(el.attrs.get("type", "")).lower()
        if kind in ("submit", "image"):
            return True
        return not kind and any(a.role in _FORMS for a in _parents(el))

    def navigates(self, goto: str) -> bool:
        """A click that sends the page to `goto`: a navigation the window reads (True when it may go)."""
        return self.window is None or self._leave(FakeRequest("GET", goto, nav=True))

    async def form_state(self, locator: Any, exclude: list[Any] | None = None) -> dict[str, Any] | None:
        """FlowDriver.form_state over the fake's tree: for the form or dialog around the element `locator` finds (or
        that element itself when it is one), {"controls": {key: state}, "submits": how many controls send it,
        "sending": their names}, leaving out what `exclude` finds (the flow's own inputs). None when it finds none."""
        from openajar.core.action_words import sends
        from openajar.runner.fakes import resolve_all, resolve_one

        try:
            el = resolve_one(self.root, locator)
        except Exception:  # noqa: BLE001 - an anchor that is not one element is no form
            return None
        root = el if el.role in _FORMS else next((a for a in _parents(el) if a.role in _FORMS), el)
        skip: set[int] = set()
        for loc in exclude or []:
            try:
                skip.update(id(e) for e in resolve_all(self.root, loc))
            except Exception:  # noqa: BLE001, S112 - an input that is not on the page leaves nothing out
                continue
        controls: dict[str, Any] = {f"hidden:{k}": json.dumps(v, default=str) for k, v in self._hidden().items()}
        sending: list[str] = []
        for i, c in enumerate(_under(root)):
            # a form's submitter as FakeDriver.kinds reads one (type submit or image), or a button named to send, that a
            # person can see (a box of no size, or one a test marked unseen, is no choice anybody makes)
            seen = not c.attrs.get("unseen") and c.attrs.get("box", "1,1,9,9").split(",")[2:] != ["0", "0"]
            if c.role == "button" and seen and (str(c.attrs.get("type", "")).lower() in ("submit", "image")
                                                or sends(c.name)):
                sending.append(c.name)
            if id(c) in skip:
                continue
            choice = c.role in _CHOICES or (c.role == "button" and ("aria-pressed" in c.attrs or
                                                                    "aria-haspopup" in c.attrs))
            if choice:
                key = c.key or f"{c.role}:{c.name}:{i}"
                st = {a: c.attrs[a] for a in _CHOICE_ATTRS if a in c.attrs}
                st["value"] = self.values.get(c.key or c.name, st.get("value"))
                if c.role == "button":
                    st["name"] = c.name
                controls[key] = json.dumps(st, sort_keys=True, default=str)
        return {"controls": controls, "submits": len(sending), "sending": sending}

    @contextlib.asynccontextmanager
    async def write_window(self, scope: Any) -> AsyncIterator[Any]:
        """FlowDriver.write_window: the window for one step, judged as the lane's guard judges it. A browser that cannot
        hold sockets opens none for a rescue's step while the page holds one open to the site (EngineError), and opens
        one with the send gate on for a rescue's own step (the module docstring)."""
        from openajar.core.errors import EngineError
        from openajar.node.egress import write_window as ww

        if not self.holds_sockets:
            refused = ww.unheld_socket(scope, self._open_sockets())
            if refused is not None:
                raise EngineError(refused)
        log, previous = ww.WindowLog(scope), self.window
        log.gated = not self.holds_sockets and self.gates_sockets and scope.why in ww.RESCUE_ACTS
        self.window = log
        try:
            yield log
        finally:
            self.window = previous

    def _open_sockets(self) -> list[str]:
        """The sockets the page holds open now (FakeSite.open_sockets: a list, or (site, driver) -> a list)."""
        found = getattr(self.site, "open_sockets", None) or ()
        return list(found(self.site, self) if callable(found) else found)

    @contextlib.asynccontextmanager
    async def elsewhere(self) -> AsyncIterator[Any]:
        """FlowDriver.elsewhere: a page of its own on the same site (a side tab), for a readback on another page read
        before a rescue's step acts (rescue.own_proof). It shares the site and the window, never this page's
        fields, hooks or log."""
        other = type(self)(self.site)
        other.window, other.holds_sockets, other.gates_sockets = self.window, self.holds_sockets, self.gates_sockets
        try:
            yield other
        finally:
            self.requests += other.requests
            self.held += other.held


def _parents(el: Any) -> list[Any]:
    out, cur = [], el.parent
    while cur is not None:
        out.append(cur)
        cur = cur.parent
    return out


def _under(el: Any) -> list[Any]:
    out: list[Any] = []
    for c in el.children:
        out.append(c)
        out.extend(_under(c))
    return out
