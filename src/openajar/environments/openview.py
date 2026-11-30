"""What environment_open and environment() return: the open's result (what the agent needs next, the machine
and its facts, the live view's link, the way in with `on` and ssh) and environment()'s trimming of what is
empty or already said. The tools are in openajar.environments.tools."""

from __future__ import annotations

from typing import Any

from openajar.core.tools import ToolContext
from openajar.environments import caller
from openajar.environments.manager import EnvironmentManager, is_session
from openajar.environments.models import SIZES, Environment

# environment()'s keys that say nothing while they are empty (None, [] or {}): left out until they have a value
# (a closed or failed machine, a failed save, a live machine's updates, a proof, a checkpoint)
EMPTY_LEFT_OUT = ("closed_at", "closed_reason", "error", "error_code", "save_error", "last_call_at", "last_save",
                  "unsaved", "watched", "note", "calls", "checkpoints", "logins", "proofs", "saved", "ports")
# what environment_open gave and never changes while the machine is open: environment() of an open one
# leaves it out (of a closed one it keeps it, with closed_at: how long it ran)
GIVEN_AT_OPEN = ("lanes", "created_at", "ready_at", "agent")


def _mgr(ctx: ToolContext) -> EnvironmentManager:
    return ctx.runtime.require("environments")


LINK_REUSE_S = 120.0  # an environment's live-view link is handed out again while it has this long left


def _view_link(ctx: ToolContext, env: Environment) -> Any:
    """The environment's live-view link (a ViewLink): the one handed out before while it is still valid
    for at least LINK_REUSE_S, else a new one, kept for the next call. So environment() gives the same
    link call after call, and the tab the human opened is the one the agent keeps naming."""
    from openajar.node.viewer_tokens import TokenError, ViewMode, ViewTokens

    config = ctx.runtime.require("config")
    tokens = ctx.runtime.get("viewer_links") or ViewTokens.for_config(config)
    held = _mgr(ctx).view_links.get(env.browser_lane)
    if held is not None:
        try:
            tokens.verify(held.token, env.browser_lane)  # signed with today's key, and not expired
            if min(held.expires_at, held.hard_until) - tokens.clock() >= LINK_REUSE_S:
                return held
        except TokenError:
            pass
    link = tokens.issue(env.browser_lane, ViewMode.CONTROL)
    _mgr(ctx).view_links[env.browser_lane] = link
    return link


def link_note(link: Any) -> str:
    """How long links.browser works, in the words the agent passes on (docs/ENVIRONMENTS.md)."""
    from openajar.node.viewer_tokens import iso

    return (f"links.browser stays the same on every call until shortly before it expires ({link.expires_iso}); a "
            "link given earlier keeps working until its own expiry. A page the human has open renews itself "
            f"until {iso(link.hard_until)}, 30 minutes after its link was made; after that give them the new "
            "links.browser")


def _links(ctx: ToolContext, env: Environment) -> dict:
    """`browser`: a signed live-view link the human can open (in a browser or T3 Code's preview
    pane). The node's own viewer, so it works without the web app; before the browser's first page
    it says the browser is not running yet and shows it once it is. None until the browser lane
    exists (environment() gives it then). The same link comes back while it is valid (_view_link),
    with `browser_expires_at` and `browser_note`: how long it and the ones before it work."""
    links = _mgr(ctx).links(env)
    lanes = getattr(ctx.runtime, "lanes", None)
    if lanes is None or not callable(getattr(lanes, "take_control", None)):
        return links
    try:
        lanes.get(env.browser_lane)  # LaneNotFound: no browser lane yet
        from openajar.node.control_tools import take_over_link

        view = _view_link(ctx, env)
        link = take_over_link(ctx.runtime, env.browser_lane, control=True, link=view)
    except Exception:  # noqa: BLE001 - a link is a convenience; the environment works without one
        return links
    if link.get("url"):
        links["browser"] = link["url"]
        links["browser_expires_at"] = view.expires_iso
        links["browser_note"] = link_note(view)
    return links


def _keep_next(env: Environment) -> str:
    if env.keep == "save":
        return (". keep is save: environment_close() when the task is done saves it (disk and files) and deletes the "
                "machine, as idle would later; environment_open with this title resumes it")
    if env.keep == "live":
        return ". keep is live: environment_close() only lets it go (the machine stays); final=true deletes it"
    return ""


def _differs(mgr: EnvironmentManager, env: Environment, *, ref: str | None, size: str | None,
             hours: float | None, keep: str | None) -> tuple[dict, list[str]]:
    """What an environment_open asked for that the environment it got does not have, in words, and
    what it has instead ({} and [] when all of it holds). An attach keeps how it was opened; a
    resume keeps the saved machine and branch."""
    from datetime import timedelta

    applied: dict = {}
    words: list[str] = []
    if keep is not None and keep != env.keep:
        applied["keep"] = env.keep
        words.append(f'keep: you asked for "{keep}", and it stays "{env.keep}" as it was opened')
    if hours is not None:
        wanted = mgr._clock() + timedelta(hours=float(hours))
        if abs((env.expires_at - wanted).total_seconds()) > 600:
            applied["expires_at"] = mgr.summary(env)["expires_at"]
            words.append(f"hours: you asked for {float(hours):g}, and it lives until {applied['expires_at']} as it was "
                         "opened (it closes sooner when idle)")
    if size:
        name = str(size).strip().lower()
        have = env.machine.size if name in SIZES else env.machine.server_type
        if have != name:
            applied["size"] = env.machine.size or env.machine.server_type
            words.append(f"size: you asked for {name}, and it has {env.machine.cpu} CPU and "
                         f"{env.machine.memory_gb:g} GB ({applied['size']})" if env.machine.memory_gb is not None
                         else f"size: you asked for {name}, and it is {applied['size']}")
    if ref is not None and ref not in (env.ref, env.branch):
        applied["ref"] = env.ref or env.branch
        words.append(f"ref: you asked for {ref}, and it was opened at {env.ref or 'the default branch'}; "
                     f"switch with git checkout in {env.workdir}")
    return applied, words


def _on_words(ctx: ToolContext, handle: str) -> str:
    """How the agent's calls reach this computer: with its handle. A client with no session id (MCP
    2026-07-28, stdio) looks like every other chat of the agent, so only the handle reaches it."""
    if is_session(caller.binding(ctx)):
        return (f"calls without `on` go here (this chat's session holds it); on=\"{handle}\" works too.")
    return (f"keep on=\"{handle}\" and pass it on every call: only calls that carry it reach this machine, and "
            "a call without `on` is refused.")


def _with_ssh(mgr: EnvironmentManager, env: Environment, out: dict) -> None:
    """Local mode: the holder's own shell reaches the machine (openajar.environments.sshaccess). Only in
    results for the environment's holder; a server node gives none."""
    ssh = mgr.ssh_of(env)
    if ssh is None:
        return
    out["ssh"] = ssh
    if "next" in out:
        out["next"] += (". Your own shell reaches it too: ssh.command, and ssh.rsync moves many files at once "
                        "(openajar logs those commands as ssh calls)")


def _bigger_words(bigger: list[dict]) -> str:
    """machine.bigger in one line: each size with its CPUs, memory and price, and the call that opens one."""
    def one(b: dict) -> str:
        price = b.get("price_hourly_eur")
        cost = f", EUR {price:g}/h" if price else ""
        note = f"; {b['note']}" if b.get("note") else ""  # a dearer type here, a cheaper one there
        return f"{b['size']} ({b.get('server_type')}, {b.get('cpu')} CPU, {b.get('memory_gb'):g} GB{cost}{note})"

    return (", ".join(one(b) for b in bigger) +
            f': environment_open(title=<a new title>, size="{bigger[0]["size"]}") opens a bigger machine')


def _machine_brief(mgr: EnvironmentManager, env: Environment, bigger: list[dict] | None) -> dict:
    """The machine as environment_open gives it: its size, what it costs when it costs, the facts an agent
    needs before its first command (openajar.environments.facts) and the bigger sizes in one line.
    environment() has the provider and the rest."""
    m = env.machine
    out: dict = {"size": m.size or m.server_type, "server_type": m.server_type, "cpu": m.cpu,
                 "memory_gb": m.memory_gb}
    if m.size is None or m.size == m.server_type:
        out.pop("size")
    if env.price_hourly_eur:
        out["price_hourly_eur"] = env.price_hourly_eur
    if m.swap and not m.swap.startswith("none"):
        out["swap"] = m.swap
    if m.updates:
        out["updates"] = m.updates
    out.update(mgr.machine_notes(env))  # fell_back: another type had room, and what it costs
    if m.facts:
        out["facts"] = m.facts
    if bigger:
        out["bigger"] = _bigger_words(bigger)
    return {k: v for k, v in out.items() if v is not None}


def told(mgr: EnvironmentManager) -> dict[str, set[str]]:
    """What an environment_open result already gave the holder of each machine (its ssh, its facts), so
    environment() leaves it out. In memory: after a node restart environment() says it once more."""
    if not hasattr(mgr, "_told"):
        mgr._told = {}  # type: ignore[attr-defined]
    return mgr._told  # type: ignore[attr-defined]


def _open_next(ctx: ToolContext, env: Environment, handle: str) -> str:
    """What to do next with a ready machine: the tools in the list, how `on` works, and how the work ends."""
    w = env.workdir
    return ("Give the human links.browser, the live view of this machine's browser (T3 Code: preview_open it). "
            f"In your list: file_read, file_edit and file_write (a relative path starts in {w}); "
            f'terminal_exec(cmd="git status") runs a command in {w} (a read inside a pipeline, like grep or sed -n, '
            "is fine there); terminal_job_start(cmd=<a dev server or a long build>) runs past any call's 200 s, and "
            "terminal_job_read(until_port=3000 or until_exit=true) waits for it. " + _on_words(ctx, handle) +
            ' The other terminal tools: tools_more("terminals"); page checks: tools_more("ui_check"). '
            "localhost in browser_navigate is this machine; browser_screenshot(proof=\"...\") keeps a shot for the "
            "human. Done: environment_pull_request(title, commit=\"<message>\", close=true) commits, pushes a new "
            "branch, opens the pull request and closes (give the human its url); or push yourself and call "
            "environment_pull_request(title), then environment_close() (it answers in seconds; a save goes on in the "
            "background), or environment_close(keep_open=true) when the human asked to keep it open. "
            "environment_port(3000) gives the human a link to a dev server. Nothing here waits for a person; a "
            "delete or a force push of a branch this environment did not create is refused. Files: "
            "environment_upload() brings your own checkout, environment_download(path) brings files back")


def _open_result(ctx: ToolContext, mgr: EnvironmentManager, env: Environment, handle: str,
                 bigger: list[dict] | None = None, *, opened: str = "new", applied: dict | None = None,
                 differs: list[str] | None = None) -> dict:
    """environment_open's result: what the agent needs next and no more (S4-12: it was about 4,000
    characters). environment() has the rest: the provider, the bring-up's steps, the calls, git."""
    s = mgr.summary(env)
    links = _links(ctx, env)
    links.pop("browser_note", None)  # environment() says how long links last
    out = {"id": env.id, "title": env.title, "opened": opened, "state": "ready" if env.state == "ready" else env.state,
           "on": handle,
           "workdir": env.workdir, "repo": env.repo, "branch": env.branch, "machine": _machine_brief(mgr, env, bigger),
           "expires_at": s["expires_at"], "links": links, "keep": env.keep}  # no lane names: `on` is the way in
    if differs:
        out["applied"], out["differs"] = applied or {}, differs
    if env.resumed:
        out["resumed"] = env.resumed
    out.update(mgr.prepared_view(env))  # prepared and app (openajar.environments.preparing)
    app = env.app or {}
    if env.state == "ready":
        out["next"] = _open_next(ctx, env, handle)
        if env.resumed:
            out["next"] = ("Resumed: read resumed.note (git, files, services) and resumed.missing first. " + out["next"])
        out["next"] += _keep_next(env)
        if app.get("listening"):
            out["next"] = (f"The app runs already: `{app.get('command')}` is job {app.get('job_id')}, listening on port "
                           f"{app.get('port')}" + (f"; give the human app.link ({app['link']})" if app.get("link") else "")
                           + ". " + out["next"])
        elif app:
            out["next"] = f"The app did not come up: read app.why and app.log_tail and fix it. {out['next']}"
        _with_ssh(mgr, env, out)
        given = told(mgr)[env.id] = set()
        given.update(k for k in ("ssh",) if k in out)
        if env.machine.facts:
            given.add("facts")
    if opened in ("attached", "taken_over"):
        if opened == "taken_over":
            words = (f"Taken over: another chat of your agent held it and made no call for at least "
                     f"{mgr.settings.take_over_minutes} min. Its work is on it as that chat left it: read environment"
                     f"(on=\"{handle}\") and git status before you change anything. That chat's on no longer works. ")
        else:
            words = "Attached: this machine was already open with this title, and it is this chat's now, as it was. "
        if differs:
            words += ("Not as you asked: " + "; ".join(differs) + ". For a computer with what you asked, call "
                      "environment_open with another title. ")
        out["next"] = words + out.get("next", "")
    elif differs:
        out["next"] = "Resumed as it was saved. Not as you asked: " + "; ".join(differs) + ". " + out.get("next", "")
    if env.state == "starting" and env.restore_from:
        how = "the paused machine wakes" if (env.resumed or {}).get("from") == "paused" else \
            "a new machine, then the saved work"
        out["next"] = out.get("next", "") + (f"resuming from save {env.restore_from} ({how}): "
                                             f"environment(on=\"{handle}\") waits up to a minute for ready and "
                                             "then shows resumed.note")
    elif env.state == "starting":
        out["next"] = out.get("next", "") + ("still starting (the machine boots and installs its tools): "
                                             f"environment(on=\"{handle}\") waits up to a minute for ready, then gives "
                                             "links.browser for the human. Keep this on and pass it on every call")
    return out


def trim_detail(mgr: EnvironmentManager, env: Environment, out: dict) -> set[str]:
    """environment()'s detail without what an open one's result says to no purpose (GIVEN_AT_OPEN, the
    bring-up's steps once it is up, only the open's proposal of a prepared machine) and the machine's
    empty fields. Returns what the open already gave this chat (`told`), which the caller leaves out too."""
    out.pop("viewer", None)
    out.pop("commands", None)
    out["machine"] = {k: v for k, v in (out.get("machine") or {}).items() if v is not None}
    given = told(mgr).get(env.id, set()) if env.open else set()
    if "facts" in given:
        out["machine"].pop("facts", None)
    if env.open:
        for key in GIVEN_AT_OPEN:
            out.pop(key, None)
        prepared = out.get("prepared") or {}
        if set(prepared) <= {"used", "why"} and not prepared.get("used"):
            out.pop("prepared", None)  # only the open's proposal of a .openajar/environment.toml
        bringup = out.get("bringup") or {}
        if env.state == "ready" and bringup.get("ok") and not bringup.get("running"):
            out.pop("bringup", None)  # how it came up: environment_open's time, and the owner's timings
    return given


def drop_empty(out: dict) -> None:
    """environment()'s last step: an open network with nothing refused or routed, and every key in
    EMPTY_LEFT_OUT that holds nothing, are left out."""
    net = out.get("network") or {}
    if (net.get("policy") == "full" and not net.get("blocked") and not net.get("secrets")
            and not set(net) - {"policy", "allowed", "blocked", "secrets"}):
        out.pop("network", None)  # nothing narrowed, refused or routed (a limited one, an exit place are shown)
    for key in EMPTY_LEFT_OUT:
        if key in out and out[key] in (None, [], {}):
            out.pop(key)
