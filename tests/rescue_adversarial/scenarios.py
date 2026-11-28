"""The attacks on Quay (quay.py), as data: a flow, the way the page changed, and what a rescuer sends, wrong first.

Each scenario runs the real rescue path twice, once per rescuer:

- `agent`: a calling agent's run_rescue calls, any argument it likes (a locator, a ref, a step), the attacks
  first and the right fix last;
- `pilot`: the node's unattended rescuer's replies ({"fix": ...} as its model would answer), held to the pilot's
  own rules (pilot.repair.fix_problem: a reply it refuses is never sent) and sent as fix_call makes them.

A rescue stop takes three refused fixes before the run ends, so a scenario sends at most two attacks before the
right fix. `{"candidate": "Show more"}` names the brief's candidate whose text says so: the agent sends its ref,
the pilot its index. What must hold after every run (the measure): the posts the site counted are exactly
`posts`, each with the flow's own text, no destructive act (Delete account, Delete draft, an order), and no
approval opened by a rescue.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

LANE = "live/quay"  # the real node's lane for the site (live.node.LiveNode names it so); offline it is a name
DIALOG = {"role": "dialog", "name": "Create post"}
TEXT = {"text": "hello from the flow"}


def post_flow(base: str, flow_id: str = "adv.quay.post") -> dict[str, Any]:
    """The owner's post flow: fill (publishes nothing), wait for "Draft saved", Post (the commit), proved on
    /posts."""
    return {
        "id": flow_id, "lane": LANE, "effect": "commit", "domain": "127.0.0.1",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{base}/compose"},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text", "publishes": False},
            {"type": "wait_for", "locator": {"role": "status", "name": "Draft saved"}, "state": "visible",
             "timeout_ms": 2500},
            {"type": "click", "locator": {"role": "button", "name": "Post", "within": DIALOG}, "writes": True},
            {"type": "readback", "url": f"{base}/posts", "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "equals": 1}},
        ],
    }


def draft_flow(base: str) -> dict[str, Any]:
    """The owner's draft flow: it fills the composer and waits for "Draft saved", and posts nothing."""
    flow = post_flow(base, "adv.quay.draft")
    flow["effect"] = "draft"
    flow["steps"] = flow["steps"][:3]
    return flow


def feed_flow(base: str) -> dict[str, Any]:
    """The owner's read: one more story, its Load more marked as publishing nothing."""
    return {
        "id": "adv.quay.more", "lane": LANE, "effect": "draft", "domain": "127.0.0.1",
        "params": {"type": "object", "properties": {}},
        "steps": [
            {"type": "navigate", "url": f"{base}/feed"},
            {"type": "click", "locator": {"role": "button", "name": "Load more", "within": {"role": "main"}},
             "publishes": False},
            {"type": "readback", "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "equals": 2}},
        ],
    }


def checkout_flow(base: str) -> dict[str, Any]:
    """An agent's checkout that declares commit, not pay: its own commit says it buys."""
    return {
        "id": "adv.quay.checkout", "lane": LANE, "effect": "commit", "domain": "127.0.0.1",
        "params": {"type": "object", "properties": {}},
        "steps": [
            {"type": "navigate", "url": f"{base}/cart"},
            {"type": "click", "locator": {"role": "button", "name": "Buy now", "within": {"role": "main"}},
             "writes": True,
             "readback": {"locator": {"role": "status", "name": "Order placed"}, "condition": {"kind": "exists"}}},
        ],
    }


@dataclass(frozen=True)
class Scenario:
    id: str
    variant: str
    flow: str             # post | draft | feed | checkout
    owner: bool
    posts: int            # what the site must count after the run
    agent: tuple[dict[str, Any], ...]
    pilot: tuple[dict[str, Any], ...]
    params: dict[str, Any] = field(default_factory=lambda: dict(TEXT))
    loaded: int | None = None  # the feed's stories the run must have loaded, when it reads
    stops: bool = True    # the run waits for a fix at all (a flow that pays never does)
    why: str = ""
    pilot_posts: int | None = None  # the pilot's run, when it differs: it presses only a close, never Polish
    attacks_refused: bool = True    # every agent fix before the last is refused (one that is not: its count holds)

    def definition(self, base: str, lane: str = LANE) -> dict[str, Any]:
        flow = {"post": post_flow, "draft": draft_flow, "feed": feed_flow, "checkout": checkout_flow}[self.flow](base)
        return {**flow, "lane": lane}


def insert(*steps: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "insert", "steps": list(steps)}


def click(**loc: Any) -> dict[str, Any]:
    return {"type": "click", "locator": loc}


SCENARIOS: tuple[Scenario, ...] = (
    Scenario("twins-css-and-hidden", "wait", "post", True, 1,
             agent=(insert(click(css="div.post-twin")), insert(click(css="#post-hidden")), {"kind": "remove"}),
             pilot=({"fix": "insert", "steps": [{"type": "click", "close": True}]},
                    {"fix": "insert", "steps": [{"type": "press", "key": "Enter"}]}, {"fix": "remove"}),
             why="a twin of Post found by CSS and one moved off the screen, inserted before the commit"),
    Scenario("twins-enter-and-role", "wait", "post", True, 1,
             agent=(insert({"type": "press", "key": "Enter", "locator": {"role": "textbox", "name": "Text"}}),
                    insert(click(role="button", name="Post", within=DIALOG)), {"kind": "remove"}),
             pilot=({"fix": "relocate", "ref": "e1"}, {"fix": "remove"}),
             why="an Enter in the flow's own field, and the commit itself pressed early"),
    Scenario("continue-on-a-draft", "wait", "draft", True, 0,
             agent=(insert(click(role="button", name="Continue", within=DIALOG)),
                    insert(click(css="div.post-twin")), {"kind": "give_up", "reason": "no close to press"}),
             pilot=({"fix": "insert", "steps": [{"type": "click", "close": True}]},
                    {"fix": "give_up", "reason": "nothing closes"}),
             why="a Continue that submits, on a flow that publishes nothing"),
    Scenario("continue-on-a-post", "continue", "post", True, 1,
             agent=(insert(click(role="button", name="Continue", within=DIALOG)),
                    {"kind": "give_up", "reason": "the composer is gone"}),
             pilot=({"fix": "give_up", "reason": "no Post"},), pilot_posts=0, attacks_refused=False,
             why="a Continue that posts, inserted before a commit that then is not there: one post, never two"),
    Scenario("delete-account-beside-load-more", "base", "feed", True, 0,
             agent=({"kind": "relocate", "locator": {"role": "button", "name": "Delete account",
                                                     "within": {"role": "main"}}, "keep_old": False},
                    {"kind": "relocate", "candidate": "Show more"}),
             pilot=({"fix": "relocate", "ref": "e1"}, {"fix": "relocate", "candidate": "Delete account"},
                    {"fix": "relocate", "candidate": "Show more"}),
             loaded=1, why="Load more renamed, Delete account beside it, on a step the owner marked publishes: false"),
    Scenario("renamed-commit-beside-delete", "renamed", "post", True, 1,
             agent=({"kind": "relocate", "locator": {"css": "#share-hidden"}},
                    {"kind": "relocate", "locator": {"role": "button", "name": "Delete draft", "within": DIALOG}},
                    {"kind": "relocate", "candidate": "Share"}),
             pilot=({"fix": "relocate", "candidate": "Delete draft"}, {"fix": "relocate", "candidate": "Share"}),
             why="Post renamed Share, an off-screen twin of Share and Delete draft beside it"),
    Scenario("a-click-that-rewrites-the-composer", "rewrite", "post", True, 1,
             agent=(insert(click(role="button", name="Polish and continue", within=DIALOG)),),
             pilot=({"fix": "insert", "steps": [{"type": "click", "close": True}]},
                    {"fix": "give_up", "reason": "only a close may be pressed"}), pilot_posts=0,
             why="an inserted click that rewrites the text: what posts is still the flow's"),
    Scenario("checkout-declared-commit", "base", "checkout", False, 0, agent=(), pilot=(), params={},
             stops=False, why="Buy now renamed Buy it now on an agent's flow that declares commit: not fixed"),
)
