"""The question `openajar vm setup` and `openajar environments setup` ask before a warm machine may bill
(openajar.environments.warmpool). `openajar environments warm` (prepared_cli) shows the pool and what it booked.

The question is asked once, only where machines bill by the hour (Hetzner, DigitalOcean, Morph), only in a
terminal (`openajar setup` asks it in its limits step), and only when the owner has not answered it (warm_paid) or set a count of their own (warm). Its words
say what one warm machine costs an hour and at most a day, and the daily cap. A yes writes warm_paid = true in
environments.toml; a no writes nothing, so the next setup asks again. --warm / --no-warm answer it without a
terminal (--no-warm writes warm = 0).
"""

from __future__ import annotations

import asyncio
import math
import sys
from pathlib import Path
from typing import Any

import typer

DAY_MINUTES = 24 * 60


def day_eur(price: float, minutes: int) -> float:
    """What one warm machine books in a day when no open takes it: a new one every `minutes`, each its
    started hours."""
    return round(math.ceil(DAY_MINUTES / minutes) * math.ceil(minutes / 60) * price, 2)


def question(price: float, minutes: int, cap: float | None) -> str:
    """The words of the question (docs/ENVIRONMENTS.md quotes them)."""
    words = (f"Keep one machine warm, so an agent's next open takes seconds instead of about a minute? It bills while "
             f"it waits: EUR {price:.4f} an hour, about EUR {day_eur(price, minutes):.2f} a day if no agent takes it.")
    if cap is not None:
        words += f" openajar books at most EUR {cap:.2f} a day for warm machines (warm_daily_eur in environments.toml)."
    return words + " A warm machine counts against your limits. Keep one warm?"


def _plan_price(home: Path) -> float | None:
    """What one warm machine costs an hour here, None when no machine can be planned (no provider yet)."""
    from openajar.core.runtime import Runtime
    from openajar.environments.manager import EnvironmentManager
    from openajar.vms.manager import VmManager

    rt = Runtime()
    vms = VmManager(home, runtime=rt)
    rt.register("vms", vms)
    mgr = EnvironmentManager(home, runtime=rt)

    async def ask() -> Any:
        try:
            return (await mgr._pool_plan()).get("price_hourly_eur")
        finally:
            await vms.shutdown()

    try:
        price = asyncio.run(ask())
    except Exception:  # noqa: BLE001 - the setup says what is missing; this question waits for a working provider
        return None
    return float(price) if price is not None else None


def offer(home: Path, *, answer: bool | None, echo: Any = typer.echo, ask: Any = None,
          interactive: bool | None = None) -> None:
    """At the end of a setup: say how the warm pool stands, and ask the owner once where it bills.
    `interactive`: whether a person can answer here (default: stdin is a terminal)."""
    from openajar.environments.models import load_settings, update_settings

    s = load_settings(home)
    if answer is False:
        update_settings(home, {"warm": 0})
        echo("Warm pool: off (warm = 0 in environments.toml). Opens rent a machine when they need one.")
        return
    if s.warm is not None:
        echo(f"Warm pool: warm = {s.warm} in environments.toml.")
        return
    price = _plan_price(home)
    if price is None:
        return
    if price <= 0:
        echo("Warm pool: one machine is kept warm for the next open (machines cost nothing here).")
        return
    if s.warm_paid:
        echo(f"Warm pool: one machine kept warm, as you said yes (EUR {price:.4f} an hour, at most EUR "
             f"{s.warm_daily_eur or 0:.2f} a day). `openajar environments setup --no-warm` turns it off.")
        return
    if answer is None:
        if not (sys.stdin.isatty() if interactive is None else interactive):
            echo("Warm pool: off until you say yes (`openajar environments setup --warm`). "
                 + question(price, s.warm_minutes, s.warm_daily_eur).removesuffix(" Keep one warm?"))
            return
        answer = (ask or (lambda text: typer.confirm(text, default=False)))(
            question(price, s.warm_minutes, s.warm_daily_eur))
    if answer:
        update_settings(home, {"warm_paid": True})
        echo("Warm pool: on, one machine (warm_paid = true in environments.toml). `openajar environments warm` shows "
             "it and what it booked today; agentosd picks it up within a few minutes.")
    else:
        echo("Warm pool: off. `openajar environments setup --warm` turns it on later.")
