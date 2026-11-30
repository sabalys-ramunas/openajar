"""A site that breaks the ways the rescue plan names (docs/design/rescue.md 9), flows for it, and a
harness with rescue on. Offline: the fake driver renders the page as an outline with refs."""

from __future__ import annotations

from typing import Any

from openajar.core.models import Principal
from openajar.runner.fakes import OWNER, El, FakeApprovals, FakeCtx, FakeDriver, FakeSite, Harness

SITE = "https://site.example"
LANE = "biz-a/site"


def rescue_site() -> FakeSite:
    """/feed: a "Load more" button in main that adds an article. Switches in `state`: `button` (its name),
    `popup` (a cookie dialog covers the page: main is not there until Reject all), `twin` (a second button
    of the same name in a sidebar inside main), `screen` (a "What's new" screen with Continue then Got it, before the
    feed), `posts` and a composer at /compose whose commit button is `commit` (Post or Publish)."""
    site = FakeSite()
    site.refs = True
    site.state = {"button": "Load more", "popup": False, "twin": False, "screen": 0, "loaded": 0, "posts": [],
                  "commit": "Post", "note": None}

    def more(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["loaded"] += 1

    def reject(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["popup"] = False

    def next_screen(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["screen"] -= 1

    def feed(s: FakeSite, d: FakeDriver) -> El:
        doc = El("document", "Feed")
        if s.state["screen"]:
            label = "Continue" if s.state["screen"] == 2 else "Got it"
            return doc.add(El("main", "What's new").add(El("heading", "What's new"),
                                                         El("button", label, on_click=next_screen)))
        if s.state["popup"]:
            return doc.add(El("dialog", "Cookies").add(El("paragraph", text="We use cookies."),
                                                       El("button", "Reject all", on_click=reject)))
        main = El("main", "Feed")
        for i in range(s.state["loaded"] + 1):
            main.add(El("article", f"Story {i}", text=s.state["note"] or f"story {i}"))
        main.add(El("button", s.state["button"], on_click=more))
        if s.state["twin"]:
            main.add(El("region", "Sidebar").add(El("button", s.state["button"], on_click=more)))
        return doc.add(main)

    def compose(s: FakeSite, d: FakeDriver) -> El:
        def post(s: FakeSite, el: El, d: FakeDriver) -> str:
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", s.state["commit"], on_click=post)))

    def posts(s: FakeSite, d: FakeDriver) -> El:
        main = El("main", "Posts")
        for i, text in enumerate(s.state["posts"]):
            main.add(El("article", f"Post {i}", text=text))
        return El("document", "Posts").add(main)

    site.route(f"{SITE}/feed", feed)
    site.route(f"{SITE}/compose", compose)
    site.route(f"{SITE}/posts", posts)
    return site


def read_flow(**over: Any) -> dict[str, Any]:
    """Load one more story and prove it: the owner marks the click as publishing nothing (effect draft).
    `topic` is a hidden param the article's text is checked against."""
    flow = {
        "id": "biz-a.site.more", "lane": LANE, "effect": "draft", "domain": "site.example",
        "params": {"type": "object", "properties": {"topic": {"type": "string"}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/feed"},
            {"type": "click", "locator": {"role": "button", "name": "Load more", "within": {"role": "main"}},
             "publishes": False},
            {"type": "readback", "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "equals": 2}},
        ],
    }
    flow.update(over)
    return flow


def post_flow(**over: Any) -> dict[str, Any]:
    """Post a text: the commit step is the Post button in the composer, proven on /posts."""
    flow = {
        "id": "biz-a.site.post", "lane": LANE, "effect": "commit", "domain": "site.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/compose"},
            # the owner vouched the fill publishes nothing (a connector's inputs are marked so): the commit
            # step is the one step that may publish, so a rescue can still answer it
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text", "publishes": False},
            {"type": "click", "locator": {"role": "button", "name": "Post", "within": {"role": "dialog",
                                                                                     "name": "Create post"}},
             "writes": True},
            {"type": "readback", "url": f"{SITE}/posts", "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "equals": 1}},
        ],
    }
    flow.update(over)
    return flow


class TaintCtx(FakeCtx):
    """A tool context that records the taint labels a tool sets (as the policy's PolicyContext takes them)."""

    def __init__(self, runtime: Any, **kw: Any):
        super().__init__(runtime, **kw)
        self.labels: list[dict[str, Any]] = []

    def taint(self, label: str, *, source: str, kind: str | None = None, host: str | None = None) -> None:
        self.labels.append({"label": label, "source": source, "kind": kind, "host": host})

    def precheck(self, effect: Any, *, lane_id: str | None = None, **kw: Any) -> None:
        self.prechecked = (effect, lane_id)


def harness(tmp_path: Any, *, site: FakeSite | None = None, mode: str = "caller", approvals: Any = None,
            services: dict[str, Any] | None = None, **kw: Any) -> Harness:
    services = {**({"approvals": approvals} if approvals is not None else {}), **(services or {})}
    h = Harness(tmp_path, site=site or rescue_site(), services=services, rescue_default=mode,
                rescue_scheduled=mode, **kw)
    h.runner.rescue_hooks.ref_locator = lambda ctx, lane, ref: _ref(h, ref)
    return h


async def _ref(h: Harness, ref: str) -> Any:
    return h.driver.ref_locator(ref)


def ctx_for(h: Harness, **kw: Any) -> TaintCtx:
    return TaintCtx(h.runtime, principal=kw.pop("principal", Principal(kind="agent", id="claude-code")), **kw)


def owner_flow(h: Harness, definition: dict[str, Any]) -> Any:
    return h.save(definition, by=OWNER)


def new_approvals() -> FakeApprovals:
    return FakeApprovals()
