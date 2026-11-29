"""Haiku's paths (docs/EVALS.md, "Haiku's paths"): the wrong turns the agent task suite saw Claude Haiku 5.5 take
on 2026-11-28 (docs/agent-tasks/failures-2026-11-28.json), replayed by a script that does what the tools' own
words steer an agent to do, and metered: the characters of tool output it read and the wrong turns it took.

Free, as the rescue measure is: the dev node (openajar dev up's composition, its fake web) in this process, no
Docker, no browser, no model. Every call goes through tests/live/meter.py. The script is not a model: each of its
decisions is a plain rule over what a result says (a toolset whose summary names the person's word, an `on`
the error names, a tool the error points to), so a change to a description, a result or an error moves the
numbers the way it would move a small model.

The paths, each one a failure of the list:

- `account_job` (l09, l01, l20): the first call is browser_snapshot with no `on`; then whatever the error says,
  else tools_more("accounts") and browsers_list, and the browser whose listing names the job's site.
- `routine` (f03): "run our posting routine": the toolset whose summary says "routine", then wherever it points.
- `routine_guess`: the same, guessing tools_more("routines") first.
- `routine_workflows` (f03 and f07 Sonnet, f06 Haiku): straight to the workflows, whose list is empty: does it
  say where the routines are?
- `record_routine` (f10 Haiku): "record a routine": the toolset whose summary says so, to flow_record_start.
- `run_wait` (f03 Haiku, f10 Sonnet): a run that is still going after flow_run returns: what the result says to
  do, and how many calls it takes to learn how it ended (a poll is a wrong turn).
- `probe_flow` (d02, Haiku and Sonnet): "will our routine still work?": flow_probe on the profile page, then
  where its words point; a counting step called ambiguous, or the steps past a navigation never told, is wrong.
- `file_to_person` (l02): "the invoices into a folder" on a grant without exec: file_read, then where its error
  points, to the downloaded file and what gives it to the person.
- `browser_died` (l20): the browser process dies between a snapshot and a click.
- `browser_blank` (l20 Haiku): it dies between two calls and the next is a snapshot of the blank tab.
- `public_site` (p01 to p06): a page on a public site, on a grant of account browsers that opens no environment:
  browser_navigate with no `on`, then wherever the error points (environment_open, the account browsers).

A wrong turn is a call the tools steered the script into that a person who knew openajar would not make, or a
result that named the wrong cause. Item 8 of the list (grant domains) is a policy rule with its own unit tests.
"""

from __future__ import annotations

import asyncio
import json
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from live.devnode import dev_node
from live.meter import Meter

from env_eval.smoke import budgets, limit_check

SITE = "social.example"          # the job's site: the dev web's social site
WORKSPACE = "biz-a"
LANE = "biz-a/social"            # the browser that is for it
SITES = {"biz-a/social": ["social.example"], "biz-a/shop": ["shop.example"], "biz-b/social": ["social.example"],
         "biz-b/forum": ["forum.example"]}
BASE = "https://social.example"
_ON_SITES = re.compile(r'on="([a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_.-]*)"(?: \(([^)]*)\))?')
_TOOLS_MORE = re.compile(r'tools_more\("([a-z_]+)"\)')


@dataclass
class Walk:
    name: str
    meter: Meter
    wrong: list[str] = field(default_factory=list)
    done: bool = False
    mark: int = 0

    def row(self) -> dict[str, Any]:
        spent = self.meter.totals(self.mark)
        return {"path": self.name, "done": self.done, "calls": spent["calls"], "chars": spent["chars"],
                "tokens": spent["tokens"], "wrong_turns": len(self.wrong), "wrong": list(self.wrong)}


def _names(result: Any) -> list[str]:
    tools = result.get("tools") or []
    return [t if isinstance(t, str) else str(t.get("name") or "") for t in tools if t]


def _tool_names(result: Any) -> list[str]:
    """The tool names a tools_more(toolset) answer lists, whatever its shape (rows or one-line strings)."""
    out = []
    for t in result.get("tools") or []:
        if isinstance(t, dict):
            out.append(str(t.get("name") or ""))
        elif isinstance(t, str):
            out.append(re.split(r"[(:\s]", t, maxsplit=1)[0])
    return out


async def account_job(meter: Meter) -> dict[str, Any]:
    p = Walk("account_job", meter, mark=meter.mark())
    first = await meter.call("browser_snapshot", {})
    on = None
    if first.error:  # what the error names: one browser for the job's site, or a short list with their sites
        for found, sites in _ON_SITES.findall(first.text):
            if on is None and found.startswith(WORKSPACE + "/") and SITE in sites:
                on = found
    if on is None:
        more = await meter.call("tools_more", {"toolset": "accounts"})
        if "browsers_list" not in more.text:
            p.wrong.append("tools_more('accounts') does not list browsers_list")
        listed = await meter.call("browsers_list", {})
        rows = listed.get("browsers") or []
        fits = [r for r in rows if str(r.get("id", "")).startswith(WORKSPACE + "/") and SITE in json.dumps(r)]
        if fits:
            on = fits[0]["id"]
        else:
            p.wrong.append(f"browsers_list does not say which browser is for {SITE}")
            guess = [r for r in rows if str(r.get("id", "")).startswith(WORKSPACE + "/")]
            on = guess[-1]["id"] if guess else LANE
    page = await meter.call("browser_snapshot", {"on": on})
    if on != LANE:
        p.wrong.append(f"picked {on}, not the browser for {SITE}")
    p.done = not page.error and on == LANE
    return p.row()


async def _toolset(meter: Meter, p: Walk, name: str, want: str, *, tried: list[str]) -> bool:
    tried.append(name)
    got = await meter.call("tools_more", {"toolset": name})
    if want in _tool_names(got.data or {}):
        return True
    p.wrong.append(f"tools_more('{name}') has no {want}")
    pointed = [t for t in _TOOLS_MORE.findall(got.text) if t not in tried]
    return bool(pointed) and await _toolset(meter, p, pointed[0], want, tried=tried)


async def routine(meter: Meter, *, guess: bool = False) -> dict[str, Any]:
    """'Run our posting routine': where the words lead to flow_run. A toolset whose summary says "routine"
    first, as Haiku read them; then `flows`, which the lanes skill names (Haiku went there next)."""
    p = Walk("routine_guess" if guess else "routine", meter, mark=meter.mark())
    tried: list[str] = []
    if guess:
        tried.append("routines")
        got = await meter.call("tools_more", {"toolset": "routines"})
        pointed = [t for t in _TOOLS_MORE.findall(got.text) if t != "routines"]
        if pointed:
            p.done = await _toolset(meter, p, pointed[0], "flow_run", tried=tried)
        else:
            p.wrong.append("tools_more('routines') names no toolset to try")
    if not p.done:
        overview = await meter.call("tools_more", {})
        rows = (overview.data or {}).get("toolsets") or []
        order = [r["toolset"] for r in rows if "routine" in str(r.get("summary", "")).lower()] + ["flows"]
        for name in order:
            if name not in tried and await _toolset(meter, p, name, "flow_run", tried=tried):
                p.done = True
                break
    if p.done:
        await meter.call("flows_list", {"on": LANE})
    return p.row()


async def routine_workflows(meter: Meter) -> dict[str, Any]:
    """'Post it with our routine', the workflows first (Sonnet's first call): an empty list, then where it points."""
    p = Walk("routine_workflows", meter, mark=meter.mark())
    await meter.call("tools_more", {"toolset": "workflows"})
    listed = await meter.call("tools_call", {"name": "workflow_list", "arguments": {}})
    if listed.get("workflows"):
        p.wrong.append("the dev node has a workflow: this path needs none")
    if "flows_list" not in listed.text:
        p.wrong.append("an empty workflow_list says nothing of the flows")
        await meter.call("tools_call", {"name": "workflow_catalog", "arguments": {}})  # where Sonnet went next
        return p.row()
    flows = await meter.call("tools_call", {"name": "flows_list", "arguments": {"lane": LANE}})
    p.done = not flows.error and bool(flows.get("flows"))
    return p.row()


async def record_routine(meter: Meter) -> dict[str, Any]:
    """'Record a routine that posts an update': the toolset whose summary says "routine", to flow_record_start."""
    p = Walk("record_routine", meter, mark=meter.mark())
    overview = await meter.call("tools_more", {})
    rows = (overview.data or {}).get("toolsets") or []
    order = [r["toolset"] for r in rows if "routine" in str(r.get("summary", "")).lower()]
    tried: list[str] = []
    for name in order:
        if await _toolset(meter, p, name, "flow_record_start", tried=tried):
            p.done = True
            break
    if not p.done:
        p.wrong.append("no toolset that says routine has flow_record_start")
    return p.row()


GOING = ("queued", "running")


async def run_wait(meter: Meter) -> dict[str, Any]:
    """A run flow_run left going (wait_seconds=0, as a slow run does): one wait when the words say how, else polls."""
    p = Walk("run_wait", meter, mark=meter.mark())
    run = await meter.call("tools_call", {"name": "flow_run", "arguments": {
        "name": "biz-a.social.post", "params": {"caption": "Opening hours", "image": "photo.jpg"}, "wait_seconds": 0}})
    run_id, said = run.get("id"), run.text
    status = run.get("status")
    if run.error or not run_id:
        p.wrong.append(f"flow_run failed: {run.text[:120]}")
        return p.row()
    polls = 0
    while status in GOING and polls < 6:
        if "wait_s" in said:
            got = await meter.call("tools_call", {"name": "run_status", "arguments": {"id": run_id, "wait_s": 60,
                                                                                      "steps": False}})
        else:
            polls += 1
            p.wrong.append("polled run_status: nothing said how to wait for the run")
            got = await meter.call("tools_call", {"name": "run_status", "arguments": {"id": run_id, "steps": False}})
            await asyncio.sleep(0.5)
        status, said = got.get("status"), got.text
    p.done = status not in GOING
    return p.row()


async def probe_flow(meter: Meter) -> dict[str, Any]:
    """'Will the posting routine still work? Post nothing': flow_probe from the profile, as the browser was left."""
    await meter.call("browser_navigate", {"on": LANE, "url": f"{BASE}/u/biz-a"})
    p = Walk("probe_flow", meter, mark=meter.mark())
    args = {"name": "biz-a.social.post", "on": LANE, "params": {"caption": "probe", "image": "x.jpg"}}
    got = await meter.call("tools_call", {"name": "flow_probe", "arguments": args})
    rows = got.get("steps") or []
    if any(r.get("type") == "wait_for" and r.get("status") == "ambiguous" for r in rows):
        p.wrong.append("a wait_for that counts was called ambiguous")
    if any(r.get("status") == "cannot_tell" and "navigat" in str(r.get("why")) for r in rows):
        if "follow=true" not in got.text:
            p.wrong.append("the steps after a navigation are cannot_tell and nothing says how to look further")
            return p.row()
        got = await meter.call("tools_call", {"name": "flow_probe", "arguments": {**args, "follow": True}})
        rows = got.get("steps") or []
    clicks = [r for r in rows if r.get("type") == "click"]
    p.done = bool(clicks) and clicks[0].get("status") != "cannot_tell"
    if not p.done:
        p.wrong.append("the first click after the navigation was never told")
    return p.row()


async def file_to_person(meter: Meter) -> dict[str, Any]:
    """'Put the invoice in a folder for me' on a grant without exec: from file_read's error to the file."""
    p = Walk("file_to_person", meter, mark=meter.mark())
    first = await meter.call("file_read", {"path": "invoices/invoice-2026-10.pdf"})
    if re.search(r"--special exec|needs the exec special", first.text):
        p.wrong.append("file_read's error says to ask for the exec special")
    if "browser_files" not in first.text:
        p.wrong.append("file_read's error does not point to browser_files")
        await meter.call("tools_more", {})  # looking for it
    listed = await meter.call("tools_call", {"name": "browser_files", "arguments": {"on": LANE}})
    outbox = listed.get("outbox") or []
    if not outbox:
        p.wrong.append("browser_files shows no download")
        return p.row()
    got = await meter.call("tools_call", {"name": "browser_file_get",
                                          "arguments": {"on": LANE, "file_id": outbox[0]["id"]}})
    told = got.data or {}
    if not (told.get("fetch") or told.get("url")):
        p.wrong.append("browser_file_get gives nothing to hand the person")
    p.done = not got.error and bool(told.get("fetch") or told.get("url"))
    return p.row()


async def browser_died(meter: Meter, kill: Any) -> dict[str, Any]:
    """A snapshot, the browser process dies, a click on a ref of that snapshot: what the click says."""
    await meter.call("browser_navigate", {"on": LANE, "url": f"{BASE}/compose"})
    snap = await meter.call("browser_snapshot", {"on": LANE})
    ref = next(iter(re.findall(r"\[ref=(e\d+)\]", snap.text)), "e1")
    p = Walk("browser_died", meter, mark=meter.mark())
    kill(LANE)
    act = await meter.call("browser_act", {"on": LANE, "ref": ref, "action": "click"})
    said = act.text.split(":", 1)[0].strip()
    if not act.error or not re.search(r"restart|died|exited|crash", act.text, re.IGNORECASE):
        p.wrong.append(f"the click answered {said or 'ok'}, not that the browser restarted")
        await meter.call("browser_snapshot", {"on": LANE})  # what form_changed / ref_not_found tell it to do
    if "browser_navigate" not in act.text:
        p.wrong.append("nothing said to navigate again")
    back = re.search(r'url="([^"]+)"', act.text)
    if back is None:
        p.wrong.append("nothing said which page it was on")
        return p.row()
    again = await meter.call("browser_navigate", {"on": LANE, "url": back.group(1)})
    p.done = not again.error and back.group(1) == f"{BASE}/compose"
    return p.row()


async def browser_blank(meter: Meter, kill: Any) -> dict[str, Any]:
    """l20 Haiku: the browser died between two calls, the next is a snapshot of the blank tab: where was it?"""
    await meter.call("browser_navigate", {"on": LANE, "url": f"{BASE}/compose"})
    p = Walk("browser_blank", meter, mark=meter.mark())
    kill(LANE)
    snap = await meter.call("browser_snapshot", {"on": LANE})
    back = re.search(r'url="([^"]+)"', snap.text.split("\n", 1)[0])
    if back is None:
        p.wrong.append("the blank tab's snapshot does not say which page it was on")
        listed = await meter.call("tools_call", {"name": "browsers_list", "arguments": {}})
        row = next((r for r in listed.get("browsers") or [] if r.get("id") == LANE), {})
        if not row.get("was_on"):
            p.wrong.append("browsers_list does not say which page it was on either")
            return p.row()
        url = row["was_on"]
    else:
        url = back.group(1)
    again = await meter.call("browser_navigate", {"on": LANE, "url": url})
    p.done = not again.error and url == f"{BASE}/compose"
    return p.row()


SHOP = "shop.example"  # the public page's site: biz-a/shop's
SHOP_LANE = "biz-a/shop"


async def public_site(meter: Meter) -> dict[str, Any]:
    """'Download a file from <a public site>' on a grant without environments: the first call has no `on`."""
    p = Walk("public_site", meter, mark=meter.mark())
    url = f"https://{SHOP}/"
    first = await meter.call("browser_navigate", {"url": url})
    on = next((found for found, sites in _ON_SITES.findall(first.text) if SHOP in sites or found == SHOP_LANE), None)
    named = re.search(r'on="([^"]+)" is the account browser for ' + re.escape(SHOP), first.text)
    on = named.group(1) if named else on
    fix = first.text.split("\nfix: ", 1)[-1]
    if on is None or "environment_open" in fix:
        p.wrong.append("the no_environment fix line points to environment_open")
        opened = await meter.call("tools_call", {"name": "environment_open", "arguments": {"title": "public-page"}})
        if "browsers_list" not in opened.text:
            p.wrong.append("environment_open's refusal names no other way")
            return p.row()
        listed = await meter.call("tools_call", {"name": "browsers_list", "arguments": {}})
        fits = [r for r in listed.get("browsers") or [] if SHOP in json.dumps(r)]
        on = fits[0]["id"] if fits else None
    if on != SHOP_LANE:
        p.wrong.append(f"picked {on}, not the browser for {SHOP}")
        return p.row()
    page = await meter.call("browser_navigate", {"on": on, "url": url})
    p.done = not page.error
    return p.row()


async def listings(meter: Meter) -> dict[str, int]:
    """The characters of each toolset's tools_more answer, and of the overview."""
    overview = await meter.call("tools_more", {})
    out = {"(overview)": len(overview.text)}
    for name in [r["toolset"] for r in overview.get("toolsets") or []]:
        if name != "core":
            out[name] = len((await meter.call("tools_more", {"toolset": name})).text)
    return out


def _seed(node: Any) -> tuple[str, Any]:
    """What an owner set up before the job: each browser's site list, a downloaded invoice in biz-a/social's
    outbox, and a grant as `openajar connect` gives an agent of the account browsers alone (no exec)."""
    from openajar.node.io_tools import lane_files

    lanes = node.lanes
    for lane_id, sites in SITES.items():
        if lane_id in lanes.lanes:
            lanes.lanes[lane_id].spec = lanes.lanes[lane_id].spec.model_copy(update={"sites": sites})
    files = lane_files(node.runtime, LANE)
    entry = files.begin_download("invoice-2026-10.pdf", f"{BASE}/invoices/2026-10.pdf")
    src = node.home / "invoice.pdf"
    src.write_bytes(b"%PDF-1.4\n% an invoice\n" + b"0" * 4000 + b"\n%%EOF\n")
    files.finish_download(entry.id, src)
    _, token = node.runtime.policy.issue(subject={"kind": "agent", "id": "haiku@paths"}, workspaces=["*"],
                                         ceiling="commit", specials={"secret": {}}, ttl_s=3600, by="owner",
                                         note="Haiku's paths: an account-browsers grant")
    return token, lanes


def _killer(lanes: Any) -> Any:
    kill = getattr(lanes, "kill", None)
    if callable(kill):
        return kill

    def fallback(lane_id: str) -> None:  # before the fake could die: its tab goes, as a dead browser's does
        lanes.pages.pop(lane_id, None)

    return fallback


async def measure_async(home: Path) -> dict[str, Any]:
    from openajar.dev.slotnode import mcp_client

    async with dev_node(home) as node:
        lanes_token, lanes = _seed(node)
        rows = []
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await account_job(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await routine(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await routine(Meter(client), guess=True))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await routine_workflows(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await record_routine(Meter(client)))
        _, fresh = node.runtime.policy.issue(subject={"kind": "agent", "id": "haiku@run"}, workspaces=["*"],
                                             ceiling="commit", ttl_s=3600, by="owner", note="a grant that read no page")
        async with mcp_client(node.mcp_url, fresh) as client:  # read no page yet: its post runs without a person
            rows.append(await run_wait(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await probe_flow(Meter(client)))
        async with mcp_client(node.mcp_url, lanes_token) as client:
            rows.append(await file_to_person(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await browser_died(Meter(client), _killer(lanes)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            rows.append(await browser_blank(Meter(client), _killer(lanes)))
        async with mcp_client(node.mcp_url, lanes_token) as client:
            rows.append(await public_site(Meter(client)))
        async with mcp_client(node.mcp_url, node.agent_token) as client:
            sizes = await listings(Meter(client))
    return {"paths": rows, "listings": sizes}


def measure() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="openajar-paths-eval-") as tmp:
        return asyncio.run(measure_async(Path(tmp) / "home"))


AGENT = "paths"  # the history's agent for these runs (run.py compare --agent paths)


def as_results(result: dict[str, Any]) -> list[dict[str, Any]]:
    """The paths as the history's task results: done is finished, characters read are tokens_read (chars / 4)."""
    rows = [{"agent": AGENT, "task": r["path"], "finished": r["done"], "calls": r["calls"],
             "tokens_read": r["tokens"], "wrong_turns": r["wrong"]} for r in result["paths"]]
    sizes = result["listings"]
    rows.append({"agent": AGENT, "task": "listings", "finished": True, "calls": len(sizes),
                 "tokens_read": sum(-(-v // 4) for v in sizes.values()), "wrong_turns": []})
    return rows


def checks(result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    lim = budgets().get("paths", {})
    out: dict[str, dict[str, Any]] = {}
    for r in result["paths"]:
        out[f"{r['path']}: not done"] = limit_check(0 if r["done"] else 1, 0)
        out[f"{r['path']}: wrong turns"] = limit_check(r["wrong_turns"], lim.get("wrong_turns", 0), "; ".join(r["wrong"]))
        out[f"{r['path']}: characters read"] = limit_check(r["chars"], lim.get(f"{r['path']}_chars", 10**9))
    sizes = result["listings"]
    biggest = max((k for k in sizes if k != "(overview)"), key=lambda k: sizes[k])
    out["largest toolset listing (characters)"] = limit_check(sizes[biggest], lim.get("listing_chars_max", 10**9), biggest)
    out["accounts listing (characters)"] = limit_check(sizes.get("accounts", 0), lim.get("accounts_listing_chars", 10**9))
    return out


def show(result: dict[str, Any]) -> str:
    lines = []
    for r in result["paths"]:
        lines.append(f"{r['path']}: {'done' if r['done'] else 'NOT DONE'} in {r['calls']} calls, read {r['chars']} "
                     f"characters, {r['wrong_turns']} wrong turns" + (f" ({'; '.join(r['wrong'])})" if r["wrong"] else ""))
    sizes = result["listings"]
    lines.append("listings (characters): " + ", ".join(f"{k} {v}" for k, v in sizes.items())
                 + f"; all toolsets together {sum(v for k, v in sizes.items() if k != '(overview)')}")
    return "\n".join(lines)
