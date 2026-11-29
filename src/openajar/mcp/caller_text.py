"""The MCP server's instructions as one caller's grant sees them (ToolServer.tailor_instructions): the node's
instructions, tailored by what the grant may load (openajar.node.tools.recipes.for_caller), served at each
client's initialize and on the newer handshake's server/discover, as the controller serves its own
(openajar.controller.mcp)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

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
