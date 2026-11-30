"""What an agent needs to know about its machine before the first command: its architecture, whether it
is root, its cores, memory and free disk, and which toolchains are there with their versions.

Their absence cost runs time (U1-04: 104 s lost finding the core count and the architecture; U7-12: three
of three data runs met a missing pip). The bring-up runs PROBE once, beside its other early steps, so it
adds no time to the open, and keeps the answer in the machine's record (`Machine.facts`), which
environment_open returns. One command, at most a few seconds: each tool's version has its own timeout,
and a tool that is not there is listed as missing.
"""

from __future__ import annotations

import re

PROBE_S = 90.0  # the pip top-up's 60 s at most, then the facts

# (the name the agent reads, the program, its version argument)
TOOLS = (("python", "python3", "--version"), ("pip", "pip", "--version"), ("uv", "uv", "--version"),
         ("node", "node", "--version"), ("npm", "npm", "--version"), ("pnpm", "pnpm", "--version"),
         ("go", "go", "version"), ("rust", "rustc", "--version"), ("cargo", "cargo", "--version"),
         ("docker", "docker", "--version"), ("make", "make", "--version"), ("gcc", "gcc", "--version"))

# a machine from an image made before setup.sh had python3-pip (a `dev` snapshot, an older docker image) has no
# pip: a real one from PyPI through uv, best effort, before the facts are read (U7-12: three of three data runs
# met "pip: command not found"). pip installs as setup.sh lets it (/etc/pip.conf), on a machine that is the
# agent's own and thrown away.
PIP_TOP_UP = """if ! command -v pip >/dev/null 2>&1 && command -v uv >/dev/null 2>&1; then
  timeout 60 uv pip install --system --break-system-packages --quiet pip >/dev/null 2>&1 || true
fi
[ -f /etc/pip.conf ] || printf '[global]\\nbreak-system-packages = true\\n' > /etc/pip.conf 2>/dev/null || true
"""

# cores and memory as a container sees them too (the docker provider and your own machine limit them with
# cgroups, which nproc and /proc/meminfo do not show); free disk where the repository goes
PROBE = PIP_TOP_UP + """set -u
export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
echo "arch $(uname -m)"
echo "uid $(id -u)"
if [ "$(id -u)" != 0 ] && sudo -n true 2>/dev/null; then echo "sudo yes"; fi
cores=$(nproc 2>/dev/null || getconf _NPROCESSORS_ONLN 2>/dev/null || echo 0)
if read -r q p < /sys/fs/cgroup/cpu.max 2>/dev/null && [ "$q" != max ] && [ "$p" -gt 0 ]; then
  c=$(( (q + p - 1) / p )); [ "$c" -lt "$cores" ] && cores=$c
fi
echo "cores $cores"
mem=$(awk '/^MemTotal:/ { printf "%d", $2 / 1024 }' /proc/meminfo 2>/dev/null)
if read -r m < /sys/fs/cgroup/memory.max 2>/dev/null && [ "$m" != max ]; then
  c=$(( m / 1048576 )); [ "$c" -lt "${mem:-0}" ] && mem=$c
fi
echo "memory_mb ${mem:-0}"
echo "disk_free_mb $( { df -Pm /work 2>/dev/null || df -Pm /; } | awk 'NR == 2 { print $4 }')"
t() {
  w=$(command -v "$2" 2>/dev/null) || return 0
  case "$(readlink -f "$w")" in  # a corepack shim downloads its tool on the first call: not here
    *corepack*) printf 'tool %s corepack\\n' "$1"; return 0 ;;
  esac
  printf 'tool %s %s\\n' "$1" "$(timeout 5 "$2" $3 2>&1 | head -n 1)"
}
""" + "".join(f"t {name} {prog} {arg}\n" for name, prog, arg in TOOLS) + "true\n"

VERSION_RE = re.compile(r"(\d+\.\d+(?:\.\d+)?)")


def parse(stdout: str) -> dict | None:
    """PROBE's lines as the machine's facts: {arch, root, cores, memory_gb, disk_free_gb, tools: {name:
    version}, missing: [names]} (sudo: true for a user who may use it). None when it said nothing."""
    got: dict = {}
    tools: dict[str, str] = {}
    for line in (stdout or "").splitlines():
        key, _, value = line.strip().partition(" ")
        value = value.strip()
        if key == "tool":
            name, _, said = value.partition(" ")
            m = VERSION_RE.search(said)
            if said == "corepack":
                tools[name] = "corepack"  # Node's corepack fetches it on the first use
            elif m:
                tools[name] = m.group(1)
            elif name:
                tools[name] = ""  # there, and said no version: listed, never as missing
        elif key in ("arch",):
            got["arch"] = value
        elif key == "uid" and value.isdigit():
            got["root"] = value == "0"
        elif key == "sudo":
            got["sudo"] = True
        elif key == "cores" and value.isdigit():
            got["cores"] = int(value)
        elif key == "memory_mb" and value.isdigit():
            got["memory_gb"] = round(int(value) / 1024, 1)
        elif key == "disk_free_mb" and value.isdigit():
            got["disk_free_gb"] = round(int(value) / 1024, 1)
    if not got:
        return None
    got["tools"] = {name: tools[name] for name, _p, _a in TOOLS if name in tools}
    got["missing"] = [name for name, _p, _a in TOOLS if name not in tools]
    return got
