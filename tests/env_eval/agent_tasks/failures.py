"""Each failure's moment in its transcript, for the failure list (docs/EVALS.md, the next builder's input).

    uv run python tests/env_eval/run.py tasks report <out>/results.json --failures <out>/failures-draft.json

For every result that is not done (or done with wrong turns), it reads the session transcripts (Claude Code's
stream-json, one event a line) and names the candidate moments by line: the first tool error, the call a wrong
turn names, the first call after a fault, and the final answer. A first guess at the class comes with each, from
what the line shows; a person reads the line and sets the class (CLASSES) before it goes in the list.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

CLASSES = ("tool description unclear", "error without a usable fix line", "too many tools offered",
           "a result too large", "a missing tool", "a product bug", "the task was unfair")
BIG = 20_000          # characters of one tool result that count as too large to read
EXPLORE = 3           # tools_more calls past the first that are a search through the list


def transcript_calls(path: Path) -> list[dict[str, Any]]:
    """Every tool call in a stream-json transcript with its line: name, input, and its result's line, error
    flag and size."""
    calls: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    if not path.exists():
        return []
    for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        content = (ev.get("message") or {}).get("content") if isinstance(ev.get("message"), dict) else None
        for block in content if isinstance(content, list) else []:
            if block.get("type") == "tool_use":
                calls[block["id"]] = {"line": n, "tool": str(block.get("name", "")).split("__")[-1],
                                      "input": block.get("input")}
                order.append(block["id"])
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in calls:
                text = block.get("content")
                text = "".join(c.get("text", "") for c in text if isinstance(c, dict)) if isinstance(text, list) \
                    else str(text or "")
                calls[block["tool_use_id"]].update(result_line=n, error=bool(block.get("is_error")),
                                                   size=len(text), text=text[:600])
    return [calls[i] for i in order]


def final_line(path: Path) -> tuple[int, str]:
    last = (0, "")
    if path.exists():
        for n, line in enumerate(path.read_text(errors="replace").splitlines(), 1):
            if '"type":"result"' in line.replace(" ", ""):
                with_text = json.loads(line).get("result") or ""
                last = (n, str(with_text)[-400:])
    return last


def guess(r: dict[str, Any], calls: list[dict[str, Any]]) -> tuple[str, str]:
    """(a first guess at the class, why)."""
    if r.get("harness_error"):
        return "the task was unfair", "the harness failed, not the agent: " + "; ".join(r.get("errors") or [])
    errors = [c for c in calls if c.get("error")]
    no_fix = [c for c in errors if "fix:" not in (c.get("text") or "")]
    if no_fix:
        return "error without a usable fix line", f"{no_fix[0]['tool']} failed with no fix line"
    big = [c for c in calls if c.get("size", 0) > BIG]
    if big:
        return "a result too large", f"{big[0]['tool']} returned {big[0]['size']} characters"
    if sum(c["tool"] == "tools_more" for c in calls) > EXPLORE:
        return "too many tools offered", "it searched the toolsets for the tool it needed"
    return "tool description unclear", "read the line and decide"


def draft(results: list[dict[str, Any]], out: Path) -> list[dict[str, Any]]:
    entries = []
    for r in results:
        if r.get("skipped") or (r.get("done") and not r.get("wrong_turns")):
            continue
        where = out / r["model"] / r["task"]
        for transcript in sorted(where.rglob("session*.jsonl")):   # an env task keeps them a level down
            calls = transcript_calls(transcript)
            line, text = final_line(transcript)
            cls, why = guess(r, calls)
            first_error = next((c for c in calls if c.get("error")), None)
            moments = {"first_error": first_error and {k: first_error.get(k) for k in ("line", "tool", "input", "text")},
                       "final_answer": {"line": line, "text": text}}
            entries.append({"task": r["task"], "model": r["model"], "done": r.get("done"),
                            "failed_checks": [c["check"] + ": " + str(c.get("detail")) for c in r.get("checks") or []
                                              if not c["ok"]],
                            "wrong_turns": r.get("wrong_turns") or [], "transcript": str(transcript),
                            "line": (first_error or {}).get("line") or line, "class_guess": cls, "why": why,
                            "moments": moments,
                            "calls": [f"{c['line']}: {c['tool']} {json.dumps(c.get('input'))[:120]}"
                                      + (" ERROR" if c.get("error") else "") for c in calls]})
    return entries


def tool_counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for e in entries:
        for c in e["calls"]:
            name = re.sub(r"^\d+: (\S+).*", r"\1", c)
            out[name] = out.get(name, 0) + 1
    return out
