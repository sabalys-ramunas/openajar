"""The write-proof window (docs/design/rescue.md 2 and 13, D7.1): what a step a rescue added, moved or replays may
send while it acts. One verdict, `window_verdict`, that the lane's egress guard (LaneGuard.write_window, guard_window.py)
and the offline driver (runner.fakes) both call, so a test offline holds the rule a real browser holds.

Outside the flow's own commit step, nothing a rescue adds, changes or does may send a write to the site. While a
window is open, a request of the page that could change state is aborted before it leaves:

- a GET, a HEAD, an OPTIONS or a QUERY goes (by HTTP's own rule it changes nothing; a CORS preflight sends no body;
  a QUERY, the IETF's GET with a body, unless the lane's rules name it a write), except
  for a rescue's own step: a top-level navigation a step a rescue added sets off is aborted, and so is a GET to the
  site whose address names an act that ends a session, deletes or pays (core.action_words.path_words: a link
  "Not now" to /logout), round 7's R7.3;
- any other method to the flow's site (its registrable domain, or a host one of the lane's effect rules names
  for a write or a commit) is aborted, and the step fails with `rescue_would_write`. A form posted, a
  `sendBeacon`, a fetch or an XHR with a body, and a message on a WebSocket (method "WS") are all such a request:
  the guard sees the request, not its name;
- a write to another registrable domain (a consent vendor recording a choice, analytics) is aborted too, and
  is no failure of the step: it cannot post on the flow's site. `third_party` lets it go instead (a dismiss,
  when the evidence of docs/design/rescue.md 13 D7.1 says a dismiss needs it);
- a commit (`commit` or `carry` set) may send its one submission. With a shape recorded when the flow was
  verified (commit_shape, R7.1) only a request of that shape goes: the same method, host and path, no other key,
  the same words in its fields, the flow's text where it was. Without one, a relocated commit's (`strict`) must
  carry every text the flow entered since its last navigate on word boundaries (`carries`); a body that cannot be
  read, or a flow that entered nothing to carry, is aborted. The flow's own commit after a rescue's step acted
  (`flow_commit`, R7.3) is held to the text it entered when it entered one. Every write after that one is aborted
  and noted, never a failure: the commit already went;
- a quiet window (`quiet`: a replay's step, the steps after a rescue's and after the commit, the time between
  steps) aborts every write and notes it, failing nothing;
- a record window (`record`: the flow's own commit on a run no rescue touched) holds nothing and keeps the shape of
  the commit's one submission, which the run stores once it is verified (R7.1).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from openajar.node.egress.constants import SAFE_METHODS
from openajar.node.egress.shapes import normalise_text
from openajar.node.egress.sites import host_of

GO, COMMIT, ABORT, DROP = "go", "commit", "abort", "drop"
WHY = ("added", "relocated", "commit", "replay", "reused", "look", "read", "record", "after", "flow_commit", "quiet")
# a step a rescue added, moved or replays, acting now: what opens the run's window (R7.3), and what never acts while
# the page holds a WebSocket to the site that the browser cannot hold (unheld_socket)
RESCUE_ACTS = frozenset({"added", "reused", "relocated", "commit", "replay"})
# a safe method that carries a body (the IETF's HTTP QUERY, a GET with a body): practicesoftwaretesting.com's API
# sends every search and filter with it. A read like a GET, unless the lane's rules name it a write
READ_WITH_BODY = frozenset({"QUERY"})
MAX_KEPT = 20


def _registrable(host: str) -> str:
    from openajar.vault.domains import registrable_domain

    try:
        return registrable_domain(host) or host
    except Exception:  # noqa: BLE001 - a host the list cannot read is its own site
        return host


@dataclass(frozen=True)
class WriteScope:
    """One step's window. `why`: what it is (WHY). `site`: the flow's domain. `hosts`: more hosts that are the
    site's own (the hosts of the lane's effect rules for it). `third_party`: let writes to other sites go.
    `carry`: a relocated commit's texts, the flow's own entered content its one submission must carry. `quiet`: a
    write to the site is aborted and noted, never a failure of the step (a replay's: rescue.window)."""
    why: str
    site: str
    path: str = ""
    hosts: frozenset[str] = frozenset()
    third_party: bool = False
    carry: tuple[str, ...] = ()
    commit: bool = False
    quiet: bool = False
    shape: dict[str, Any] | None = None  # the commit request recorded when the flow was verified (commit_shape)
    submitter: tuple[str, str] | None = None  # a record window's commit element's name and value

    @property
    def strict(self) -> bool:
        """A commit a rescue relocated (R7.1): no recorded shape, no text to carry or an unreadable body, aborted."""
        return self.why == "commit"

    @property
    def record(self) -> bool:
        """The flow's own commit on a run with no rescue: nothing held, the shape of its one submission kept."""
        return self.why == "record"

    def own(self, url: str) -> bool:
        """Is this URL on the flow's site: its registrable domain, or a host named as the site's own?"""
        host = host_of(url) or ""
        if not host:
            return True  # a request whose host cannot be read is counted as the site's (fail closed)
        site = (host_of(f"https://{self.site}") or self.site).lower()
        if host == site or host.endswith(f".{site}") or _registrable(host) == _registrable(site):
            return True
        return any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in self.hosts)


MIN_CARRIED = 3  # letters or digits a text needs before a body that holds it says anything (W9)


def _bounded(raw: str) -> tuple[str, set[int]]:
    """`raw` as normalise_text reads it (letters and digits, case folded) and the positions where a word may start or
    end in it: wherever anything else stood (a space, punctuation, a tag, a JSON key's quote)."""
    from openajar.node.egress.shapes import decoded_text

    out: list[str] = []
    bounds = {0}
    for c in decoded_text(raw, tag="\x00"):
        for ch in c.casefold():
            if ch.isalnum():
                out.append(ch)
            else:
                bounds.add(len(out))
    norm = "".join(out)
    bounds.add(len(norm))
    return norm, bounds


def _carried(needle: str, norm: str, bounds: set[int]) -> bool:
    at = norm.find(needle)
    while at >= 0:
        if at in bounds and at + len(needle) in bounds:
            return True
        at = norm.find(needle, at + 1)
    return False


def carries(texts: Iterable[str], body: bytes | None) -> bool | None:
    """Does this body carry every one of `texts`, as the commit gate reads typed text (shapes.normalise_text), and on
    word boundaries: "hi" is not carried by "this", nor "Yes" by "yesterday" (round 7, W9)? A text of fewer than
    MIN_CARRIED letters or digits (only emoji or punctuation, or "ok") is carried by nothing: a body cannot be told
    to hold it. None when the body cannot be read (none, or not text): the window aborts that for a relocated
    commit (R7.1)."""
    if body is None:
        return None
    try:
        raw = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    wanted = [normalise_text(t) for t in texts]
    if not wanted:
        return None
    if any(len(w) < MIN_CARRIED for w in wanted):
        return False
    norm, bounds = _bounded(raw)
    return all(_carried(w, norm, bounds) for w in wanted)


# the steps whose own GETs are read too: a rescue's added or moved step never loads another page (a top-level
# navigation it sets off is aborted), and never sends a GET whose path says it ends a session, deletes or pays
# (R7.3: a "Not now" link to /logout)
_RESCUE_STEPS = frozenset({"added", "reused", "relocated", "commit", "look"})
_NO_NAV = frozenset({"added", "reused"})


def _safe_verdict(scope: WriteScope, method: str, url: str, own: bool, nav: bool) -> tuple[str, str | None]:
    """A GET, HEAD, OPTIONS or QUERY: it goes, but for a rescue's step one that loads another page or names an act that
    ends a session, deletes or pays."""
    from openajar.core.action_words import path_words

    if scope.why not in _RESCUE_STEPS:
        return GO, None
    if nav and scope.why in _NO_NAV:
        return ABORT, f"it loaded another page ({host_of(url) or '?'}), which a step a rescue added never does"
    words = path_words(url) if own else []
    if words:
        return ABORT, f"a {method.upper()} whose address says {words[0]!r}, which ends a session, deletes or pays"
    return GO, None


def _commit_verdict(scope: WriteScope, method: str, url: str, body: Callable[[], bytes | None],
                    headers: dict[str, str] | None, other_write: str | None) -> tuple[str, str | None]:
    """The commit's one submission (R7.1): the recorded shape when there is one; else, for a relocated commit, the
    flow's text carried on word boundaries (a body that cannot be read, or a flow that entered nothing, is aborted);
    for the flow's own commit after a rescue's step, the flow's text when it entered one."""
    if other_write:
        return ABORT, (f"the commit sent {other_write}, which the site's rules name a write that is no commit")
    what = "the step a rescue relocated onto the commit" if scope.strict else "the commit"
    if scope.shape:
        from openajar.node.egress.commit_shape import problem

        why = problem(scope.shape, method, url, headers, body(), scope.carry)
        if why is not None:
            return ABORT, f"{what} sent {why}: not the request the flow's commit sent when it was verified"
        return COMMIT, None
    if scope.strict and not scope.carry:
        return ABORT, (f"{what} sent a {method.upper()} to {host_of(url) or 'the site'}, the flow entered no text it "
                       "could carry, and no request of the flow's commit was recorded to compare it with")
    got = carries(scope.carry, body()) if scope.carry else True
    if got is False or (scope.strict and got is None):
        how = "that cannot be read" if got is None else "that does not carry what the flow entered"
        return ABORT, f"{what} sent a {method.upper()} to {host_of(url) or 'the site'} {how}"
    return COMMIT, None


def window_verdict(scope: WriteScope, method: str, url: str, body: Callable[[], bytes | None], *, committed: bool,
                   site_write: bool = False, known_read: bool = False, other_write: str | None = None,
                   nav: bool = False, headers: dict[str, str] | None = None) -> tuple[str, str | None]:
    """(GO | COMMIT | ABORT | DROP, why). `committed`: the window's one commit submission went already.
    `site_write`: the lane's effect rules name this request a write or a commit (the site's own, whatever its
    host). `known_read`: they name it a read the guard can verify (a GraphQL query by POST): it goes.
    `other_write`: the rule that names it a write that is no commit (a like, a delete): never a commit's one
    submission, whatever it carries. `nav`: a top-level navigation. A WebSocket message the page sends is method
    "WS" (R7.3): a write like any other."""
    own = site_write or scope.own(url)
    reads = method.upper() in SAFE_METHODS or (method.upper() in READ_WITH_BODY and not site_write and not other_write)
    if scope.record:
        sends = not reads and own and not committed
        return (COMMIT if sends else GO), None
    if reads:
        return _safe_verdict(scope, method, url, own, nav)
    if not own:
        if scope.third_party:
            return GO, None
        return DROP, f"a {method.upper()} to another site ({host_of(url) or '?'}) while a rescue's step acted"
    if known_read and not site_write:
        return GO, None
    if scope.carry or scope.commit:
        if committed:
            return DROP, f"a second {method.upper()} after the commit's one submission"
        return _commit_verdict(scope, method, url, body, headers, other_write)
    if scope.quiet:
        return DROP, f"a {method.upper()} to {host_of(url) or 'the site'} while a rescue's window held writes"
    return ABORT, f"the step sent a {method.upper()} to {host_of(url) or 'the site'}"


@dataclass
class WindowLog:
    """What one window saw: the requests it held back (method, url, why, whether that fails the step) and
    whether its one commit submission went."""
    scope: WriteScope
    blocked: list[dict[str, Any]] = field(default_factory=list)
    committed: bool = False
    shape: dict[str, Any] | None = None  # the shape of the commit's one submission (R7.1)
    sockets: bool = True  # False: this browser could not hold the page's WebSocket messages (R7.3)
    gated: bool = False  # the guard's send gate holds what the page sends on a socket while this window is open

    def note(self, method: str, url: str, verdict: str, why: str | None) -> None:
        if verdict == COMMIT:
            self.committed = True
        if verdict in (ABORT, DROP) and len(self.blocked) < MAX_KEPT:
            self.blocked.append({"method": method.upper(), "url": url, "why": why, "fails": verdict == ABORT})

    def failure(self) -> dict[str, Any] | None:
        """The first request held back that fails the step: none once the commit's one submission went, unless a
        message the window would have held left anyway (`left`: a socket the browser cannot hold), which always does."""
        left = next((b for b in self.blocked if b.get("left")), None)
        if left is not None:
            return left
        if self.committed:
            return None
        return next((b for b in self.blocked if b["fails"]), None)


def unheld_socket(scope: WriteScope, open_urls: Iterable[str]) -> str | None:
    """Why a rescue's step may not act now, or None. Camoufox (Juggler) takes BrowserContext.route_web_socket without an
    error and routes nothing, so a message the page sends on a socket reaches the server before any window could judge
    it. A step a rescue added, moved or replays (RESCUE_ACTS) therefore never acts while the page holds an open
    WebSocket to the flow's site that the browser does not hold (`open_urls`): one click could send on it."""
    if scope.why not in RESCUE_ACTS:
        return None
    for url in open_urls:
        if scope.own(url):
            return (f"the page holds an open WebSocket to {host_of(url) or 'the site'} and this browser cannot hold what "
                    "is sent on it, so a rescue's step does not act while it is open")
    return None


def opened(log: WindowLog, url: str) -> str | None:
    """A WebSocket to the flow's site that opened while a rescue's own step acted (RESCUE_ACTS), on a browser that
    cannot hold it: noted as a write the window held, so the step fails as not acted (none once the commit's one
    submission went), as unheld_socket would have refused it had the socket been open first. While the window is
    gated (`gated`: the guard's send gate stood in for the page's send) what the page sent on it never left; a
    message that left anyway (a frame the gate did not reach) is noted by `leaked` too, and that one counts as acted.
    Noted once per socket URL; the reason, or None for any other socket or window."""
    if log.scope.why not in RESCUE_ACTS or not log.scope.own(url):
        return None
    if any(b.get("opened") and b["url"] == url for b in log.blocked):
        return None
    held = "; what the page sent on it while the step acted was kept from the server" if log.gated else ""
    why = (f"the step opened a WebSocket to {host_of(url) or 'the site'} and this browser cannot hold what is sent on "
           f"it{held}")
    if len(log.blocked) < MAX_KEPT:
        log.blocked.append({"method": "WS", "url": url, "why": why, "fails": True, "opened": True})
    return why


def leaked(log: WindowLog, method: str, url: str, body: Callable[[], bytes | None]) -> str:
    """A message that left before anything could judge it (sent on a socket the browser does not hold), judged after
    the fact as window_verdict would have judged it: one the window lets go is noted as decide notes it; one it would
    have held is noted as having left (`left`), which fails the step whatever else happened, the commit included, and
    the step counts as having acted (runner.rescue.window). A record window holds nothing and keeps only the shape of
    the commit's request, which a socket's heartbeat must not become: it notes nothing. The verdict."""
    if log.scope.record:
        return GO
    verdict, why = window_verdict(log.scope, method, url, body, committed=log.committed)
    if verdict in (GO, COMMIT):
        return decide(log, method, url, body)
    if len(log.blocked) < MAX_KEPT:
        log.blocked.append({"method": method.upper(), "url": url, "fails": True, "left": True,
                            "why": f"{why}; this browser cannot hold socket messages, so it reached the server"})
    return verdict


def decide(log: WindowLog, method: str, url: str, body: Callable[[], bytes | None], **kw: Any) -> str:
    """window_verdict, noted in the log: the verdict. The log keeps the shape of the commit's one submission."""
    verdict, why = window_verdict(log.scope, method, url, body, committed=log.committed, **kw)
    if verdict == COMMIT and log.shape is None:
        from openajar.node.egress.commit_shape import shape_of

        log.shape = shape_of(method, url, kw.get("headers"), body(), log.scope.carry, log.scope.submitter)
    log.note(method, url, verdict, why)
    return verdict
