"""The write-proof window (docs/design/rescue.md 2 and 13, D7.1): what a step a rescue added, moved or replays may
send while it acts. One verdict, `window_verdict`, that the lane's egress guard (LaneGuard.write_window, guard_window.py)
and the offline driver (runner.fakes) both call, so a test offline holds the rule a real browser holds.

Outside the flow's own commit step, nothing a rescue adds, changes or does may send a write to the site. While a
window is open, a request of the page that could change state is aborted before it leaves:

- a GET, a HEAD or an OPTIONS goes (by HTTP's own rule it changes nothing; a CORS preflight sends no body);
- any other method to the flow's site (its registrable domain, or a host one of the lane's effect rules names
  for a write or a commit) is aborted, and the step fails with `rescue_would_write`. A form posted, a
  `sendBeacon`, a fetch or an XHR with a body are all such a request: the guard sees the request, not its name;
- a write to another registrable domain (a consent vendor recording a choice, analytics) is aborted too, and
  is no failure of the step: it cannot post on the flow's site. `third_party` lets it go instead (a dismiss,
  when the evidence of docs/design/rescue.md 13 D7.1 says a dismiss needs it);
- a relocated commit (`carry` set) may send its one submission: the first write to the site whose body carries
  every text the flow entered since its last navigate, as the commit gate reads typed text (shapes.normalise_text).
  A body that can be read and does not carry them is aborted (the click posts something else); a body that cannot
  be read goes, and the flow's readback decides as it does for any commit. Every write after that one is aborted
  and noted, never a failure: the commit already went.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from openajar.node.egress.constants import SAFE_METHODS
from openajar.node.egress.shapes import normalise_text
from openajar.node.egress.sites import host_of

GO, COMMIT, ABORT, DROP = "go", "commit", "abort", "drop"
WHY = ("added", "relocated", "commit", "replay", "reused", "look", "read")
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

    def own(self, url: str) -> bool:
        """Is this URL on the flow's site: its registrable domain, or a host named as the site's own?"""
        host = host_of(url) or ""
        if not host:
            return True  # a request whose host cannot be read is counted as the site's (fail closed)
        site = (host_of(f"https://{self.site}") or self.site).lower()
        if host == site or host.endswith(f".{site}") or _registrable(host) == _registrable(site):
            return True
        return any(host == h or (h.startswith("*.") and host.endswith(h[1:])) for h in self.hosts)


def carries(texts: Iterable[str], body: bytes | None) -> bool | None:
    """Does this body carry every one of `texts` (normalised as the commit gate reads typed text)? None when the
    body cannot be read (none, or not text), so the readback decides."""
    if body is None:
        return None
    try:
        raw = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    got = normalise_text(raw)
    wanted = [n for n in (normalise_text(t) for t in texts) if n]
    if not wanted:
        return None
    return all(w in got for w in wanted)


def window_verdict(scope: WriteScope, method: str, url: str, body: Callable[[], bytes | None], *, committed: bool,
                   site_write: bool = False, known_read: bool = False, other_write: str | None = None
                   ) -> tuple[str, str | None]:
    """(GO | COMMIT | ABORT | DROP, why). `committed`: the window's one commit submission went already.
    `site_write`: the lane's effect rules name this request a write or a commit (the site's own, whatever its
    host). `known_read`: they name it a read the guard can verify (a GraphQL query by POST): it goes.
    `other_write`: the rule that names it a write that is no commit (a like, a delete): never a relocated commit's
    one submission, whatever it carries."""
    if method.upper() in SAFE_METHODS:
        return GO, None
    own = site_write or scope.own(url)
    if not own:
        if scope.third_party:
            return GO, None
        return DROP, f"a {method.upper()} to another site ({host_of(url) or '?'}) while a rescue's step acted"
    if known_read and not site_write:
        return GO, None
    if scope.carry or scope.commit:
        if committed:
            return DROP, f"a second {method.upper()} after the commit's one submission"
        if other_write:
            return ABORT, (f"the step a rescue relocated onto the commit sent {other_write}, which the site's rules "
                           "name a write that is no commit")
        got = carries(scope.carry, body()) if scope.carry else None
        if got is False:
            return ABORT, (f"the step a rescue relocated onto the commit sent a {method.upper()} to "
                           f"{host_of(url) or 'the site'} that does not carry what the flow entered")
        return COMMIT, None
    if scope.quiet:
        return DROP, f"a {method.upper()} to {host_of(url) or 'the site'} while a replay's step acted"
    return ABORT, f"the step sent a {method.upper()} to {host_of(url) or 'the site'}"


@dataclass
class WindowLog:
    """What one window saw: the requests it held back (method, url, why, whether that fails the step) and
    whether its one commit submission went."""
    scope: WriteScope
    blocked: list[dict[str, Any]] = field(default_factory=list)
    committed: bool = False

    def note(self, method: str, url: str, verdict: str, why: str | None) -> None:
        if verdict == COMMIT:
            self.committed = True
        if verdict in (ABORT, DROP) and len(self.blocked) < MAX_KEPT:
            self.blocked.append({"method": method.upper(), "url": url, "why": why, "fails": verdict == ABORT})

    def failure(self) -> dict[str, Any] | None:
        """The first request held back that fails the step: none once the commit's one submission went."""
        if self.committed:
            return None
        return next((b for b in self.blocked if b["fails"]), None)


def decide(log: WindowLog, method: str, url: str, body: Callable[[], bytes | None], **kw: Any) -> str:
    """window_verdict, noted in the log: the verdict."""
    verdict, why = window_verdict(log.scope, method, url, body, committed=log.committed, **kw)
    log.note(method, url, verdict, why)
    return verdict
