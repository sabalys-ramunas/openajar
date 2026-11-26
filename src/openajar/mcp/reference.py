"""The tool reference, generated from the same ToolSpecs the MCP server serves.

`openajar tools` prints it and `make tools-doc` writes docs/TOOLS.md; CI checks the file is
current, so the reference cannot drift from the tools agents actually see.
"""

from __future__ import annotations

import enum
import inspect
import types
import typing
from collections.abc import Iterable
from typing import Any

from openajar.core import toolnames
from openajar.core.tools import ToolSpec
from openajar.mcp.registry import tool_description, tool_params
from openajar.mcp.toolsets import (
    CALL_DESCRIPTION,
    CORE,
    OTHER,
    QUERY_PARAM,
    TOOLSETS,
    more_description,
    toolset_of,
)


def type_name(annotation: Any) -> str:
    """A short, readable type: `str`, `int | None`, `list[str]`, `click | type | ...` for enums."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        return type_name(typing.get_args(annotation)[0])
    if origin in (typing.Union, types.UnionType):
        return " | ".join(type_name(a) for a in typing.get_args(annotation))
    if origin is typing.Literal:
        return " | ".join(repr(a) for a in typing.get_args(annotation))
    if origin is not None:
        args = ", ".join(type_name(a) for a in typing.get_args(annotation))
        return f"{getattr(origin, '__name__', str(origin))}[{args}]" if args else getattr(origin, "__name__", "")
    if annotation is type(None):
        return "None"
    if inspect.isclass(annotation) and issubclass(annotation, enum.Enum):
        return " | ".join(str(m.value) for m in annotation)
    return getattr(annotation, "__name__", str(annotation))


def _one_line(text: str) -> str:
    return " ".join(text.split())


def reference_rows(specs: Iterable[ToolSpec]) -> list[dict[str, Any]]:
    rows = []
    for spec in sorted(specs, key=lambda s: s.name):
        rows.append({
            "name": spec.name,
            "toolset": toolset_of(spec),
            "effect": spec.effect.value,
            "tags": list(spec.tags),
            "needs": spec.hidden_without,
            "description": tool_description(spec),
            "params": [{"name": p.name, "type": type_name(p.annotation), "required": p.required,
                        "default": None if p.required else repr(p.default), "description": p.description or ""}
                       for p in tool_params(spec)],
        })
    return rows


def toolsets_markdown(rows: list[dict[str, Any]]) -> list[str]:
    """The toolsets section: what an agent sees by default and how it reaches the rest."""
    members: dict[str, list[str]] = {}
    for r in rows:
        members.setdefault(r["toolset"], []).append(f"`{r['name']}`")
    out = [
        "## Toolsets",
        "",
        f"An agent's tool list starts small: the `{CORE}` toolset (its own computer: open, save, close, the",
        "terminal, files and browser, proof, the pull request, checkpoints) plus two meta tools. The owner's",
        "account browsers are the `accounts` toolset.",
        "Every other tool is in a named toolset and stays reachable:",
        "",
        "- `tools_more(toolset)` returns a toolset's tools with their descriptions and argument schemas, adds",
        "  them to the session's list and sends `notifications/tools/list_changed`. `tools_more()` lists every",
        "  toolset. A tool's name works in place of its toolset's.",
        "- `tools_call(name, arguments)` calls any tool by name, listed or not, for clients that do not re-read",
        "  their list. It is the same call as calling the tool directly.",
        f"- The MCP URL can ask for toolsets per connection: `/mcp?{QUERY_PARAM}=accounts,flows`, or",
        f"  `/mcp?{QUERY_PARAM}=full` for every tool and no meta tools (the list before toolsets).",
        "- `mcp_toolsets` in node.toml sets what a connection that does not ask gets (default `[\"core\"]`;",
        "  `[\"full\"]` keeps the old list for every agent). A controller's combined `/mcp` works the same way,",
        "  with `mcp_toolsets` in controller.toml; its own `nodes_list` is always listed.",
        "- `openajar connect <host> --toolsets accounts,flows` (or `full`, or `default`) puts the choice on the URL it",
        "  registers with Claude Code, and later runs keep it.",
        "",
        "Toolsets change what tools/list shows, never what a caller may do: every call, direct or through",
        "tools_call, goes through the same grant check, argument validation, approvals and redaction, and",
        "tools_more lists only tools the caller's grant can see. Connector operations (`<site>_<op>`) land in",
        "`connectors` and saved flows (`flow_<name>`) in `flows`, also when they are added while the node runs.",
        "",
        "| Toolset | What it holds | Tools |",
        "|---|---|---|",
    ]
    for ts in TOOLSETS:
        tools = members.get(ts.name, [])
        dynamic = {"connectors": ", and every `<site>_<op>`", "flows": ", and every `flow_<name>`"}.get(ts.name, "")
        out.append(f"| `{ts.name}` | {ts.summary} | {', '.join(tools)}{dynamic} |")
    if members.get(OTHER):
        out.append(f"| `{OTHER}` | tools no other toolset holds | {', '.join(members[OTHER])} |")
    out += [
        "",
        "### tools_more",
        "",
        "Meta tool, listed whenever the list is not `full`. Effect: none (it lists tools).",
        "",
        more_description(),
        "",
        "| Argument | Type | Required | Description |",
        "|---|---|---|---|",
        "| `toolset` | `str` | no | A toolset name, or a tool's name to load its toolset. |",
        "",
        "### tools_call",
        "",
        "Meta tool, listed whenever the list is not `full`. Effect: that of the tool it calls.",
        "",
        CALL_DESCRIPTION,
        "",
        "| Argument | Type | Required | Description |",
        "|---|---|---|---|",
        "| `name` | `str` | yes | The tool to call, for example terminal_jobs (terminals toolset). |",
        "| `arguments` | `dict` | no | The tool's arguments, as you would pass them. |",
    ]
    return out


def renamed_markdown() -> list[str]:
    """The names tools had before 2026-11-19, removed in 0.5.0, and what to call instead
    (openajar.core.toolnames). A call by one fails, and its error says the same."""
    out = ["", "## Removed tool names", "",
           "0.4.0 renamed these tools (no tool name says lane any more) and merged three into another, and",
           f"kept the old names callable for one release. They were removed in {toolnames.REMOVED}: a call by an old",
           "tool or argument name fails as an unknown tool or argument, and its error names what to use instead.", "",
           "| Old name | Use instead |", "|---|---|"]
    rows = []
    for old, new in toolnames.RENAMED.items():
        args = [toolnames.old_argument(new, a) for a in toolnames.RENAMED_ARGS.get(new, {})]
        rows.append((new, old, f"[`{new}`](#{new})" + "".join(f" ({a})" for a in args if a)))
    rows += [(new, old, f"[`{call}`](#{new})") for old, (new, call) in toolnames.MERGED.items()]
    for _, old, how in sorted(rows):
        out.append(f"| `{old}` | {how} |")
    kept = [(tool, a, n) for tool, table in sorted(toolnames.RENAMED_ARGS.items())
            if tool not in toolnames.NEW_NAMES for a, (n, _) in table.items()]
    if kept:
        out += ["", "Argument names removed from tools that kept their name (`wait_s` is how long a call waits, "
                "`timeout_s` a command's own limit): "
                + ", ".join(f"[`{tool}`](#{tool})'s `{a}` is `{n}`" for tool, a, n in kept) + "."]
    return out


# When an agent with a shell of its own uses ssh and rsync, and when terminal_exec (openajar.environments.sshaccess,
# docs/ENVIRONMENTS.md "Your own shell or terminal_exec").
SHELL_OR_TOOLS = (
    "",
    "## Your own shell or terminal_exec",
    "",
    "In local mode the holder of an environment also gets `ssh` in environment_open's result: its own shell reaches",
    "the machine as `ssh openajar-<id>`, with scp, rsync and git over it. Both ways are logged.",
    "",
    "- Use ssh and rsync for many files (a whole checkout, a build's output) and for long interactive work in a",
    "  shell. After the first command a session on the entry's shared connection takes about 15 ms.",
    "  `openajar send <url>` and `openajar fetch <url>` move files through environment_upload's and",
    "  environment_download's links in one command an allow rule names.",
    "- Use terminal_exec when you have no shell of your own (a server node gives no `ssh`, nor does a client that",
    "  cannot run commands), for a command whose result you want with its exit code in one answer, and where",
    "  openajar's rules must hold: only the chat holding the `on` handle reaches the machine, and every call is",
    "  checked by policy. terminal_job_start keeps a dev server running past the chat, on the live view and for",
    "  resume. file_read and file_edit check what they change.",
    "- What differs over ssh: each command is in the environment's call log as an `ssh` call (its text, start,",
    "  exit status and the holding chat, read from the machine every 5 s and before a close) and shows in the live",
    "  view's terminal, but not its output. A frozen environment, or one whose agent's grant was revoked, refuses",
    "  every ssh session. Any program running as you on this computer can use the key, so the one-chat rule does",
    "  not hold over ssh, and a session never waits for a person (in an agent's own environment terminal_exec",
    "  does not either).",
)


def reference_markdown(specs: Iterable[ToolSpec]) -> str:
    rows = reference_rows(specs)
    out = [
        "# MCP tools",
        "",
        "Generated from the ToolSpecs by `make tools-doc` (`openajar tools --markdown`). Do not edit by hand.",
        "Every call goes through the node's policy: the effect is the default class a call is checked",
        "against, and a handler may ask for a stricter one (a click that publishes is commit).",
        "",
        *toolsets_markdown(rows),
        *SHELL_OR_TOOLS,
        *renamed_markdown(),
        "",
        "## Every tool",
        "",
        "| Tool | Toolset | Effect | Summary |",
        "|---|---|---|---|",
    ]
    for r in rows:
        summary = _one_line(r["description"]).split(". ")[0].rstrip(".").replace("|", "\\|")
        out.append(f"| [`{r['name']}`](#{r['name']}) | {r['toolset']} | {r['effect']} | {summary} |")
    for r in rows:
        out += ["", f"## {r['name']}", "", f"Toolset: `{r['toolset']}`. Effect: `{r['effect']}`"
                + (f". Needs the `{r['needs']}` service." if r["needs"] else "."), ""]
        out.append(r["description"].strip() or "(no description)")
        if r["params"]:
            out += ["", "| Argument | Type | Required | Description |", "|---|---|---|---|"]
            for p in r["params"]:
                req = "yes" if p["required"] else f"no (default {p['default']})"
                desc = _one_line(p["description"]).replace("|", "\\|")
                out.append(f"| `{p['name']}` | `{p['type'].replace('|', '\\|')}` | {req} | {desc} |")
    return "\n".join(out) + "\n"
