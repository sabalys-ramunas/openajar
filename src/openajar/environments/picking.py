"""Which environment a call means, for EnvironmentManager (its store, clock and settings).

One chat holds a live machine: the owner's rule of 2026-11-16 ("only one agent chat should have
access to the same machine at the same time, even if it is the same project"). environment_open
gives the calling chat the machine's handle, `on` ("<id>.<16 random letters and digits>"); only
calls that carry it reach the machine (`reach`). The node keeps only its sha256 (`Environment.lease`),
so no record, listing or log can show it. A client that sends an MCP session id holds its machines by
the session too (`bound`), so its calls without `on` go to the one it opened last, as before. A client
that sends none (MCP 2026-07-28, stdio) cannot be told apart from the agent's other chats: its calls
without `on` are refused with which_environment, even with one machine open.

A title no longer reaches a live machine: environment_open with the title of one another chat holds is
environment_in_use. Once that chat has made no call for take_over_minutes (10), environment_open(title,
take_over=true) moves it to the caller with a fresh handle, and the old one stops working (`give`). A
machine its chat let go (binding "kept:<id>") is nobody's: its title gets it back at once. A chat lets go
on evidence that it ended, never on silence alone: environment_close(keep_open=true) (the person said to
leave it open), its own close whose save failed, the end of its MCP session (`session_ended`), or the stdio
bridge that carried its handle exiting (openajar.client.bridge). Two chats that are both live are still
refused. A let-go machine (not keep "live") keeps the old handle working until another chat takes it.

Reading is not holding: environment_open(title, read_only=true) gives any chat of the family a read-only
handle to a machine another chat holds (`readers`). It reaches environment(), file_read, terminal_jobs and
terminal_job_read (READ_ONLY_TOOLS) and nothing else, its calls do not count as the holder's, and the
holder keeps it.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import secrets
import string
from datetime import UTC, datetime, timedelta
from typing import Any

from openajar.core.errors import InvalidRequest, NotFound
from openajar.environments import caller
from openajar.environments.errors import (
    EnvironmentAlreadyOpen,
    EnvironmentInUse,
    NoEnvironment,
    WhichEnvironment,
)
from openajar.environments.models import (
    HANDOFFS_KEPT,
    ID_RE,
    LIVE_STATES,
    SIZES,
    WORKSPACE,
    Environment,
    Handoff,
)

log = logging.getLogger("openajar.environments")

OPENS_LISTED = 10
HANDLE_SECRET = 16  # letters and digits after the id: about 82 bits
HANDLE_RE = re.compile(r"^(e[a-z0-9]{3,15})\.([a-z0-9]{" + str(HANDLE_SECRET) + "})$")
_SECRET_CHARS = string.ascii_lowercase + string.digits
ON_FIX = "pass the on from your environment_open"
READERS_KEPT = 8
READ_ONLY_TOOLS = frozenset({"file_read", "terminal_jobs", "terminal_job_read"})  # and environment()


def lane_ref(ref: str) -> tuple[str, str | None]:
    """(the environment id, "terminal" or "browser") of a lane's name: env/<id>, env/<id>-browser, or
    <id>-browser without its workspace; anything else is (ref, None)."""
    body = ref.split("/", 1)[1] if ref.startswith(WORKSPACE + "/") else ref
    if body.endswith("-browser"):
        return body.removesuffix("-browser"), "browser"
    return body, ("terminal" if body != ref else None)


def _when(dt: datetime) -> str:
    """A time in a message for an agent: 2026-11-13 16:47 UTC."""
    return dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def new_handle(env_id: str) -> str:
    """A fresh handle for a machine: its id, a dot and a secret. Given once, to the chat that holds it."""
    return f"{env_id}.{''.join(secrets.choice(_SECRET_CHARS) for _ in range(HANDLE_SECRET))}"


def lease_of(handle: str) -> str:
    """What the node keeps of a handle: its sha256, never the handle."""
    return hashlib.sha256(handle.encode()).hexdigest()


def handle_env(ref: str | None) -> str | None:
    """The environment id a handle names, or None when `ref` is not shaped as one."""
    m = HANDLE_RE.match(" ".join(str(ref or "").split()))
    return m.group(1) if m else None


def is_session(binding: str) -> bool:
    """Was the call made on a client that sends an MCP session id (one chat)? A 2026-07-28 client
    sends none, nor does stdio: every chat of the agent then binds to its grant."""
    return binding.startswith("session:")


def is_let_go(env: Environment) -> bool:
    """A machine its chat let go (keep_open=true, its connection ended, its close's save failed; a keep "live"
    one's close): nobody holds it."""
    return env.binding.startswith("kept:")


def same_title(a: str, b: str) -> bool:
    return " ".join(a.split()).lower() == " ".join(b.split()).lower()


def current_client() -> str | None:
    """The MCP client of the call in flight ("claude-code 2.1.3", from its clientInfo), when it said."""
    from openajar.core.tools import current_elicitor

    e = current_elicitor()
    client = getattr(e, "client", None) if e is not None else None
    return str(client)[:80] if client else None


def _minutes(td: timedelta) -> int:
    return max(0, int(td.total_seconds() // 60))


class Picking:
    """For EnvironmentManager (its store, clock, settings, check_keep and sizing)."""

    @staticmethod
    def let_go_of(e: Environment) -> None:
        """In a store update: its chat lets it go. The handle it has still reaches it until another chat takes
        it (that chat is told then); its session's calls without `on` no longer go to it."""
        e.binding = f"kept:{e.id}"

    def let_go(self, env_id: str) -> Environment:
        """The holding chat is done with it, the machine stays as it is: its title gets it at once in any chat
        of the family (environment_close(keep_open=true), an ended session or bridge)."""
        def free(e: Environment) -> bool:
            if not e.open or e.state == "closing" or is_let_go(e):
                return False
            self.let_go_of(e)
            return True

        got = self.store.update(env_id, free)
        if is_let_go(got):
            log.info("environment %s let go by its chat", env_id)
        return got

    def session_ended(self, session: str) -> list[str]:
        """An MCP session ended (its client's DELETE): every machine it held is let go. The ids let go."""
        if not session:
            return []
        out = []
        for env in self.store.open():
            if env.binding == f"session:{session}" and env.state != "closing" and is_let_go(self.let_go(env.id)):
                out.append(env.id)
        return out

    def take_over_after(self) -> timedelta:
        """How long the holder must have made no call before another chat may take its machine over."""
        return timedelta(minutes=self.settings.take_over_minutes)

    def bound(self, binding: str, family: str | None = None) -> Environment | None:
        """The open environment bound to this chat's session; with `family`, only one of that grant
        family (a session id another agent sends gets nothing of someone else's)."""
        env = self.store.bound(binding)
        if env is not None and family is not None and env.family != family:
            return None
        return env

    def open_for_family(self, family: str | None) -> list[Environment]:
        """The open environments of a grant family (None: every one, for the owner with no policy)."""
        return [e for e in self.store.open() if family is None or e.family == family]

    @staticmethod
    def holds(env: Environment, binding: str, on: str | None = None) -> bool:
        """Does this caller hold the machine: it passed the handle, or its session is the one bound?"""
        if on and env.lease and lease_of(" ".join(on.split())) == env.lease:
            return True
        return is_session(binding) and env.binding == binding

    # ---------------------------------------------------------------- reaching one with `on`
    def reach(self, ref: str | None, binding: str, family: str | None, *, read_ok: bool = False
              ) -> Environment | None:
        """The environment of this family that `ref` names, when this caller holds it. A handle names
        its machine (closed too, for what it cost). An id or a lane env/<id> names an open one only for
        the session that holds it; a title never reaches a live one. Raises no_environment for a handle
        that is not the machine's now, which_environment for a live machine named any other way. None:
        `ref` names no environment (an account lane "workspace/name", or nothing)."""
        ref = " ".join(str(ref or "").split())
        if not ref:
            return None
        if (eid := handle_env(ref)) is not None:
            return self._by_handle(eid, ref, family, read_ok=read_ok)
        mine = self.open_for_family(family)
        eid, lane = lane_ref(ref)
        if ID_RE.match(eid):
            hit = [e for e in mine if e.id == eid]
            if hit:
                if self.holds(hit[0], binding):
                    return hit[0]
                if lane:  # Haiku, 2026-11-18: lanes.browser from the open, passed as `on`
                    raise WhichEnvironment(f"{ref} is the name of its {lane}, not an on: pass the on your "
                                           f"environment_open returned (\"{eid}.\" and 16 letters and digits)")
                raise WhichEnvironment(f"{ref} names environment {eid} by its id, and only the on its "
                                       f"environment_open gave reaches it: {ON_FIX}. "
                                       + self._own_words(hit[0]))
        if "/" in ref:
            return None
        if lane and ID_RE.match(eid):
            raise NoEnvironment(f"{ref} looks like the name of an environment's terminal or browser, and no open "
                                "environment of yours has it. Pass "
                                "the on your environment_open returned; environment() lists your machines")
        titled = [e for e in mine if same_title(e.title, ref)]
        if titled:
            raise WhichEnvironment(f"\"{ref}\" is the title of a live machine, and a title does not reach one: "
                                   f"{ON_FIX}. " + self._own_words(titled[0]))
        return None

    @staticmethod
    def _own_words(env: Environment) -> str:
        return (f"If it is not yours, environment_open(title=\"{env.title} 2\") opens your own; "
                "environment() lists your agent's machines")

    @staticmethod
    def reads_only(env: Environment, ref: str | None) -> bool:
        """Is `ref` a read-only handle of this environment (environment_open(read_only=true))?"""
        ref = " ".join(str(ref or "").split())
        return bool(ref) and handle_env(ref) == env.id and lease_of(ref) in env.readers

    def give_reader(self, env: Environment) -> str:
        """A read-only handle to `env` for a chat that does not hold it: its jobs and files, nothing else."""
        handle = new_handle(env.id)

        def add(e: Environment) -> None:
            e.readers = [*e.readers, lease_of(handle)][-READERS_KEPT:]

        self.store.update(env.id, add)
        return handle

    def _by_handle(self, eid: str, handle: str, family: str | None, *, read_ok: bool = False) -> Environment:
        try:
            env = self.store.get(eid)
        except (NotFound, ValueError):
            env = None
        gone = NoEnvironment("this on is not the handle of a machine of yours (it may have closed). environment() "
                             "lists your agent's machines; environment_open(title=...) opens your own")
        if env is None or (family is not None and env.family != family):
            raise gone
        lease = lease_of(handle)
        if env.lease == lease:
            return env
        if lease in env.readers and env.open:
            if read_ok:
                return env
            raise EnvironmentInUse(
                f"this on reads environment {env.id} (\"{env.title}\") only: environment(), file_read, terminal_jobs "
                "and terminal_job_read work with it, and nothing ran. Another chat holds the machine. To work on it: "
                f"environment_open(title=\"{env.title}\", take_over=true) once that chat is done with it")
        took = [h for h in env.handoffs if h.lease == lease]
        if took and env.open:
            why = ("after this chat let it go" if took[-1].let_go else
                   f"after this chat had made no call for {self.settings.take_over_minutes} minutes")
            raise NoEnvironment(
                f"another chat of your agent took environment {env.id} (\"{env.title}\") over at {_when(took[-1].at)}, "
                f"{why}, so this on no longer reaches it. Open your own with environment_open(title=...); your work "
                "on it stays there for that chat")
        if is_let_go(env) and env.open:
            raise NoEnvironment(f"environment {env.id} (\"{env.title}\") was let go, so this on no longer "
                                f"reaches it: environment_open(title=\"{env.title}\") takes it back")
        raise gone

    # ---------------------------------------------------------------- calls without `on`
    def pick(self, binding: str, family: str | None, kind: str | None = None) -> Environment:
        """The environment a call without `on` goes to: the session's own (a client that sends an MCP
        session id). No session: which_environment while the agent has a machine open (another
        chat's could be the one picked), else no_environment."""
        env = self.pick_or_none(binding, family, kind)
        if env is None:
            raise self.no_environment(binding, family, kind)
        if env.state == "closing":
            raise NoEnvironment(f"environment {env.id} is closing; open a new one with environment_open(title=...)")
        return env

    def pick_or_none(self, binding: str, family: str | None, kind: str | None = None) -> Environment | None:
        """pick, with None for no environment (which_environment still raises)."""
        if is_session(binding):
            return self.bound(binding, family)
        held = [e for e in self.open_for_family(family) if not is_let_go(e)]
        if held:
            raise self.needs_on(kind, [e.title for e in held])
        return None

    def bound_to_call(self, ctx: Any) -> Environment | None:
        """The environment a call without `on` goes to, for the call itself (its ToolContext: the
        session and grant family in it): the session's own, else None. whoami reads it through the
        runtime, so openajar.node never imports this package. A client with no session id gets None,
        never which_environment: it names no machine without its handle."""
        try:
            return self.pick_or_none(caller.binding(ctx), caller.family(ctx))
        except WhichEnvironment:
            return None

    @staticmethod
    def needs_on(kind: str | None = None, titles: list[str] | None = None) -> WhichEnvironment:
        """which_environment for a call without `on` from a client with no session id. `titles`: the
        agent's open machines (titles only, never a handle: openajar cannot tell which is this chat's)."""
        lanes = (" A signed-in account browser the human made always needs `on` too (on=\"personal/reddit\"; "
                 "browsers_list lists them).") if kind == "browser" else ""
        shown = titles[:OPENS_LISTED] if titles else []
        names = ", ".join(f"\"{t}\"" for t in shown) + (" and more" if titles and len(titles) > len(shown) else "")
        mine = (f" Your agent has {len(titles)} machine{'s' if len(titles) != 1 else ''} open: {names}; if one is "
                "this chat's, call again with its on. If none is, environment_open(title=...) with a new title opens "
                "your own." if titles else " No machine in this chat yet? environment_open(title=...) with a new "
                "title opens your own.")
        return WhichEnvironment(
            "this client sends no session id, so openajar cannot tell your chats apart, and a call without `on` "
            "never goes to a machine. Keep the on your environment_open gave and pass it on every call: "
            "on=\"<that on>\"." + mine + lanes)

    def no_environment(self, binding: str, family: str | None, kind: str | None = None) -> NoEnvironment:
        """What a call without `on` hears in a chat with no environment: that another chat took it
        over, or the titles of the agent's machines in other chats (never a way into them). A browser
        call also hears that an account lane needs `on`."""
        mine = self.open_for_family(family)
        lanes = (" A browser call meant for a signed-in account browser the human made needs `on` "
                 "(on=\"personal/reddit\"; browsers_list lists them).") if kind == "browser" else ""
        return _with_lanes_hint(self._no_environment(binding, mine, lanes, kind), lanes)

    def _no_environment(self, binding: str, mine: list[Environment], lanes: str, kind: str | None) -> NoEnvironment:
        for env in mine:
            gone = [h for h in env.handoffs if h.binding == binding]
            if gone and env.binding != binding:
                why = ("after this chat let it go" if gone[-1].let_go else
                       f"after this chat had made no call for {self.settings.take_over_minutes} minutes")
                return NoEnvironment(
                    f"another chat of this agent took environment {env.id} (\"{env.title}\") over at "
                    f"{_when(gone[-1].at)}, {why}. Open your own with environment_open(title=...)." + lanes)
        if mine:
            listed = ", ".join(f"\"{e.title}\"" + (f" ({e.repo})" if e.repo else "") for e in mine[:OPENS_LISTED])
            return NoEnvironment(f"this chat has no environment. Open your own with environment_open(title=...) and "
                                 f"a new title. Your agent's other chats hold {listed}; only the chat that holds a "
                                 "machine reaches it." + lanes)
        if kind == "browser":
            return NoEnvironment("this chat has no environment, and a browser call without `on` goes to one. To "
                                 "build and test, open one first with environment_open(title=...)." + lanes)
        return NoEnvironment("this chat has no environment. Open one first with environment_open(title=...), "
                             "or name a terminal or browser with `on`")

    def resolve(self, binding: str, kind: str, family: str | None = None) -> str:
        """The lane a call without `on` goes to: the picked environment's terminal or browser lane."""
        env = self.pick(binding, family, kind)
        return env.browser_lane if kind == "browser" else env.terminal_lane

    def resolve_or_none(self, binding: str, family: str | None = None) -> Environment | None:
        return self.pick_or_none(binding, family)

    def live_bound(self, binding: str, family: str | None) -> Environment | None:
        """The environment this chat's session has that is alive (starting or ready), else None."""
        env = self.bound(binding, family)
        return env if env is not None and env.state in LIVE_STATES else None

    # ---------------------------------------------------------------- environment_open
    async def check_open_args(self, *, size: str | None, hours: float | None, keep: str | None) -> None:
        """environment_open's own argument errors, before anything about what is open: an unknown keep,
        keep "live" the owner has not allowed, a size past the node's biggest or one it does not know,
        too many hours. The most useful error wins: a size past the limit is never hidden by an attach."""
        if keep is not None and (keep != "live" or not self.settings.allow_keep_live):
            self.check_keep(keep)  # its value; "live" only for the owner's opt-in (the count is the open's)
        if size:
            name = str(size).strip().lower()
            if name in SIZES:
                self._check_size(name)
            elif name not in self.vms().settings.profiles:
                await self._check_server_type(name)
        if hours is not None and keep != "live":
            self._hours(hours)

    @staticmethod
    def _repo_words(repo: str | None) -> str:
        return repo if repo else "no repository"

    def use_words(self, env: Environment, now: datetime, *, session: bool = False) -> str:
        """Who has a machine, for a list shown to a chat that does not hold it (never its handle).
        `session`: the caller sends a session id, so a machine it does not hold is another chat's;
        without one openajar cannot tell, and the caller's own machines are in the list too."""
        if env.state == "closing":
            return (f"being saved and closed: environment_open(title=\"{env.title}\") waits for the save and resumes "
                    "from it")
        if is_let_go(env):
            who = "resumed by the owner" if env.resumed_by else "let go"
            return f"{who}, held by no chat: environment_open(title=\"{env.title}\") takes it"
        quiet = now - env.last_activity()
        if quiet >= self.take_over_after():
            return (f"quiet for {_minutes(quiet)} min: environment_open(title=\"{env.title}\", take_over=true) "
                    "takes it over")
        read = f"; environment_open(title=\"{env.title}\", read_only=true) reads its jobs and files without taking it"
        if session:
            return f"in use by another chat (last call {_minutes(quiet)} min ago){read}"
        return (f"held by the chat that opened it (if that is you, pass the on your environment_open gave), last "
                f"call {_minutes(quiet)} min ago{read}")

    def in_use(self, env: Environment, now: datetime, *, session: bool = False,
               take_over: bool = False) -> EnvironmentInUse:
        """environment_open of a title another chat holds: refused. The words say first how to get this
        machine (take_over=true now, or from when, or at once once that chat lets it go), then how to read
        it without taking it, and last that another title is a new machine without this work (an error
        message is at most 500 characters). `take_over`: the call asked for it, too early. `session`: the
        caller sends a session id, so the holder is surely another chat; without one it may be this one."""
        last = env.last_activity()
        quiet, limit = now - last, self.take_over_after()
        t, mins = env.title, _minutes(limit)
        holder = "in use by another chat of your agent" if session else "held by the chat that opened it"
        words = (f"\"{t}\" is {holder} (last call {_when(last).split(' ', 1)[1]}, {_minutes(quiet)} min ago); nothing "
                 "was opened. ")
        if quiet >= limit:
            words += (f"It has been quiet for {_minutes(quiet)} min: if that chat is done, environment_open(title="
                      f"\"{t}\", take_over=true) takes it over with its work. ")
        else:
            left = max(1, math.ceil((limit - quiet).total_seconds() / 60))
            at = _when(last + limit).split(" ", 1)[1].removesuffix(" UTC")
            words += ((f"take_over=true was seen, and it works only once that chat has made no call for {mins} min"
                       if take_over else f"take_over=true takes it over once that chat has made no call for {mins} min")
                      + f": from {at} ({left} min from now), or at once when that chat lets it go. ")
        if not session:
            words += "Yours? Pass its on: environment(on=\"<your on>\"). "
        words += (f"Read its jobs and files now: environment_open(title=\"{t}\", read_only=true). New machine "
                  f"without this work: environment_open(title=\"{t} 2\").")
        return EnvironmentInUse(words)

    def reattach(self, binding: str, title: str, family: str | None, repo: str | None = None, *,
                 take_over: bool = False) -> tuple[Environment, str] | None:
        """The live environment of this family with this title (starting or ready) that environment_open
        may give this chat, and how ("attached", "taken_over", or "resumed" for one the owner resumed
        that no chat took yet: openajar.environments.waking); None: no live one has the title. A session
        gets back its own; a machine let go is anybody's; one another chat holds is environment_in_use,
        unless take_over and its holder has made no call for take_over_minutes. Nothing changes here:
        `give` moves it once the call is authorized."""
        env = self._titled(title, family, repo)
        if env is None:
            return None
        if is_let_go(env) or (is_session(binding) and env.binding == binding):
            from openajar.environments.waking import is_owner_woken

            return env, "resumed" if is_owner_woken(env) else "attached"
        now = self._clock()
        if not take_over or now - env.last_activity() < self.take_over_after():
            raise self.in_use(env, now, session=is_session(binding), take_over=take_over)
        return env, "taken_over"

    def _titled(self, title: str, family: str | None, repo: str | None) -> Environment | None:
        """The live environment of this family with this title (and `repo`, when one is named)."""
        found = [e for e in self.open_for_family(family) if same_title(e.title, title) and e.state in LIVE_STATES]
        if not found:
            return None
        if repo is None:
            if len(found) == 1:
                return found[0]
            listed = ", ".join(f"{e.id} ({self._repo_words(e.repo)})" for e in found[:OPENS_LISTED])
            raise InvalidRequest(f"the title \"{title}\" names {len(found)} open environments: {listed}. Name the "
                                 "one you want with its repo: environment_open(title=..., repo=...)")
        same = [e for e in found if (e.repo or None) == repo]
        if same:
            return same[0]
        env = found[0]
        raise EnvironmentAlreadyOpen(
            f"the title \"{env.title}\" names environment {env.id}, which is open with "
            f"{self._repo_words(env.repo)}, and you asked for {repo}. A title names one computer, so nothing "
            f"was opened. For {repo}, open one with another title: environment_open(title=\"{env.title} 2\", "
            f"repo=\"{repo}\")")

    def give(self, env: Environment, binding: str, *, take: bool = False) -> tuple[Environment, str]:
        """Lease `env` to this chat: a fresh handle (returned; the node keeps its hash) and its session
        binding. Every handle given before stops working. `take`: from another chat, which is told so
        on its next call; the move counts as a call, so that chat cannot take it straight back."""
        handle, now = new_handle(env.id), self._clock()
        was_binding, was_lease = env.binding, env.lease
        freed = is_let_go(env) and was_lease is not None  # its chat let it go, and its old handle still reached it

        def lease(e: Environment) -> bool:
            if e.binding != was_binding or e.lease != was_lease or not e.open:
                return False  # it moved, or closed, meanwhile
            if take or freed:
                e.handoffs.append(Handoff(binding=was_binding, at=now, lease=was_lease, let_go=freed and not take))
                del e.handoffs[:-HANDOFFS_KEPT]
            if take:
                e.last_call_at = now
            e.binding, e.bound_at, e.lease = binding, now, lease_of(handle)
            return True

        got = self.store.update(env.id, lease)
        if got.lease != lease_of(handle):
            raise EnvironmentInUse(f"environment {env.id} (\"{env.title}\") just moved to another chat; open your own "
                                   f"with another title: environment_open(title=\"{env.title} 2\")")
        if take:
            log.info("environment %s taken over by %s from %s", env.id, binding, was_binding)
        return got, handle


def _with_lanes_hint(err: NoEnvironment, lanes: str) -> NoEnvironment:
    """`err` with the sentence about account browsers it carries kept as `lanes_hint`, so routing can put the
    caller's own browsers in its place (openajar.environments.routing.name_account_browsers)."""
    err.lanes_hint = lanes  # type: ignore[attr-defined]
    return err
