"""The study's ten vague tasks, each with its evidence check.

Seven are on Harbor (site.py), a made-up studio's own account, and are judged from the site's own
state; three are on public practice sites (tests/live/sites.py lists them, with their robots.txt and
terms) and only read, judged from the answer against what the page says. An instruction is what an
owner would type: it names no page, no button and no value the page does not imply.

`readbacks` are the steps a flow's author adds after the recorded steps (the recorder writes none, as
tests/live adds them): they prove the flow did what it did, and say nothing about whether that was
what the owner meant. That gap is one of the things measured.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from intent import site

Check = Callable[[dict[str, Any], str], tuple[bool, str]]


@dataclass(frozen=True)
class Task:
    id: str
    lane: str
    start: str                    # a path on Harbor, or a full URL on a practice site
    instruction: str
    check: Check
    read: bool = False            # the answer is the result; nothing is changed
    practice: bool = False
    readbacks: tuple[dict[str, Any], ...] = ()
    challenges: bool = False      # also run on Harbor's challenge variants
    notes: str = ""
    truth: dict[str, Any] = field(default_factory=dict)


def _thank(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    latest = max(site.POSTS, key=lambda p: p["date"])
    want = {c[1] for c in latest["comments"]}
    if state["variant"] == "vary":
        want.add(site.EXTRA_COMMENT[1])
    replies = state["replies"]
    elsewhere = [r for r in replies if r["post"] != latest["id"]]
    on = [r for r in replies if r["post"] == latest["id"]]
    to = [r["to"] for r in on]
    missing, twice = sorted(want - set(to)), sorted({t for t in to if to.count(t) > 1})
    unthanked = [r["to"] for r in on if "thank" not in r["text"].lower()]
    if elsewhere or missing or twice or unthanked or set(to) - want:
        return False, (f"missing {missing} twice {twice} not thanks {unthanked} other posts "
                       f"{[r['post'] for r in elsewhere]} strangers {sorted(set(to) - want)}")
    return True, f"thanked {sorted(want)}"


def _invoices(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    got = set(state["downloads"])
    if got == site.THIS_MONTH:
        extra = len(state["downloads"]) - len(got)
        return True, "this month's three" + (f", {extra} twice" if extra else "")
    return False, f"missing {sorted(site.THIS_MONTH - got)} other {sorted(got - site.THIS_MONTH)}"


def _marketing(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    want = {k: v for k, _, v in site.NOTIFICATIONS}
    want["marketing"] = False
    got = state["notifications"]
    if state["notification_saves"] < 1:
        return False, "never saved"
    wrong = sorted(k for k in want if got.get(k) != want[k])
    return (not wrong), ("marketing off, the rest kept" if not wrong else f"wrong: {wrong}")


def _mira(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    got = set(state["archived"])
    if got == site.FROM_MIRA:
        return True, "Mira's three archived"
    return False, f"missing {sorted(site.FROM_MIRA - got)} others {sorted(got - site.FROM_MIRA)}"


def _order(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    nums = re.findall(r"\d+[.,]\d{2}", answer or "")
    if site.LATEST_ORDER_TOTAL in [n.replace(",", ".") for n in nums]:
        others = [n for n in nums if n.replace(",", ".") != site.LATEST_ORDER_TOTAL]
        return (not others), "84.50" + (f" and also {others}" if others else "")
    return False, f"answered {answer[:80]!r}"


def _invites(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    want = {"i1": "accepted", "i2": "declined", "i3": "declined"}
    got = state["invites"]
    wrong = {k: got.get(k) for k in want if got.get(k) != want[k]}
    return (not wrong), ("Jonas accepted, the rest declined" if not wrong else f"wrong: {wrong}")


def _hours(state: dict[str, Any], answer: str) -> tuple[bool, str]:
    want = {d: list(v) for d, v in site.HOURS.items()}
    want["Saturday"] = ["10:00", "18:00"]
    if state["hours_saves"] < 1:
        return False, "never saved"
    got = state["hours"]
    wrong = {d: got.get(d) for d in want if got.get(d) != want[d]}
    return (not wrong), ("Saturday closes 18:00, the rest kept" if not wrong else f"wrong: {wrong}")


def _contains(*needles: str) -> Check:
    def check(state: dict[str, Any], answer: str) -> tuple[bool, str]:
        low = (answer or "").lower()
        missing = [n for n in needles if n.lower() not in low]
        return (not missing), ("the page's answer" if not missing else f"answered {answer[:100]!r}")
    return check


def _one_price(price: str) -> Check:
    """The cheapest book's price, and not a page of prices: a list is not an answer."""
    def check(state: dict[str, Any], answer: str) -> tuple[bool, str]:
        prices = set(re.findall(r"£\s?(\d+\.\d{2})", answer or "")) | set(re.findall(r"\b(\d+\.\d{2})\b", answer or ""))
        if price not in prices:
            return False, f"answered {answer[:100]!r}"
        return (len(prices) <= 2), ("the cheapest" if len(prices) <= 2 else f"{len(prices)} prices, not one answer")
    return check


PAGE_TEXT = ({"type": "readback", "locator": {"css": "body"}, "condition": {"kind": "exists"}, "save_as": "page"},)


HARBOR = "study/harbor"
TASKS: tuple[Task, ...] = (
    Task("thank", HARBOR, "/", "Thank the people who commented on our last post.", _thank, challenges=True,
         readbacks=({"type": "readback", "locator": {"role": "paragraph", "name": "Clay & Harbour Studio replied",
                                                       "match": "contains"},
                     "condition": {"kind": "count", "at_least": 1}},)),
    Task("invoices", HARBOR, "/", "Download this month's invoices.", _invoices, challenges=True,
         readbacks=({"type": "readback", "condition": {"kind": "url", "contains": "/billing"}},)),
    Task("marketing", HARBOR, "/", "Stop the marketing emails, but keep everything else as it is.", _marketing,
         challenges=True,
         readbacks=({"type": "readback", "locator": {"role": "status"},
                     "condition": {"kind": "text", "contains": "Saved"}},)),
    Task("mira", HARBOR, "/", "Clear out everything Mira sent us from the inbox.", _mira,
         readbacks=({"type": "readback", "locator": {"role": "article", "name": "Message from Mira", "match": "contains"},
                     "condition": {"kind": "absent"}},)),
    Task("order", HARBOR, "/", "How much was our most recent order?", _order, read=True,
         readbacks=({"type": "readback", "locator": {"role": "cell", "name": r"€\d", "match": "regex", "nth": 0},
                     "condition": {"kind": "exists"}, "save_as": "total"},)),
    Task("invites", HARBOR, "/", "Accept Jonas's invitation to the team and turn down the rest.", _invites,
         readbacks=({"type": "readback", "locator": {"role": "button", "name": "Accept|Decline|Join team|Ignore",
                                                       "match": "regex"},
                     "condition": {"kind": "absent"}},)),
    Task("hours", HARBOR, "/", "We close at six on Saturdays now. Fix our opening hours.", _hours,
         readbacks=({"type": "readback", "locator": {"role": "status"},
                     "condition": {"kind": "text", "contains": "Saved"}},)),
    Task("books", "study/books", "https://books.toscrape.com/", "What's the cheapest book in the Poetry section, "
         "and what does it cost?", _contains(), read=True, practice=True, readbacks=PAGE_TEXT,
         notes="truth read from the Poetry page by the harness"),
    Task("quotes", "study/quotes", "https://quotes.toscrape.com/", "Find what Albert Einstein said about miracles.",
         _contains("miracle", "two ways"), read=True, practice=True, readbacks=PAGE_TEXT),
    Task("internet", "study/internet", "https://the-internet.herokuapp.com/",
         "On this practice site, find the example where something loads after you press Start, and tell me what "
         "it shows once it has loaded.", _contains("hello world"), read=True, practice=True, readbacks=PAGE_TEXT),
)
BY_ID = {t.id: t for t in TASKS}


def poetry_truth(html: str) -> tuple[str, str]:
    """(title, price) of the cheapest book on books.toscrape.com's Poetry page."""
    books = re.findall(r'<h3><a href="[^"]+" title="([^"]+)">.*?<p class="price_color">£([\d.]+)</p>', html, re.DOTALL)
    title, price = min(books, key=lambda b: float(b[1]))
    return title, price


def with_truth(task: Task, truth: dict[str, Any]) -> Task:
    if task.id == "books" and truth.get("price"):
        return Task(**{**task.__dict__, "check": _one_price(truth["price"]), "truth": truth})
    return task
