"""The MCP server's instructions as one caller's grant sees them (ToolServer.tailor_instructions): the node's
instructions, tailored by what the grant may load (openajar.node.tools.recipes.for_caller), served at each
client's initialize and on the newer handshake's server/discover, as the controller serves its own
(openajar.controller.mcp); and what a caller hears when a tool this node serves is not open to its grant
(ToolServer.call_tool)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from openajar.core.tools import ToolSpec
from openajar.mcp import toolsets as ts

log = logging.getLogger("openajar.mcp")

# the instructions, the toolsets a caller has tools in and the tools it may use -> what that caller is told
Tailor = Callable[[str, frozenset[str], frozenset[str]], str]


def serve_tailored(server: Any) -> None:
    """Have `server` (a ToolServer with a tailor) answer initialize and server/discover with tailored(server)."""
    from mcp import types as mcp_types

    lowlevel = server._lowlevel_server
    base_options = lowlevel.create_initialization_options

    def init_options(*args: Any, **kwargs: Any) -> Any:
        return base_options(*args, **kwargs).model_copy(update={"instructions": tailored(server)})

    lowlevel.create_initialization_options = init_options
    base_discover = lowlevel._handle_discover

    async def discover(ctx: Any, params: Any) -> Any:
        result = await base_discover(ctx, params)
        return result.model_copy(update={"instructions": tailored(server)})

    lowlevel.add_request_handler("server/discover", mcp_types.RequestParams, discover)


def tailored(server: Any) -> str | None:
    """The instructions for the current request's grant: from the toolsets it has tools in and the tool names
    (all of them when the server has no filter or no tailor; the plain ones when tailoring fails)."""
    base, tailor = server.instructions, server.tailor
    specs = server.visible_specs() if tailor is not None and base else None
    if specs is None or tailor is None or base is None:
        return base
    try:
        return tailor(base, frozenset(ts.toolset_of(s) for s in specs.values()), frozenset(specs))
    except Exception:  # the plain instructions are never worse than none
        log.exception("could not tailor the instructions to the caller")
        return base


# A terminal or file tool on a grant without exec: an agent of the account browsers alone (the task suite's l02
# asked for "the invoices into a folder"). Its files are the browser's downloads, not a grant away.
MACHINE_FILES_HINT = ("{name} works on the files of an environment (your own cloud computer), and this grant has "
                      "none. A file an account browser downloaded is in that browser's outbox: browser_files(on) "
                      "lists it, and browser_file_get(on, file_id) gives it with `fetch`, the command the person runs "
                      "to copy it to their computer (both in the browser toolset)")
MACHINE_FILES_FIX = ("fix: For a browser's download, call browser_files and browser_file_get (tools_call works) and give "
                     "the person its fetch command. A job on a site the owner uses goes in its account browser "
                     "(browsers_list). For work on a machine of your own, tell the human what the message says.")


# environment_open on a grant of the account browsers alone (the task suite's p01 to p06): a page on a site is
# their job, so the refusal points there rather than at a dead end
ACCOUNT_BROWSERS_FIX = ("fix: For a page on a site, use an account browser the human made: browsers_list (in the "
                        "accounts toolset) names them with their sites; pass the one for the site as `on` on the browser "
                        "tools. For a machine of your own, tell the human what the message says.")


def is_environment_tool(spec: ToolSpec) -> bool:
    """A tool that opens or keeps an environment (the environments special: grant_hint says so)."""
    return spec.name.startswith("environment")


def is_machine_tool(spec: ToolSpec) -> bool:
    """A tool that runs on an environment's machine (a command, its files)."""
    return getattr(spec.effect, "value", None) == "exec" and "terminal" in getattr(spec, "tags", ())
