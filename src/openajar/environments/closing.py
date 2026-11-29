"""An agent's close answers in seconds; the save goes on (docs/ENVIRONMENTS.md, "Closing"). A mixin of
EnvironmentManager, and the words environment_close, environment_open and environment() say about it.

environment_close of a keep "save" environment waits CLOSE_WAIT_S at most, then answers state "closing"
while the save (the file part, then the disk snapshot) and the delete go on in the background on the node.
Nothing is lost on the way, by the rules every delete follows (F1, "no delete without positive evidence"):

- the close is on the record first (state closing, its reason): a node killed or stopped during the save
  finds it on start and saves it again (Reaping._closing, its link brought back first), and what the
  snapshot stopped is kept on the record too (Environment.save_stopped), so the save after a restart
  still starts those services on a resume;
- the machine is deleted only after the save reads back whole (Saving.save_env, then _teardown);
- a save that fails gives the machine back as ready, let go (its title gets it at once), with save_error,
  and the owner is told; the reaper tries again later;
- an environment_open of the title while the save runs waits for it (`wait_closing`) and then resumes
  from that save, or gets the machine back if the save failed: never a second machine from an older save.
  A wait past what the call may take is environment_not_ready, with when to call again.

A chat that only lets go (environment_close(keep_open=true): the person said to leave it open, or a
build runs on for a later chat) keeps the machine as it is, held by no chat, so the next chat's
environment_open(title) takes it at once (openajar.environments.picking).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from datetime import datetime
from typing import Any

from openajar.core import clock, progress
from openajar.core.errors import OpenajarError
from openajar.environments.models import Environment
from openajar.environments.picking import is_let_go, same_title

CLOSE_WAIT_S = 0.5           # an agent's close of a keep "save" one answers after this at most
OPEN_WAITS_FOR_SAVE_S = 150.0  # an open of a title whose save runs waits this long for it at most
POLL_S = 1.0
OWNER_CLOSE_WAIT_S = 90.0      # `openajar environments close` waits this long for the close, then it goes on

log = logging.getLogger("openajar.environments")


class Closing:
    """For EnvironmentManager (its store, clock, close, record_call and let_go_of)."""

    close_wait_s: float = CLOSE_WAIT_S  # how long an agent's close of a keep "save" one waits for its save

    # ================================================================ an agent's close or save, bounded
    def background(self) -> progress.Background:
        """An agent's close and save: a call waits progress.LONG_CALL_S at most (a close CLOSE_WAIT_S), then
        the work goes on."""
        return self.__dict__.setdefault("_background", progress.Background())

    def _bg_steps(self) -> dict[str, tuple[progress.CallProgress, datetime]]:
        """The step each background close or save is at, and when it began (environment() shows them)."""
        return self.__dict__.setdefault("_bg_progress", {})

    def in_background(self, env_id: str) -> str | None:
        """"closing" or "saving" while an agent's close or save of this environment goes on in the background."""
        bg = self.background()
        if bg.running(f"close:{env_id}"):
            return "closing"
        if bg.running(f"save:{env_id}"):
            return "saving"
        return None

    def background_view(self, env_id: str) -> dict | None:
        """environment()'s `background`: what an agent's close or save does now and how long it has run, or
        None when none runs."""
        what = self.in_background(env_id)
        if what is None:
            return None
        got = self._bg_steps().get(env_id)
        out: dict = {"doing": what, "step": (got[0].step if got else "") or "saving"}
        if got is not None:
            out["since"] = clock.iso_or_none(got[1], z=True)
            out["seconds"] = int((self._clock() - got[1]).total_seconds())  # type: ignore[attr-defined]
        return out

    def _tracked(self, env_id: str, tool: str, work: Any, summary: str = "") -> Any:
        """`work` (a coroutine function) run with a progress of its own, that environment() reads while it
        runs in the background; a refusal or a failure is one of the environment's last calls (whether the
        call still waited for it or not)."""
        async def run() -> Any:
            p, token = progress.begin(tool)
            self._bg_steps()[env_id] = (p, self._clock())  # type: ignore[attr-defined]
            try:
                return await work()
            except Exception as e:  # past the call's wait nobody reads it: logged, and one of its last calls
                code = e.code if isinstance(e, OpenajarError) else "internal"
                if isinstance(e, OpenajarError):
                    log.warning("environment %s: %s failed: %s", env_id, tool, e.message)
                else:
                    log.exception("environment %s: %s failed", env_id, tool)
                with contextlib.suppress(Exception):
                    env = self.store.get(env_id)  # type: ignore[attr-defined]
                    self.record_call(env.terminal_lane, tool, ok=False, error=code,  # type: ignore[attr-defined]
                                     summary=summary)
                raise
            finally:
                progress.end(token)
                self._bg_steps().pop(env_id, None)

        return run

    async def close_bounded(self, env_id: str, *, wait_s: float | None = None, summary: str = "",
                            **kw: Any) -> Environment:
        """close() for an agent's call: StillWorking past `wait_s` (LONG_CALL_S when None), and the close
        goes on. A second call while it runs waits on the same close."""
        work = self._tracked(env_id, "environment_close", lambda: self.close(env_id, **kw),  # type: ignore[attr-defined]
                             summary)
        return await self.background().run(f"close:{env_id}", work, budget_s=wait_s,
                                           still=lambda: self._still(env_id, "closing"))

    async def save_bounded(self, env: Environment, **kw: Any) -> Any:
        work = self._tracked(env.id, "environment_save", lambda: self.save_env(env, **kw))  # type: ignore[attr-defined]
        return await self.background().run(f"save:{env.id}", work, still=lambda: self._still(env.id, "saving"))

    def _still(self, env_id: str, what: str) -> dict:
        env = self.store.get(env_id)  # type: ignore[attr-defined]
        got = self._bg_steps().get(env_id)
        step = (got[0].step if got else "") or "saving"
        out = {"id": env_id, "title": env.title, "state": what, "keep": env.keep, "still_working": step}
        if what == "closing":
            out["next"] = (f"closing in the background: openajar saves it ({step}) and deletes the machine only once "
                           "the save reads back whole. Nothing is lost and nothing waits on you: if the save fails, "
                           "the machine stays and the owner is told. Tell the human: say \"continue "
                           f"{env.title} in openajar\"; environment_open(title=\"{env.title}\") in any chat waits for "
                           "this save and resumes from it. environment(on=\"<your on>\") shows the save until it ends. "
                           "Do not call it again with discard=true")
            return out
        out["next"] = (f"openajar is still {what} it ({step}); it goes on in the background, and nothing is lost. "
                       "Call environment() in a minute or two: it shows `background` until it is done, then the "
                       "save or the error. Do not call it again with discard=true.")
        return out

    # ================================================================ the owner's close (`openajar environments close`)
    async def owner_close(self, env_id: str, *, discard: bool) -> dict:
        """The owner's close, done now by the node that holds the environment's tunnel, browser and machine,
        rather than left to a later pass (which a close that already runs holds off: field report 2026-11-29).
        One marked closing before, whose close saves (a CLI of an older node, a node stopped during its save), is
        saved first as the reaper would. Waits OWNER_CLOSE_WAIT_S at most; past it the close goes on, and the
        answer says so. A refusal (unsaved_work) or a machine it could not delete (machine_left) raises."""
        env = self.store.get(env_id)  # type: ignore[attr-defined]
        if not env.open:
            return owner_outcome(self, env, already=True)
        reason = "closed by the owner (openajar environments close)" + (" (discarded)" if discard else "")

        async def close() -> Any:
            e = self.store.get(env_id)  # type: ignore[attr-defined]
            if e.state == "closing" and not discard and _saves_at_close(e):
                return await self._closing(e, self._clock(), {})  # type: ignore[attr-defined]  (Reaping)
            return await self.close(env_id, discard=discard, final=True, reason=reason)  # type: ignore[attr-defined]

        try:
            await self.background().run(f"close:{env_id}", self._tracked(env_id, "environment_close", close, "owner"),
                                        budget_s=OWNER_CLOSE_WAIT_S, still=lambda: self._still(env_id, "closing"))
        except progress.StillWorking:
            env = self.store.get(env_id)  # type: ignore[attr-defined]
            return {**owner_outcome(self, env), "state": "closing", "background": True,
                    "next": "it is still being closed (a save takes minutes): the node goes on with it and deletes the "
                            "machine once it is done. `openajar environments show " + env.id + "` shows when it ends"}
        return owner_outcome(self, self.store.get(env_id))  # type: ignore[attr-defined]

    # ================================================================ the close on the record
    def _mark_closing(self, env_id: str, reason: str) -> Environment:
        """An agent's close of a keep "save" one begins: state closing with its reason. A node that stops
        before the save is made saves it on start (Reaping._closing); a save that fails gives it back
        (`_unmark_closing`)."""
        def closing(e: Environment) -> bool:
            if e.state != "ready":
                return False
            e.state, e.closed_reason = "closing", reason
            return True

        return self.store.update(env_id, closing)  # type: ignore[attr-defined]

    def _unmark_closing(self, env_id: str) -> Environment:
        """Its close's save failed: ready again, as it was, and let go (the chat that closed it is done with it,
        so its title gets it at once in any chat; that chat's handle still reaches it)."""
        def ready(e: Environment) -> bool:
            if e.state != "closing":
                return False
            e.state, e.closed_reason = "ready", None
            self.let_go_of(e)  # type: ignore[attr-defined]  (Picking)
            return True

        return self.store.update(env_id, ready)  # type: ignore[attr-defined]

    # ================================================================ an open while the save runs
    def closing_titled(self, family: str | None, title: str) -> Environment | None:
        """The family's environment of this title whose close makes a save now (keep "save", not discarded),
        else None. A close that saves nothing leaves no newer save to wait for."""
        for e in self.store.open():  # type: ignore[attr-defined]
            if (family is None or e.family == family) and same_title(e.title, title) and _saves_at_close(e) and (
                    e.state == "closing" or self.in_background(e.id) == "closing"):
                return e
        return None

    async def wait_closing(self, family: str | None, title: str, wait_s: float) -> float:
        """An environment_open of a title whose close runs: wait for that close (its save) up to `wait_s`, with
        the step in the call's progress. Returns the seconds waited (0: none ran). Raises
        environment_not_ready when it still runs after the wait: nothing was opened."""
        env = self.closing_titled(family, title)
        if env is None:
            return 0.0
        loop = asyncio.get_running_loop()
        began = loop.time()
        while env.open and _saves_at_close(env) and (env.state == "closing" or self.in_background(env.id) == "closing"):
            waited = loop.time() - began
            view = self.background_view(env.id) or {}
            step = view.get("step") or "saving it"
            if waited >= wait_s:
                from openajar.environments.errors import EnvironmentNotReady

                raise EnvironmentNotReady(
                    f"\"{env.title}\" is being saved and closed by its last chat ({step}, {waited:.0f} s waited here), "
                    "and nothing was opened, so no second machine starts from an older save. Call "
                    f"environment_open(title=\"{env.title}\") again in a minute: it waits for this save and resumes "
                    "from it. environment() lists it as closing meanwhile")
            progress.step(f"waiting for the save of \"{env.title}\" to finish first ({step}, {waited:.0f} s so far)")
            await asyncio.sleep(min(POLL_S, max(0.05, wait_s - waited)))
            env = self.store.get(env.id)  # type: ignore[attr-defined]
        return loop.time() - began


def _saves_at_close(env: Environment) -> bool:
    return env.keep == "save" and "(discarded)" not in (env.closed_reason or "") and \
        "(forgotten)" not in (env.closed_reason or "")


def keep_open_result(mgr: Any, env: Environment) -> dict:
    """environment_close(keep_open=true): the chat lets the machine go and it stays as it is."""
    if env.state == "closing":
        return {"id": env.id, "title": env.title, "state": "closing", "keep": env.keep,
                "next": "it is being saved and closed already; environment() shows when that ends"}
    env = mgr.let_go(env.id) if not is_let_go(env) else env
    then = {"save": "its keep is save: when it idles it is saved and deleted, and its title resumes that save",
            "live": "its keep is live: it stays until a final close",
            }.get(env.keep, "its keep is none: when it idles with everything pushed it is deleted; work that is "
                            "not pushed is kept to its time limit, then saved first")
    return {"id": env.id, "title": env.title, "state": env.state, "keep": env.keep, "machine": "kept",
            "kept_open": True, "cost_eur": mgr.cost_now(env),
            "next": (f"left open and let go: the machine and what runs on it (jobs, servers) stay as they are, and no "
                     f"chat holds it. Tell the human: say \"continue {env.title} in openajar\"; "
                     f"environment_open(title=\"{env.title}\") in the next chat takes it at once, with its work. "
                     f"Your on works until then. {then}")}


def closing_view(mgr: Any, env: Environment, out: dict) -> None:
    """environment() of one whose close runs, ended, or failed: `background` and a `next` that says so."""
    if (bg := mgr.background_view(env.id)) is not None:
        out["background"] = bg
        if bg["doing"] == "closing":
            out["next"] = (f"closing in the background: {bg['step']} ({bg.get('seconds', 0)} s so far). Nothing waits "
                           f"on you; environment_open(title=\"{env.title}\") waits for this save and resumes from it")
        return
    if env.state == "closing":
        out["next"] = ("closing: the node saves it, then deletes the machine (after a restart of the node it does "
                       f"that on its next pass); environment_open(title=\"{env.title}\") waits for it")
    elif not env.open and env.last_save_id and "saved as" in (env.closed_reason or ""):
        out["next"] = (f"closed: saved as {env.last_save_id}, and the machine is {env.vm_state or 'gone'}. "
                       f"environment_open(title=\"{env.title}\") resumes it in any chat of your agent")
    elif env.open and env.save_error and is_let_go(env):
        out["next"] = (f"the close's save failed ({env.save_error[:300]}), so the machine is kept as it was and the "
                       "owner was told. environment_close() tries again; environment_open(title="
                       f"\"{env.title}\") in any chat takes it back with its work")


def read_only_result(mgr: Any, env: Environment, handle: str) -> dict:
    """environment_open(read_only=true): a handle to read another chat's machine without taking it."""
    jobs = [j for j in mgr._commands(env) if str(j.get("id", "")).startswith("job-")][:10]
    return {"id": env.id, "title": env.title, "state": env.state, "on": handle, "read_only": True,
            "repo": env.repo, "workdir": env.workdir, "jobs": jobs,
            "use": mgr.use_words(env, mgr._clock()),
            "next": (f"read only: with on=\"{handle}\", terminal_jobs lists its jobs, terminal_job_read(job_id) reads "
                     "one's output, file_read reads a file, environment() shows it. Nothing else runs with it, and "
                     "the chat that holds it keeps it. To work on it: environment_open(title="
                     f"\"{env.title}\", take_over=true) once that chat is done with it (at once when it let it go)")}


# ================================================================ the close's result
async def refuse_unsaved(mgr: Any, env: Environment, why: str) -> None:
    """forget=true without discard: the work that is not pushed would be lost, so it is refused as a close is."""
    from openajar.environments.errors import UnsavedWork

    repos = await mgr.git_repos(env)
    unsaved = mgr.unsaved_of(repos) if repos is not None else None
    if unsaved is not None:
        raise UnsavedWork(f"environment {env.id} has work that is not pushed: {mgr.unsaved_words(unsaved)}. "
                          f"{why}: push it first, or pass discard=true as well if the user agreed to lose it",
                          unsaved)


def owner_outcome(mgr: Any, env: Environment, *, already: bool = False) -> dict:
    """What the owner's close answers: the record's state, what became of its machine, and what is next."""
    vm = env.vm_id
    machine = env.vm_state or ("none" if not vm else "unknown")
    saved = env.last_save_id if "saved as" in (env.closed_reason or "") else None
    out = {"id": env.id, "title": env.title, "state": env.state, "keep": env.keep, "vm_id": vm, "machine": machine,
           "saved": saved, "already": already}
    if env.open and env.save_error:
        out["next"] = (f"its save failed ({env.save_error[:300]}), so the machine is kept as it was. `openajar "
                       f"environments close {env.id} --discard` deletes it without a save")
    elif env.open:
        out["next"] = f"it is {env.state}"
    elif machine in ("deleted", "none", "paused"):
        out["next"] = f"closed: {machine_words(mgr, env)}" + (f", saved as {saved}" if saved else "")
    else:
        out["next"] = (f"closed, but its machine {vm} is {machine} at the provider: the node keeps deleting it, and "
                       f"`openajar vm destroy {vm}` deletes it now")
    return out


def left_words(env: Any, why: str) -> str:
    """A close that could not delete its machine: which machine, why, and how the owner deletes it now."""
    vm = env.vm_id or "its machine"
    return (f"environment {env.id} ({env.title}) is not closed: its machine {vm} could not be deleted ({why[:300]}), "
            "so it may still run and bill. The node tries the delete again on its next pass; to delete it now, "
            f"run `openajar vm destroy {vm}`, then `openajar environments close {env.id} --discard` closes the record")


def machine_words(mgr: Any, env: Any) -> str:
    """What became of a closed environment's machine: "the machine is deleted", or, for a machine of the
    owner's handed over whole (openajar.vms.whole), that it is free again (nothing of theirs is deleted)."""
    state = env.vm_state or "unknown"
    whole = getattr(mgr.vms().provider(), "whole", None)
    if state == "deleted" and callable(whole) and whole(env.machine.location):
        return f"your machine {env.machine.location} is free again (its /work is emptied)"
    return f"the machine is {state}"


def pause_words(mgr: Any, saved: dict) -> str:
    from openajar.environments import comeback

    if saved.get("paused"):  # the machine itself, asleep (openajar.environments.pausing)
        from openajar.environments.pausing import paused_words

        return paused_words(mgr.saves().find(saved["save_id"])[0])
    snap = saved.get("snapshot") or None
    gb = (snap or {}).get("gb")
    provider = getattr(mgr.vms().provider(), "name", "")
    provider = provider if snap or provider == "own" else ""  # a save of files there goes back onto that machine
    from openajar.vms.providers import FREE

    cost = round(gb * mgr.settings.snapshot_eur_per_gb_month, 4) if gb and provider not in FREE else 0.0
    return comeback.pause_words(cost, snapshot=snap is not None, provider=provider)


def saved_result(mgr: Any, save_id: str) -> dict:
    """What environment_save returns, and environment_close's `saved`."""
    from openajar.core import clock

    m, _ = mgr.saves().find(save_id)
    snap = {"id": m.snapshot.id, "gb": m.snapshot.gb} if m.snapshot is not None else None
    out = {"save_id": m.id, "saved_at": clock.iso_or_none(m.saved_at, z=True), "snapshot": snap, "files": m.files,
           "bytes": m.bytes, "commits": m.commits, "verified": True}
    if m.paused is not None:  # the machine paused with its memory, in place of a snapshot
        out["paused"] = {"machine": m.paused.vm_id, "cost_eur_month": m.paused.eur_month, "estimate": True}
    return out


async def read_only_open(ctx: Any, mgr: Any, family: str | None, title: str,
                          repo: str | None) -> dict:
    """environment_open(read_only=true): a read-only handle to the live machine of this title, held or not."""
    from openajar.core.models import Effect
    from openajar.core.tools import refuse_frozen
    from openajar.environments.errors import NoEnvironment

    env = mgr._titled(title, family, repo)
    if env is None:
        raise NoEnvironment(f"no machine titled \"{title}\" is open, so there is nothing to read: read_only reads one "
                            "that is open. environment() lists the open and saved ones; environment_open(title="
                            f"\"{title}\") without read_only resumes a saved one")
    refuse_frozen(ctx, lanes=env.lanes.values())
    await ctx.authorize(Effect.READ, summary=f"read environment {env.id} ({env.title}) without taking it")
    handle = mgr.give_reader(env)
    ctx.trace("environment_open", lane=env.terminal_lane, environment=env.id, opened="read_only")
    return read_only_result(mgr, env, handle)
