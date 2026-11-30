"""Keys for openajar.node.human: a chord's parts, and fast hands' typing (the environment's own app)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

Page = Any  # playwright.async_api.Page

_FAST_KEYS = {"\n": "Enter", "\r": "Enter", "\t": "Tab"}


async def _type_fast(page: Page, text: str, before_key: Callable[[], Awaitable[None]] | None) -> None:
    """Fast hands: each run of text goes in as one text insertion (an input event per run, as Playwright's
    fill), and a newline or a tab between runs is a real Enter or Tab key, as it is when typed by hand."""
    if before_key is not None:
        await before_key()
    run: list[str] = []
    for ch in text:
        key = _FAST_KEYS.get(ch)
        if key is None:
            run.append(ch)
            continue
        if run:
            await page.keyboard.insert_text("".join(run))
            run = []
        await page.keyboard.press(key)
    if run:
        await page.keyboard.insert_text("".join(run))


def _chord(key: str) -> list[str]:
    """A key name's parts, the modifiers first: "Control+v" is Control, v; "Enter" and "+" are themselves."""
    if len(key) <= 1 or "+" not in key:
        return [key]
    if key.endswith("++"):
        return [*key[:-2].split("+"), "+"]
    return key.split("+")
