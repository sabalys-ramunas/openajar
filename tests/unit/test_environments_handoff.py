"""The next chat continues on the same machine once the holder has really ended (U6-03, U7-15): its MCP
session ended, its bridge exited, or it said keep_open=true. Two live chats are still refused, and any chat of
the family reads a held machine's jobs and files without taking it (read_only)."""

from __future__ import annotations

import pytest
from test_environments import TITLE, node, opened  # noqa: F401  (node is a fixture)

from openajar.environments.picking import is_let_go
from openajar.policy.wrap import ToolCallError

NONE = None  # a client that sends no MCP session id (the 2026-07-28 protocol, stdio)


async def test_an_ended_session_lets_go_and_the_next_chat_gets_the_machine_at_once(node):  # noqa: F811
    mgr = node["mgr"]
    a = await opened(node, session="chat-1")
    assert mgr.session_ended("chat-1") == [a["id"]]
    assert is_let_go(mgr.get(a["id"])) and mgr.session_ended("chat-1") == []
    b = await node["call"]("environment_open", title=TITLE, session="chat-2")  # no take_over, no wait
    assert b["id"] == a["id"] and b["opened"] == "attached"
    with pytest.raises(ToolCallError, match="^no_environment") as err:
        await node["call"]("terminal_exec", on=a["on"], cmd="ls", session="chat-1")
    assert "after this chat let it go" in str(err.value)


async def test_two_live_chats_are_still_refused_and_the_words_say_take_over_first(node):  # noqa: F811
    mgr = node["mgr"]
    a = await opened(node, session=NONE)
    with pytest.raises(ToolCallError, match="^environment_in_use") as err:
        await node["call"]("environment_open", title=TITLE, session=NONE)
    words = str(err.value).split("\n", 1)[0]
    assert words.index("take_over=true") < words.index("read_only=true") < words.index(f'title="{TITLE} 2"')
    assert "at once when that chat lets it go" in words and "without this work" in words and len(words) < 520
    assert "—" not in words
    assert mgr.get(a["id"]).lease and not is_let_go(mgr.get(a["id"]))


async def test_read_only_reads_jobs_and_files_and_nothing_else(node):  # noqa: F811
    mgr = node["mgr"]
    a = await opened(node, session=NONE)
    held = mgr.get(a["id"]).last_call_at
    r = await node["call"]("environment_open", title=TITLE, read_only=True, session=NONE)
    assert r["read_only"] is True and r["id"] == a["id"] and r["on"] != a["on"] and "terminal_job_read" in r["next"]
    jobs = await node["call"]("terminal_jobs", on=r["on"], session=NONE)
    assert isinstance(jobs, (dict, list))
    seen = await node["call"]("environment", on=r["on"], session=NONE)
    assert seen["read_only"] is True and "links" not in seen and "ssh" not in seen
    for tool, kw in (("terminal_exec", {"cmd": "rm -rf /work"}), ("terminal_job_start", {"cmd": "sleep 9"}),
                     ("environment_close", {}), ("environment_save", {})):
        with pytest.raises(ToolCallError, match="^environment_in_use") as err:
            await node["call"](tool, on=r["on"], session=NONE, **kw)
        assert "reads environment" in str(err.value) and "take_over=true" in str(err.value)
    env = mgr.get(a["id"])
    assert env.open and env.last_call_at == held  # a reader's calls are not the holder's use
    ok = await node["call"]("terminal_exec", on=a["on"], cmd="echo still mine", session=NONE)  # the holder keeps it
    assert ok["exit_code"] == 0
    with pytest.raises(ToolCallError, match="^no_environment"):
        await node["call"]("environment_open", title="Nothing open", read_only=True, session=NONE)
