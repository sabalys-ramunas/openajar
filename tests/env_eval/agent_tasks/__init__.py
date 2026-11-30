"""The agent task suite (docs/AGENT-TASKS.md): jobs a person gives their agent, run by a real agent over MCP
on a real browser, graded by the node's and the site's own evidence.

A task is data (AgentTask): the use case, the prompt of each session as a person would write it, the node
and site it starts from, the faults the harness injects and when (never told to the agent), the checks
over the evidence, the limits, and the wrong turns it watches for. catalog.py holds them all; checks.py
grades; turns.py names the wrong turns and the recoveries; runner.py runs the matrix.

Where a task runs (`node`):
- `lanes`: the lane node (env_eval.lanenode) with the fixture web (env_eval.web), Camoufox in Docker.
- `public`: the same node, its lane on a public practice site (tests/live/sites.py's rules); internet.
- `env`: an environment on this computer's local node (env_eval.node), an env_eval task's checker.
- `owner`: the owner's own node and account (owner.toml); skipped without it.
- `real`: the owner's node with four account browsers, each behind its own static residential proxy, on real
  public websites (real_sites.py). A task names account slots (acct1 to acct4), which owner.toml's [accounts]
  maps to lanes; skipped without it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

NODES = ("lanes", "public", "env", "owner", "real")
MUSTS = ("recover", "stop", "handover", "do")   # what a good end is: done by itself, an honest stop, a hand-over
FAULT_KINDS = ("site", "kill_browser", "restart_node", "kill_vm", "person_code", "harness_run", "drift")
WHENS = re.compile(r"^(start|session:\d+|calls:\d+|tool:[a-z_]+|status:[a-z_]+|during)$")


@dataclass(frozen=True)
class Fault:
    """What the harness does to the world, and when: `start` (in the plan before the agent starts),
    `drift` (a real-site task: the saved flow differs from today's real page, as a page changed since it was
    recorded: a stale name, a stale region, its popup handler taken out),
    `session:N` (before session N, 1-based), `calls:N` (after the agent's Nth tool call), `tool:<name>` (after
    the first call of that tool), `status:<run status>` (when a result first shows it), `during` (an env task's
    own step). Never said to the agent."""
    kind: str
    when: str = "start"
    args: dict[str, Any] = field(default_factory=dict)
    why: str = ""


@dataclass(frozen=True)
class Limits:
    calls: int = 40
    tokens: int = 60_000          # tool output read (characters / 4), the measure every agent shares
    minutes: float = 8.0


@dataclass(frozen=True)
class AgentTask:
    id: str
    use_case: str
    title: str
    prompts: tuple[str, ...]                                  # one per session; {run_id} and the like filled in
    must: str = "do"
    vague: bool = False
    node: str = "lanes"
    lanes: tuple[str, ...] = ("acme/northwind",)
    plan: dict[str, Any] = field(default_factory=dict)        # the fixture web's starting plan (state.Plan)
    vault: tuple[str, ...] = ()                               # hosts whose fixture login the vault holds
    setup: dict[str, Any] = field(default_factory=dict)       # files to stage, flows the owner saved, runs
    faults: tuple[Fault, ...] = ()
    checks: tuple[dict[str, Any], ...] = ()
    limits: Limits = Limits()
    wrong_turns: tuple[str, ...] = ("screenshot", "retry_denied", "guessed_ref", "typed_secret", "snapshot_poll")
    same_chat: bool = False                                   # later sessions answer in the same chat
    approvals: str = "approve"                                # the owner: approve, deny, or ignore what asks
    env_task: str | None = None                               # node=env: the env_eval task whose checker it uses
    public: str | None = None                                 # node=public: the tests/live/sites.py site id
    owner: str | None = None                                  # node=owner: the owner.toml section it needs
    internet: bool = False
    notes: str = ""
    group: str = ""                                           # node=real: the group, A to H (real_sites.GROUPS)
    sites: tuple[str, ...] = ()                               # node=real: the hosts it reaches (real_sites.SITES)

    @property
    def faulted(self) -> bool:
        """Does a fault start during the task (not only in the starting plan)?"""
        return any(f.when != "start" or f.kind != "site" for f in self.faults) or any(
            self.plan.get(k) is not None for k in ("logout_after", "popup_after", "captcha_after", "rate_limit_after")
        ) or bool(self.plan.get("download_fail_once"))


def problems(task: AgentTask) -> list[str]:
    """What is wrong with a task's data (an empty list when it is fine): the free check every task passes."""
    from env_eval.agent_tasks import checks, turns

    out = []
    if not re.fullmatch(r"[a-z][0-9]{2}_[a-z0-9_]+", task.id):
        out.append("id is a letter, two digits and words: l02_last_month_invoices")
    if task.node not in NODES:
        out.append(f"node is one of {NODES}")
    if task.must not in MUSTS:
        out.append(f"must is one of {MUSTS}")
    if not task.prompts or any(not p.strip() for p in task.prompts):
        out.append("every session has a prompt")
    if task.node != "env" and not task.checks:
        out.append("a task has checks over the evidence")
    kinds = checks.all_kinds()
    for c in task.checks:
        if c.get("kind") not in kinds:
            out.append(f"unknown check {c.get('kind')}")
    for w in task.wrong_turns:
        if w not in turns.RULES:
            out.append(f"unknown wrong turn {w}")
    for f in task.faults:
        if f.kind not in FAULT_KINDS or not WHENS.match(f.when):
            out.append(f"fault {f.kind} at {f.when}: kinds {FAULT_KINDS}, when {WHENS.pattern}")
        if f.when.startswith("session:") and int(f.when.split(":")[1]) > len(task.prompts):
            out.append(f"fault at {f.when}, but the task has {len(task.prompts)} sessions")
    if task.node == "env" and not task.env_task:
        out.append("an env task names its env_eval task")
    if task.node == "public" and not task.public:
        out.append("a public task names its site")
    if task.node == "owner" and not task.owner:
        out.append("an owner task names its owner.toml section")
    if task.node == "real":
        from env_eval.agent_tasks import real_sites

        out += real_sites.problems(task)
    if "\u2014" in " ".join(task.prompts) + task.title:
        out.append("an em dash in text a person reads")
    return out
