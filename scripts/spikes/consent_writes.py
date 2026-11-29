#!/usr/bin/env python3
"""SPIKE, NOT PRODUCT CODE. The evidence behind docs/design/rescue.md 13, D7.1 (third parties in the window).

What a consent dialog's dismiss sends, on the live suite's two consent sites (tests/live/sites.py: consentmanager,
onetrust), with a real Camoufox, three times each:

  open     nothing held: every non-GET the click sends, its host, whether it is the site's registrable domain
  third    every non-GET to another registrable domain aborted (the window with third parties held)
  all      every non-GET aborted, the site's own too (the window as it holds any other step)

and after each, whether the dialog closed (its button gone or hidden). Public marketing pages, read only, one visit
each with a pause, as the live suite's rules say (tests/live/README.md).

    uv run python scripts/spikes/consent_writes.py --out consent.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Any

SITES = {  # the button's name in English, or as the site shows it from a German address
    "consentmanager": ("https://www.consentmanager.net/", "button", r"Reject all|Alle ablehnen"),
    "onetrust": ("https://www.onetrust.com/", "button", r"Accept only necessary|Nur das Notwendige akzeptieren"),
}


def _site(host: str) -> str:
    from openajar.vault.domains import registrable_domain

    return registrable_domain(host) or host


async def one(browser: Any, url: str, role: str, name: str, hold: str) -> dict[str, Any]:
    from urllib.parse import urlsplit

    ctx = await browser.new_context()
    page = await ctx.new_page()
    own = _site(urlsplit(url).hostname or "")
    sent: list[dict[str, Any]] = []
    clicked = {"at": False}

    async def route(r: Any) -> None:
        req = r.request
        if req.method in ("GET", "HEAD", "OPTIONS"):
            await r.continue_()
            return
        host = urlsplit(req.url).hostname or ""
        third = _site(host) != own
        aborted = hold == "all" or (hold == "third" and third)
        if clicked["at"]:
            sent.append({"method": req.method, "host": host, "third_party": third, "aborted": aborted,
                         "kind": req.resource_type})
        await (r.abort("blockedbyclient") if aborted else r.continue_())

    await ctx.route("**/*", route)
    out: dict[str, Any] = {"hold": hold}
    try:
        await page.goto(url, wait_until="domcontentloaded", timeout=45_000)
        await page.wait_for_timeout(4000)
        import re

        button = page.get_by_role(role, name=re.compile(name))
        out["shown"] = await button.count() > 0
        if out["shown"]:
            clicked["at"] = True
            await button.first.click(timeout=10_000)
            await page.wait_for_timeout(5000)
            out["closed"] = not await button.first.is_visible()
    except Exception as e:  # noqa: BLE001 - a site that did not load says so in the row
        out["error"] = f"{type(e).__name__}: {str(e)[:200]}"
    out["writes"] = sent
    await ctx.close()
    return out


async def main(out_path: str) -> None:
    from camoufox.async_api import AsyncCamoufox

    rows: dict[str, list[dict[str, Any]]] = {}
    async with AsyncCamoufox(headless=True) as browser:
        for site, (url, role, name) in SITES.items():
            rows[site] = []
            for hold in ("open", "third", "all"):
                rows[site].append(await one(browser, url, role, name, hold))
                await asyncio.sleep(3)
    text = json.dumps(rows, indent=1)
    print(text)
    Path(out_path).write_text(text)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="consent.json")
    asyncio.run(main(ap.parse_args().out))
