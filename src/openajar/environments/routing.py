"""Default routing: terminal and browser calls go to the caller's environment, only when it holds it.

The one wrapper every MCP call goes through (openajar.policy.wrap, and openajar.mcp.registry's
allow-all wrapper) asks `route()` before the call. `on` may name an environment instead of a lane:
its handle (the `on` environment_open gave), or, for a client whose MCP session holds it, its id or
env/<id>. route() then puts the lane for this tool's kind in `on` (`env/<id>` or `env/<id>-browser`).
A title, or the id of a machine another chat holds, never reaches a live one (which_environment);
a handle that is not the machine's any more is no_environment. A tool in TERMINAL or BROWSER called
without `on` goes to the session's own machine (a client that sends `mcp-session-id`); a client that
sends none (MCP 2026-07-28, stdio) is refused with which_environment while its agent has a machine
open, since another chat's could be the one picked. Any other `on` (an account lane,
"workspace/name") is left exactly as it was. `route()` returns the environment it chose, and the
wrapper adds `environment: {id, title}` to the call's result, once per handle (or session) and machine. Studio's page checks (STUDIO) get the
environment's browser proxy, so `ui_check(url="http://localhost:3000", on=...)` checks the VM's
port 3000. After the call, `after()` counts it on the environment (last call, the recent calls
list, the MCP client that made it).
"""

from __future__ import annotations

import contextlib
import contextvars
import hashlib
import logging
from collections import OrderedDict
from collections.abc import Callable, Iterator
from typing import Any

log = logging.getLogger("openajar.environments")

SERVICE = "environments"
# the routed call came with a read-only handle (openajar.environments.picking.READ_ONLY_TOOLS): set by route(),
# read by after(), in the same call's context
READING: contextvars.ContextVar[bool] = contextvars.ContextVar("openajar_env_reading", default=False)

# tools with no `on` whose handler finds the lane (a new environment's env/<id>, a job's or a shell's
# lane) and authorizes on it: a special held for some lanes only (the `environments` special openajar
# connect gives: env/*) is checked there, not before the handler runs
PICKS_LANE = frozenset({"environment_open", "terminal_job_cancel", "shell_write", "shell_close"})

TERMINAL = frozenset({
    "terminal_exec", "file_edit", "file_read", "file_write", "terminal_install", "terminal_job_start",
    "terminal_upload", "terminal_upload_check", "shell_open", "environment_upload",
    "environment_download",
})  # not terminal_jobs: without `on` it already lists every run the caller may see (`openajar run --list`)
BROWSER = frozenset({
    "browser_act", "browser_challenge", "browser_console", "browser_dialog", "browser_find", "browser_inspect",
    "browser_navigate",
    "browser_network", "browser_record", "browser_screenshot", "browser_scroll", "browser_snapshot", "browser_tabs",
    "browser_upload", "browser_wait", "browser_file_delete", "browser_file_get", "browser_files", "browser_file_put", "browser_claim",
    "browser_close", "browser_control", "browser_open", "browser_queue", "browser_release", "browser_request_control", "browser_view",
    "browser_wait_handback", "login", "vault_fill",
    "screen_act", "screen_open", "screen_snapshot",  # the desktop: its control is the browser lane's
})  # login and vault_fill: the vault types a login the owner bound to the environment (openajar.environments.logins)
STUDIO = frozenset({"ui_check", "ui_diff", "ui_baseline", "system_check"})

# tools that are not routed without `on` (terminal_jobs lists every run the caller may see; a job id
# finds its own lane), whose `on` may still name an environment: its handle becomes its terminal lane,
# and the lease is checked. The job tools take `on` because agents are told to pass it on every call
# (round 3, T2: "terminal_job_read has no argument 'on'"); the handler checks it is the job's lane.
ON_ONLY = frozenset({"terminal_jobs", "terminal_job_read", "terminal_job_cancel"})

# what `on` says on a routed tool: short, since it is on about 25 tools an agent reads every turn. The default
# list's own tools say only where it comes from (the intro and the openajar-lanes skill say an account browser's
# `on` is its workspace/name); the account browsers' tools, outside it, name both
ON_TEXT = {"terminal": "The on environment_open gave, or a terminal's workspace/name.",
           "browser": "The on environment_open gave, or an account browser's workspace/name."}
ON_TEXT_ENV = "The on environment_open gave."


def on_text(tool: str) -> str:
    """The description of a routed tool's `on`: the default list's and an environment's own tools never
    offer an account browser."""
    from openajar.core.toolsets import CORE_TOOLS

    if tool.startswith("environment_") or tool in STUDIO or tool in CORE_TOOLS:
        return ON_TEXT_ENV
    return ON_TEXT.get(kind_of(tool) or "terminal", ON_TEXT["terminal"])


def kind_of(tool: str) -> str | None:
    """"terminal" or "browser" for a tool whose `on` may be left out, else None."""
    if tool in TERMINAL:
        return "terminal"
    if tool in BROWSER:
        return "browser"
    return None


def routes(tool: str) -> bool:
    return tool in TERMINAL or tool in BROWSER or tool in ON_ONLY


def _service(runtime: Any) -> Any:
    get = getattr(runtime, "get", None)
    return get(SERVICE) if callable(get) else None


def wants_route(on: Any, tool: str | None = None) -> bool:
    """Does route() decide this `on`? None (the session's environment; not for an ON_ONLY tool), a
    handle, a title or an id (no "/": never a lane), or an environment's lane env/<id>; an account
    lane ("workspace/name") is left as it is."""
    if not on:
        return tool not in ON_ONLY
    return isinstance(on, str) and ("/" not in on or on.startswith("env/"))


def is_handle(on: Any) -> bool:
    """Is `on` shaped as an environment's handle (openajar.environments.picking), a secret the caller
    holds? Traces and logs scrub it."""
    from openajar.environments.picking import handle_env

    return isinstance(on, str) and handle_env(on) is not None


def env_ref(env: Any) -> dict[str, str]:
    """What a result carries about the environment the call went to."""
    return {"id": env.id, "title": env.title}


# which environment a call went to is said once per chat: on the first routed result for each handle (or,
# for a call without one, each session or grant) and machine, not on every call (S4-12: it was in every
# terminal_exec result). A node restart forgets it, so the next call says it once more.
NAMED_KEPT = 4096
_named: OrderedDict[tuple[str, str], None] = OrderedDict()
_name_it: contextvars.ContextVar[bool] = contextvars.ContextVar("openajar_env_name_it", default=True)


def _first_naming(caller: str, env_id: str) -> bool:
    key = (caller, env_id)
    if key in _named:
        _named.move_to_end(key)
        return False
    _named[key] = None
    while len(_named) > NAMED_KEPT:
        _named.popitem(last=False)
    return True


def with_env(result: Any, env: Any) -> Any:
    """`result` with `environment: {id, title}` when route() chose `env` (a dict result only), the first
    time this caller's calls reach it (_first_naming)."""
    if env is None or not isinstance(result, dict) or "environment" in result or not _name_it.get():
        return result
    return {**result, "environment": env_ref(env)}


# a command's result: the hosts the environment's network refused while it ran (terminal_job_read: since its job began)
NETWORK_TOOLS = frozenset({"terminal_exec", "terminal_job_read"})


def now(runtime: Any) -> Any:
    """The environments' clock now, for finish()'s `since` (None on a node without environments)."""
    clock = getattr(_service(runtime), "_clock", None)
    return clock() if callable(clock) else None


def _job_info(runtime: Any, arguments: dict[str, Any] | None) -> Any:
    """The job a terminal_job_read named (its result no longer repeats where and when it started)."""
    get = getattr(runtime, "get", None)
    envs = get("envs") if callable(get) else None
    job = (arguments or {}).get("job")
    if envs is None or not isinstance(job, str):
        return None
    try:
        return envs.job(job).info
    except Exception:  # noqa: BLE001 - a job that is gone names no host
        return None


def finish(runtime: Any, tool: str, result: Any, env: Any, since: Any = None,
           arguments: dict[str, Any] | None = None) -> Any:
    """with_env, and on a command's result `network.blocked_now` when the environment's proxy refused a
    host while it ran: curl over HTTPS shows only "CONNECT tunnel failed, response 403", so the result
    names the host and the owner's command (evals, 2026-11-18). `arguments`: the call's (a job read's job)."""
    result = with_env(result, env)
    if tool not in NETWORK_TOOLS or not isinstance(result, dict) or "network" in result:
        return result
    svc = _service(runtime)
    blocked_since = getattr(svc, "blocked_since", None)
    if not callable(blocked_since):
        return result
    try:
        if tool == "terminal_job_read":
            info = _job_info(runtime, arguments)
            if info is None:
                return result
            if env is None:  # a job read without `on`: the job's own lane
                found = svc.env_of_lane(info.lane)
                env = found[0] if found else None
            since = info.started_at
        hosts = blocked_since(env, since) if env is not None else []
    except (TypeError, ValueError, AttributeError):
        return result
    if not hosts:
        return result
    return {**result, "network": {"blocked_now": hosts[:5], "fix": (
        f"refused: not on this environment's network list. Do not retry; the owner allows a host with "
        f"openajar environments allow --host {hosts[0]}")}}


def binding(session: str | None, grant_id: str | None) -> str:
    from openajar.environments.manager import binding_of

    return binding_of(session, grant_id)


ACCOUNT_BROWSERS_NAMED = 6  # account browsers a browser call without `on` names; past that, browsers_list
ACCOUNT_REASON = "account_browser"  # the reason a no_environment names an account browser by (its catalog fix)


def account_browsers(runtime: Any, lane_ok: Callable[[str], bool] | None) -> list[Any]:
    """The specs of the account browsers this caller may use (never an environment's), [] when none or unknown."""
    lanes = getattr(runtime, "lanes", None)
    try:
        infos = list(lanes.list()) if lanes is not None else []
    except Exception:  # noqa: BLE001 - no list: the plain words stand
        return []
    return [i.spec for i in infos if not i.spec.id.startswith("env/") and (lane_ok is None or lane_ok(i.spec.id))]


def _host(url: Any) -> str | None:
    if not isinstance(url, str) or not url.strip():
        return None
    from urllib.parse import urlsplit

    text = url.strip()
    host = urlsplit(text if "://" in text else "https://" + text).hostname
    return host.lower() if host else None


def _for_host(specs: list[Any], host: str | None) -> list[Any]:
    """The browsers whose site list admits `host` as a page (a browser with no site list admits nothing here:
    it is for whatever its name says, so it is named but never picked)."""
    if host is None:
        return []
    from openajar.node.egress.sites import in_sites

    return [s for s in specs if (getattr(s, "sites", None) or []) and in_sites(list(s.sites), host)]


def name_account_browsers(runtime: Any, lane_ok: Callable[[str], bool] | None, url: Any = None) -> tuple[str, bool] | None:
    """What a browser call without `on` in a chat with no machine hears about the account browsers this
    caller may use, and whether it names one to pass for this job: the browser whose sites hold the page
    `url` asks for, else the one browser there is, else a short list with each one's sites. None when the
    caller has none (then a machine is what it needs)."""
    from openajar.node.tools.lanes import lane_sites_short

    mine = account_browsers(runtime, lane_ok)
    if not mine:
        return None

    def named(spec: Any) -> str:
        sites = lane_sites_short(spec)
        return f"on=\"{spec.id}\"" + (f" ({sites})" if sites else "")

    host = _host(url)
    fits = _for_host(mine, host)
    if len(fits) == 1:
        return f" on=\"{fits[0].id}\" is the account browser for {host}: call again with on=\"{fits[0].id}\".", True
    if len(mine) == 1:
        return f" Your one account browser: call again with {named(mine[0])}.", True
    listed = fits + [s for s in mine if s not in fits]
    shown = ", ".join(named(spec) for spec in listed[:ACCOUNT_BROWSERS_NAMED])
    more = f" and {len(mine) - ACCOUNT_BROWSERS_NAMED} more (browsers_list)" if len(mine) > ACCOUNT_BROWSERS_NAMED else ""
    return f" For an account browser, call again with the one for the job: {shown}{more}.", bool(fits)


def _browsers_named(err: Any, runtime: Any, lane_ok: Callable[[str], bool] | None, *, url: Any = None,
                    opens: bool = True, node_has: bool = True) -> Any:
    """A NoEnvironment for a browser call, its sentence about account browsers made the caller's own. When it
    names the browser for the job, or the caller's grant opens no environment, the account browser comes first
    and the message starts with the reason `account_browser`, so the fix line says to call again with it
    (the task suite's p01 to p06: a fix line that said environment_open, which the grant refused)."""
    hint = getattr(err, "lanes_hint", None)
    found = name_account_browsers(runtime, lane_ok, url) if hint is not None else None
    if not found:
        return err
    named, picked = found
    from openajar.environments.errors import NoEnvironment

    if not opens or not node_has:
        why = "your grant opens no environment" if node_has else "this node has no environments"
        return NoEnvironment(f"{ACCOUNT_REASON}: {why}, so a browser call goes to an account browser the human "
                             f"made, named with `on`.{named}")
    rest = err.message.replace(hint, "") if hint else err.message
    if picked:
        return NoEnvironment(f"{ACCOUNT_REASON}:{named} For your own computer instead (to build and test code): "
                             f"{rest}")
    return NoEnvironment(rest + named)


def route(runtime: Any, tool: str, kwargs: dict[str, Any], *, session: str | None, grant_id: str | None,
          family: str | None = None, lane_ok: Callable[[str], bool] | None = None, opens: bool = True) -> Any:
    """Fill `on` for a routed tool (in place) and return the environment it goes to, else None. No
    `on`: the session's own (no_environment with none; which_environment for a client with no
    session while its agent has a machine open). `on` naming an environment the caller holds (its
    handle; its id or env/<id> for the session that holds it): its lane for this tool's kind. A
    title or the id of a live machine: which_environment. An account lane, or env/<x> naming none
    of the family's (the policy refuses it as not found): left alone. `family`: the caller's grant
    root (None: the owner with no policy). `lane_ok`: whether the caller may use an account browser, so a
    browser call without `on` and no machine hears which of its browsers to pass (None: every one). `opens`: whether
    the caller's grant may open an environment (without, a browser call hears only of its account browsers)."""
    from openajar.environments.errors import NoEnvironment

    on = kwargs.get("on")
    if not routes(tool) or not wants_route(on, tool):
        return None
    kind = kind_of(tool) or "terminal"
    svc = _service(runtime)
    if svc is None:
        if on:
            return None
        err = NoEnvironment("this node has no environments, so name the terminal or browser with `on`")
        err.lanes_hint = "" if kind == "browser" else None  # type: ignore[attr-defined]
        raise _browsers_named(err, runtime, lane_ok, url=kwargs.get("url"), opens=opens, node_has=False)
    if not callable(getattr(svc, "pick", None)):  # a service that only resolves lanes (a test's stand-in)
        if not on:
            kwargs["on"] = svc.resolve(binding(session, grant_id), kind, family)
        return None
    if on:
        from openajar.environments.picking import READ_ONLY_TOOLS

        env = svc.reach(on, binding(session, grant_id), family, read_ok=tool in READ_ONLY_TOOLS)
        if env is None:
            if "/" in on:
                return None
            raise NoEnvironment(f"no open environment of yours is named \"{on[:80]}\". on takes the on your "
                                "environment_open gave, or an account browser \"workspace/name\"; environment() lists "
                                "your agent's machines")
        if env.state == "failed":
            from openajar.environments.errors import EnvironmentFailed

            raise EnvironmentFailed(f"environment {env.id} (\"{env.title}\") did not start and its VM is deleted: "
                                    f"{env.error or 'no reason was kept'}. Nothing ran. environment_open(title=...) "
                                    "opens a new one")
        if not env.open:  # saved since, perhaps: when, and how to come back (openajar.environments.comeback)
            from openajar.environments.comeback import closed_words

            raise NoEnvironment(closed_words(svc, env))
    else:
        try:
            env = svc.pick(binding(session, grant_id), family, kind)
        except NoEnvironment as err:
            if kind != "browser":
                raise
            raise _browsers_named(err, runtime, lane_ok, url=kwargs.get("url"), opens=opens) from None
    if env.state == "starting":
        clock = getattr(svc, "_clock", None)
        not_yet(env, clock() if callable(clock) else None)
    if getattr(env, "gone_at", None) is not None and tool not in ON_ONLY and callable(getattr(svc, "refuse_gone", None)):
        svc.refuse_gone(env)  # its machine stopped: machine_gone, with how the title goes on (a job's output still reads)
    if tool not in ON_ONLY and callable(getattr(svc, "refuse_link_down", None)):
        svc.refuse_link_down(env)  # its link dropped and is coming back: environment_not_ready, nothing ran
    caller = (hashlib.sha256(" ".join(on.split()).encode()).hexdigest() if is_handle(on)
              else binding(session, grant_id))  # the handle itself is never kept, as the node keeps only its sha256
    _name_it.set(_first_naming(caller, env.id))
    reads = getattr(svc, "reads_only", None)
    READING.set(bool(on) and callable(reads) and reads(env, on))  # a reader's calls are not the holder's (after)
    kwargs["on"] = env.browser_lane if kind == "browser" else env.terminal_lane
    links = getattr(svc, "_desk_links", None)  # the desktop brings the browser forward (openajar.environments.desklink)
    if links is not None:
        links.before_call(tool, kwargs["on"])
    return env


def not_yet(env: Any, now: Any = None) -> None:
    """A call to a machine that is still starting runs nothing: it could race the bring-up (a git
    command while the repository is still being cloned breaks the clone) or find half a machine.
    environment_not_ready says what the bring-up does now and how long it has taken."""
    from openajar.core.models import utcnow
    from openajar.environments.bringup import starting_words
    from openajar.environments.errors import EnvironmentNotReady

    raise EnvironmentNotReady(f"environment {env.id} is {starting_words(env, now or utcnow())}. Nothing ran: a call "
                              "now could race its setup (a git command while the repository is cloned breaks the "
                              "clone). Wait with environment(on=\"<your on>\"): it waits up to a minute and says "
                              "ready when it is; do not open another one")


def _summary(tool: str, kwargs: dict[str, Any]) -> str:
    if tool == "screen_act":  # what was typed stays in the audit log only, as browser_act's
        return _screen_summary(kwargs)
    action, ref = kwargs.get("action"), kwargs.get("ref")
    if isinstance(action, str) and action and isinstance(ref, str) and ref:  # browser_act: "click e12"
        return f"{action} {ref}"
    if tool == "browser_tabs" and isinstance(kwargs.get("select"), int):
        return f"tab {kwargs['select']}"
    if tool == "browser_dialog" and isinstance(kwargs.get("accept"), bool):
        return "accept" if kwargs["accept"] else "dismiss"
    for key in ("cmd", "url", "action", "text", "path", "name", "packages"):
        value = kwargs.get(key)
        if isinstance(value, str) and value:
            return value if key in ("cmd", "url") else f"{key} {value}"
        if isinstance(value, list) and value:
            return f"{key} {' '.join(str(v) for v in value)}"
    ref = kwargs.get("ref")
    return f"ref {ref}" if isinstance(ref, str) else ""


def _screen_summary(kwargs: dict[str, Any]) -> str:
    action = str(kwargs.get("action") or "")
    x, y, text = kwargs.get("x"), kwargs.get("y"), kwargs.get("text")
    if action == "type":
        return f"type {len(text) if isinstance(text, str) else 0} characters"
    if action == "key":
        return f"key {str(kwargs.get('keys') or '')[:60]}"
    if action == "focus":
        return f"focus window {kwargs.get('window')}"
    return f"{action} {x},{y}" if isinstance(x, int) and isinstance(y, int) else action


def after(runtime: Any, tool: str, lane_id: str | None, kwargs: dict[str, Any], *, ok: bool,
          scrub: list[str] | tuple[str, ...] = (), result: Any = None, error: str | None = None) -> None:
    """Count a call on an environment's lane (any tool, with or without `on`). Its summary is kept
    scrubbed as the audit log's are (`scrub`: exact values to take out too, like the call's token).
    A command's exit code (`result`'s, terminal_exec) and a failed call's error code are kept with it."""
    if not isinstance(lane_id, str) or not lane_id.startswith("env/"):
        return
    svc = _service(runtime)
    if svc is None:
        return
    code = result.get("exit_code") if isinstance(result, dict) else None
    reader = {"reader": True} if READING.get() else {}  # a read-only handle's call: listed, not the holder's use
    try:
        svc.record_call(lane_id, tool, ok=ok, summary=_summary(tool, kwargs), scrub=scrub,
                        exit_code=code if isinstance(code, int) else None,
                        error=error.split(":", 1)[0].strip() if error else None, **reader)
    except Exception:
        log.exception("could not record %s on %s", tool, lane_id)


def _local_url(url: Any) -> bool:
    """Is it a page on the machine itself (localhost, 127.0.0.1, [::1])?"""
    from urllib.parse import urlsplit

    try:
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return False
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0") or host.endswith(".localhost")


@contextlib.contextmanager
def studio_proxy(runtime: Any, tool: str, kwargs: dict[str, Any], *, session: str | None,
                 grant_id: str | None, family: str | None = None) -> Iterator[str | None]:
    """For a studio check of an environment's page: its review browser goes through the
    environment's tunnel for this call. `on` names the environment (its handle); without it, a
    session's own. A client with no session and no `on` checks what the node sees, and a localhost
    url then is which_environment (it would be the node's, not the machine's). Yields the
    environment's terminal lane (so the call is counted on it), or None when no environment is meant.
    With an environment whose tunnel is not up (starting, closing, the node restarted, the connection
    dropped) it raises environment_not_ready: checking the node's own localhost instead would answer
    about the wrong computer."""
    if tool not in STUDIO:
        yield None
        return
    svc = _service(runtime)
    from openajar.environments.errors import NoEnvironment, WhichEnvironment

    b = binding(session, grant_id)
    on = kwargs.get("on")
    env = None
    if svc is not None and on:
        env = svc.reach(on, b, family)
        if env is None or not env.open:
            raise NoEnvironment(f"on=\"{str(on)[:80]}\" names no open environment of yours; {tool} takes the on "
                                "your environment_open gave")
    elif svc is not None:
        try:
            env = svc.resolve_or_none(b, family)
        except WhichEnvironment:
            if _local_url(kwargs.get("url")):
                raise WhichEnvironment(f"{tool} of a localhost page checks your environment's machine only with "
                                       "its on: pass the on your environment_open gave. This client sends no "
                                       "session id, so openajar cannot tell which machine is yours") from None
            env = None
    if env is None:
        yield None
        return
    if getattr(env, "gone_at", None) is not None and callable(getattr(svc, "refuse_gone", None)):
        svc.refuse_gone(env)
    proxy = svc.live_proxy_for(env) if env.state == "ready" else None
    if proxy is None:
        from openajar.environments.errors import EnvironmentNotReady

        if env.state == "starting":
            why = "is still starting (the machine boots and installs its tools)"
        elif env.state == "closing":
            why = "is closing"
        else:
            why = "cannot be reached right now: its tunnel is down (the node restarted, or the connection dropped)"
        raise EnvironmentNotReady(f"environment {env.id} {why}, so {tool} would check this node instead of it. "
                                  "Call environment(on=...) until it says ready (the node starts the tunnel again within "
                                  "a minute), then check again; do not open another environment")
    from openajar.studio.browser.pool import review_proxy

    token = review_proxy.set({"server": proxy.server, "bypass": "<-loopback>"})
    try:
        yield env.terminal_lane
    finally:
        review_proxy.reset(token)
