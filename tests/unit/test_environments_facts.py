"""The machine's facts an agent needs before its first command (openajar.environments.facts): parsed from
the probe's lines, and the probe itself on this computer's shell."""

import subprocess

from openajar.environments import facts

SAID = """arch aarch64
uid 0
cores 2
memory_mb 4096
disk_free_mb 24721
tool python Python 3.12.3
tool pip pip 24.0 from /usr/lib/python3/dist-packages/pip (python 3.12)
tool uv uv 0.13.8 (aarch64-unknown-linux-gnu)
tool node v22.23.5
tool npm 10.9.9
tool pnpm corepack
tool go go version go1.22.2 linux/arm64
tool make GNU Make 4.3
tool gcc gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0
"""


def test_the_facts_name_the_machine_and_each_toolchain_with_its_version():
    got = facts.parse(SAID)
    assert got == {"arch": "aarch64", "root": True, "cores": 2, "memory_gb": 4.0, "disk_free_gb": 24.1,
                   "tools": {"python": "3.12.3", "pip": "24.0", "uv": "0.13.8", "node": "22.23.5", "npm": "10.9.9",
                             "pnpm": "corepack", "go": "1.22.2", "make": "4.3", "gcc": "13.3.0"},
                   "missing": ["rust", "cargo", "docker"]}
    assert facts.parse("") is None and facts.parse("nothing here\n") is None


def test_a_user_who_is_not_root_is_told_and_whether_sudo_works():
    got = facts.parse("arch x86_64\nuid 1000\nsudo yes\ncores 8\n")
    assert got["root"] is False and got["sudo"] is True and got["cores"] == 8
    assert got["tools"] == {} and "python" in got["missing"]


def test_the_probe_runs_in_a_plain_shell_and_says_what_it_found():
    """sh, not bash: a machine without bash still answers (pip's top-up does nothing without uv or with pip)."""
    done = subprocess.run(["sh", "-c", facts.PROBE.replace("/etc/pip.conf", "/nonexistent/pip.conf")],
                          capture_output=True, text=True, timeout=120, check=False)
    got = facts.parse(done.stdout)
    assert done.returncode == 0 and got is not None, done.stderr
    assert got["arch"] and got["cores"] >= 1 and set(got["tools"]) | set(got["missing"]) == {
        name for name, _p, _a in facts.TOOLS}
