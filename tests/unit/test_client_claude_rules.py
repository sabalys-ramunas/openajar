"""Claude Code allow rules for an agent's own ssh, send and fetch (openajar.client.claude_rules): added to each
profile's settings.json with nothing else changed; a file that does not parse, or a link, handled with care."""

from __future__ import annotations

import json

import pytest

from openajar.client import claude_rules
from openajar.client.claude import Profile


def test_rules_name_the_alias_both_ways_and_the_two_commands(tmp_path):
    got = claude_rules.rules(tmp_path / "oa")
    assert got == ["Bash(ssh openajar-*)", f"Bash(ssh -F {tmp_path}/oa/ssh/config openajar-*)",
                   "Bash(openajar send *)", "Bash(openajar fetch *)"]
    assert not any("rsync" in r or "scp" in r for r in got)  # both can run a local command: they keep asking


def test_a_settings_file_that_does_not_parse_is_left_alone(tmp_path):
    p = Profile(tmp_path)
    path = claude_rules.settings_path(p)
    path.parent.mkdir()
    path.write_text("{ not json")
    assert claude_rules.missing(p, ["Bash(x)"]) == []
    with pytest.raises(OSError, match="left as it is"):
        claude_rules.add(p, ["Bash(x)"])
    assert path.read_text() == "{ not json"


def test_a_linked_settings_file_stays_a_link_and_keeps_its_mode(tmp_path):
    real = tmp_path / "dotfiles" / "settings.json"
    real.parent.mkdir()
    real.write_text(json.dumps({"permissions": {"allow": ["Bash(ls *)"]}}))
    real.chmod(0o644)
    p = Profile(tmp_path)
    claude_rules.settings_path(p).parent.mkdir()
    claude_rules.settings_path(p).symlink_to(real)
    assert claude_rules.add(p, ["Bash(ls *)", "Bash(y)"]) == ["Bash(y)"]
    assert claude_rules.settings_path(p).is_symlink()
    assert json.loads(real.read_text())["permissions"]["allow"] == ["Bash(ls *)", "Bash(y)"]
    assert real.stat().st_mode & 0o777 == 0o644
    assert claude_rules.add(p, ["Bash(y)"]) == []
