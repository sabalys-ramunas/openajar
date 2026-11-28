"""Every tool call the live suite makes, measured from the tool results themselves, and the rule
that nothing in the suite takes a screenshot.

A Meter wraps an MCP client session. Each call is kept with the role it played (author, runner,
rescuer, question, owner), the characters of what came back and an estimate of its tokens (one
token per 4 characters, rounded up: the same rough rule for every row, so rows compare). A call to
a screenshot tool, by name or through tools_call, or any result that carries an image, raises
ScreenshotTaken before or right after the call: the test that made it fails.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

SCREENSHOT_TOOLS = frozenset({"browser_screenshot", "screen_snapshot", "screen_screenshot"})
CHARS_PER_TOKEN = 4

# A screenshot is never taken. Its cost is given next to the text tools' answers as an estimate:
# an image costs about width x height / 750 tokens, and a viewport of this size is what a lane shows.
VIEWPORT = (1280, 800)


def tokens(chars: int) -> int:
    return math.ceil(chars / CHARS_PER_TOKEN) if chars > 0 else 0


def screenshot_tokens(width: int = VIEWPORT[0], height: int = VIEWPORT[1]) -> int:
    return math.ceil(width * height / 750)


class ScreenshotTaken(AssertionError):
    """The suite (or the rescuer) asked for a picture of the page. Debugging and rescue must not need one."""


@dataclass
class Call:
    tool: str
    role: str
    chars: int
    seconds: float
    error: bool

    @property
    def tokens(self) -> int:
        return tokens(self.chars)


@dataclass
class Result:
    text: str
    error: bool
    data: Any = None

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default) if isinstance(self.data, dict) else default


def parse(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def called_tool(tool: str, args: dict[str, Any]) -> str:
    """The tool a call really runs: tools_call names another one."""
    if tool == "tools_call":
        return str(args.get("name") or "")
    return tool


@dataclass
class Meter:
    client: Any
    clock: Callable[[], float] = time.monotonic
    calls: list[Call] = field(default_factory=list)

    async def call(self, tool: str, args: dict[str, Any] | None = None, *, role: str = "author") -> Result:
        args = dict(args or {})
        real = called_tool(tool, args)
        if real in SCREENSHOT_TOOLS:
            raise ScreenshotTaken(f"{real} was called (role {role}): nothing in this suite may take a screenshot")
        t0 = self.clock()
        result = await self.client.call_tool(tool, args)
        seconds = self.clock() - t0
        content = list(getattr(result, "content", []) or [])
        if any(getattr(c, "type", "") == "image" for c in content):
            raise ScreenshotTaken(f"{real} returned an image (role {role}): nothing in this suite may read one")
        text = "\n".join(getattr(c, "text", "") for c in content if getattr(c, "type", "") == "text")
        error = bool(getattr(result, "is_error", False))
        self.calls.append(Call(real, role, len(text), round(seconds, 3), error))
        return Result(text, error, parse(text))

    def mark(self) -> int:
        return len(self.calls)

    def since(self, mark: int, role: str | None = None) -> list[Call]:
        return [c for c in self.calls[mark:] if role is None or c.role == role]

    def totals(self, mark: int = 0, role: str | None = None) -> dict[str, int]:
        calls = self.since(mark, role)
        chars = sum(c.chars for c in calls)
        return {"calls": len(calls), "chars": chars, "tokens": tokens(chars),
                "screenshots": sum(1 for c in calls if c.tool in SCREENSHOT_TOOLS)}
