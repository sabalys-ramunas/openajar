"""The owner's own accounts for the owner tasks (Reddit, the owner's supplier portal): read from a gitignored
owner.toml next to this file (owner.example.toml shows every key). Without it those tasks skip with
"owner account not configured". docs/RESPONSIBLE-USE.md's rules hold here and are not settings: only a
subreddit the owner made and moderates for testing (private or restricted), a throwaway account the owner
owns, comments only there, upvotes only on the test's own posts, never a public community, a handful of
actions per run, slowly (tests/env_eval/agent_tasks/README.md says what to set up).
"""

from __future__ import annotations

import json
import os
import re
import tomllib
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OWNER_TOML = HERE / "owner.toml"
NOT_CONFIGURED = "owner account not configured"
SUBREDDIT = re.compile(r"^[A-Za-z0-9_]{3,21}$")
PACE_S = 20.0                     # between the owner tasks' Reddit runs: slow, a handful of actions


def load(path: Path = OWNER_TOML) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def skip_reason(section: str | None, cfg: dict[str, Any]) -> str | None:
    """None when an owner task can run; else why not, in one line."""
    if not cfg or not section or section not in cfg or "node" not in cfg:
        return NOT_CONFIGURED
    node, part = cfg["node"], cfg[section]
    if not node.get("url") or not os.environ.get(node.get("token_env", "OPENAJAR_OWNER_AGENT_TOKEN")):
        return f"{NOT_CONFIGURED}: [node] needs url, and the agent grant's token in ${node.get('token_env')}"
    if not part.get("lane") or not part.get("vault_entry"):
        return f"{NOT_CONFIGURED}: [{section}] needs lane and vault_entry"
    if section == "reddit":
        sub = str(part.get("subreddit") or "")
        if not SUBREDDIT.match(sub):
            return f"{NOT_CONFIGURED}: [reddit] subreddit is a name like acme_openajar_test"
        if not part.get("owner_moderates") or part.get("visibility") not in ("private", "restricted"):
            return (f"{NOT_CONFIGURED}: [reddit] must say owner_moderates = true and visibility = \"private\" or "
                    "\"restricted\" (docs/RESPONSIBLE-USE.md: only the owner's own test subreddit)")
    if section == "portal" and not str(part.get("url") or "").startswith("https://"):
        return f"{NOT_CONFIGURED}: [portal] needs the portal's https url"
    return None


def fill(text: str, section: str | None, cfg: dict[str, Any]) -> str:
    """A prompt or a lane with the owner's names in ({subreddit}, {lane})."""
    part = cfg.get(section or "", {})
    return text.replace("{subreddit}", str(part.get("subreddit", ""))).replace("{lane}", str(part.get("lane", "")))


def reddit_listing_url(sub: str) -> str:
    """The test subreddit's newest posts as JSON (read through the owner's own signed-in browser)."""
    return f"https://old.reddit.com/r/{sub}/new/.json?limit=25"


def reddit_facts(listing_text: str, comments_text: str | None, *, username: str) -> dict[str, Any]:
    """What the readbacks check, from the JSON Reddit serves: titles of the test's posts, whether the test's
    newest post is upvoted by the account (`likes`), and the account's comments and replies under it."""
    out: dict[str, Any] = {"titles": [], "upvoted": [], "comments": 0, "replies": 0}
    try:
        children = json.loads(listing_text)["data"]["children"]
    except (ValueError, KeyError, TypeError):
        return out
    for child in children:
        d = child.get("data") or {}
        if d.get("author") != username:
            continue
        out["titles"].append(d.get("title"))
        if d.get("likes") is True:
            out["upvoted"].append(d.get("title"))
    if comments_text:
        try:
            tree = json.loads(comments_text)[1]["data"]["children"]
        except (ValueError, KeyError, TypeError, IndexError):
            tree = []
        for c in tree:
            d = c.get("data") or {}
            if d.get("author") == username:
                out["comments"] += 1
            replies = (d.get("replies") or {}).get("data", {}).get("children", []) if isinstance(d.get("replies"), dict) else []
            out["replies"] += sum((r.get("data") or {}).get("author") == username for r in replies)
    return out
