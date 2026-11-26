"""`openajar send <url> [paths...]` and `openajar fetch <url>`: an environment's upload and download links
(environment_upload, environment_download) as one plain command each, for the agent's own shell.

The links' shell lines (`A="${TMPDIR:-/tmp}/..."; if git rev-parse ...; then ... fi` and a curl) are a
small program, and an agent run without a person to click "allow" (claude -p, a scheduled task, a strict
allowlist) was refused them: no allow rule names a line with an `if` and a `${...}` (finding U7-13).
`openajar send *` and `openajar fetch *` are rules a person can write once (`openajar setup agents`
offers them), so each does all of it:

- send packs to a temp file of its own what the shell line packs (in a git checkout its tracked and new
  files, without what git ignores; in a plain folder all of it but PLAIN_EXCLUDES), or only the paths
  given, sends it with one PUT, and removes the file whatever happens;
- fetch takes the archive into a temp file of its own and unpacks it into the current folder (or --to)
  with tarfile's data filter, which refuses absolute paths, `..`, links out of the folder and device
  files, then removes the file.

Both take only a link of an openajar node on this computer (http on a loopback address, the path of an
environment's upload or download link), so an allow rule for them never sends files anywhere else. The
shell lines stay in the results, for a computer without openajar on its PATH.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

PLAIN_EXCLUDES = ("node_modules", ".env", ".git", ".venv", "__pycache__")  # as environments.uploads packs a folder
LOOPBACK = ("localhost", "127.0.0.1", "::1")
_PATH_RE = re.compile(r"^/view/env/[a-z0-9]{4,40}/(upload|download)$")
TIMEOUT_S = 900.0
BUSY_WAITS_S = (2.0, 4.0, 8.0)  # the node takes two uploads at once; a link stays good while it is busy
CHUNK = 1 << 20


class TransferError(Exception):
    """What went wrong, in words for the person or agent who ran the command."""


@dataclass
class Packed:
    path: Path
    files: int
    bytes: int


def check_link(url: str, kind: str) -> str:
    """The link as given, when it is an environment's `kind` ("upload" or "download") link of a node on this
    computer; else TransferError."""
    parts = urlsplit(url.strip())
    m = _PATH_RE.match(parts.path or "")
    if parts.scheme != "http" or (parts.hostname or "") not in LOOPBACK or m is None or m.group(1) != kind \
            or not parts.query.startswith("t="):
        tool, article, only = (("environment_upload", "an", "sends files nowhere else") if kind == "upload" else
                               ("environment_download", "a", "takes files from nowhere else"))
        raise TransferError(f"that is not {article} {kind} link of openajar on this computer (http://localhost:<port>/"
                            f"view/env/<id>/{kind}?t=...). Ask {tool} for one; this command {only}")
    return url.strip()


# ------------------------------------------------------------------ send
def _in_git(where: Path) -> bool:
    try:
        r = subprocess.run(["git", "rev-parse", "--is-inside-work-tree"], cwd=where, capture_output=True,
                           timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return r.returncode == 0 and r.stdout.strip() == b"true"


def _relative(where: Path, given: str) -> str:
    """A path the person named, relative to the folder, refused when it is outside it."""
    p = Path(given)
    full = (where / p) if not p.is_absolute() else p
    try:
        rel = Path(os.path.normpath(full)).relative_to(where)
    except ValueError:
        raise TransferError(f"{given} is outside this folder ({where}); run send in the folder that holds it") from None
    return rel.as_posix() or "."


def names(where: Path, paths: list[str]) -> list[str]:
    """What send packs, relative to `where`: a git checkout's tracked and new files without what git ignores
    (under `paths` when given), else every file under `paths` (default: the folder) but PLAIN_EXCLUDES."""
    rels = [_relative(where, p) for p in paths] or ["."]
    if _in_git(where):
        r = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z", "--", *rels], cwd=where,
                           capture_output=True, timeout=120, check=False)
        if r.returncode != 0:
            raise TransferError(f"git could not list the files: {r.stderr.decode(errors='replace').strip()[-300:]}")
        found = [n for n in r.stdout.decode(errors="surrogateescape").split("\0") if n]
        return sorted({n for n in found if os.path.lexists(where / n)})  # a deleted file is still listed
    out: set[str] = set()
    for rel in rels:
        top = where / rel
        if top.is_symlink() or top.is_file():
            out.add(PurePosixPath(rel).as_posix())
            continue
        if not top.is_dir():
            raise TransferError(f"there is no {rel} in {where}")
        for root, dirs, files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if d not in PLAIN_EXCLUDES and not os.path.islink(os.path.join(root, d)))
            base = Path(root).relative_to(where)
            out.update((base / f).as_posix() for f in files if f not in PLAIN_EXCLUDES)
            out.update((base / d).as_posix() for d in os.listdir(root)
                       if os.path.islink(os.path.join(root, d)) and os.path.isdir(os.path.join(root, d)))
    return sorted(n.removeprefix("./") for n in out)


def _reset(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    return info


def pack(where: Path, paths: list[str]) -> Packed:
    """A .tar.gz of names(where, paths) in a temp file of its own (the caller removes it)."""
    found = names(where, paths)
    if not found:
        raise TransferError(f"there is nothing to send in {where}" + (f" under {' '.join(paths)}" if paths else ""))
    fd, tmp = tempfile.mkstemp(prefix="openajar-send-", suffix=".tgz")
    os.close(fd)
    path = Path(tmp)
    try:
        with tarfile.open(path, "w:gz") as tar:
            for name in found:
                tar.add(where / name, arcname=name, recursive=False, filter=_reset)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return Packed(path, len(found), path.stat().st_size)


def _error_of(e: urllib.error.HTTPError) -> tuple[str, str]:
    try:
        body = json.loads(e.read().decode(errors="replace") or "{}")
        err = body.get("error") or {}
        return str(err.get("code") or e.code), str(err.get("message") or e.reason)
    except (ValueError, OSError, AttributeError):
        return str(e.code), str(e.reason)


def send(url: str, paths: list[str], *, where: Path | None = None, sleep: Callable[[float], None] = time.sleep,
         ) -> dict:
    """Pack, send with one PUT, and remove the archive. The node's answer (dest, files, bytes, next)."""
    url = check_link(url, "upload")
    where = (where or Path.cwd()).resolve()
    packed = pack(where, paths)
    try:
        for wait in (*BUSY_WAITS_S, None):
            with packed.path.open("rb") as body:
                req = urllib.request.Request(url, data=body, method="PUT", headers={
                    "Content-Length": str(packed.bytes), "Content-Type": "application/gzip"})
                try:
                    with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
                        return json.loads(resp.read().decode() or "{}")
                except urllib.error.HTTPError as e:
                    code, message = _error_of(e)
                    if code == "busy" and wait is not None:
                        sleep(wait)
                        continue
                    raise TransferError(f"{code}: {message}") from None
                except (urllib.error.URLError, OSError) as e:
                    raise TransferError(f"could not reach openajar at {urlsplit(url).netloc}: "
                                        f"{getattr(e, 'reason', e)}") from None
        raise TransferError("busy: the node was busy with other uploads; run send again")
    finally:
        with contextlib.suppress(OSError):
            packed.path.unlink()


# ------------------------------------------------------------------ fetch
def fetch(url: str, *, to: Path | None = None) -> dict:
    """Take the archive into a temp file, unpack it into `to` (default: here) with the data filter, remove it."""
    url = check_link(url, "download")
    dest = (to or Path.cwd()).resolve()
    if not dest.is_dir():
        raise TransferError(f"{dest} is not a folder")
    fd, tmp = tempfile.mkstemp(prefix="openajar-fetch-", suffix=".tgz")
    path, out = Path(tmp), os.fdopen(fd, "wb")
    try:
        size = 0
        try:
            with urllib.request.urlopen(url, timeout=TIMEOUT_S) as resp, out:
                while chunk := resp.read(CHUNK):
                    out.write(chunk)
                    size += len(chunk)
        except urllib.error.HTTPError as e:
            code, message = _error_of(e)
            raise TransferError(f"{code}: {message}") from None
        except (urllib.error.URLError, OSError) as e:
            raise TransferError(f"could not reach openajar at {urlsplit(url).netloc}: {getattr(e, 'reason', e)}") \
                from None
        try:
            with tarfile.open(path, "r:*") as tar:
                members = tar.getmembers()
                tar.extractall(dest, members=members, filter="data")
        except (tarfile.TarError, OSError) as e:
            raise TransferError(f"the archive did not unpack into {dest}: {e}") from None
        files = sum(1 for m in members if m.isfile())
        return {"into": str(dest), "files": files, "bytes": size,
                "paths": [m.name for m in members if m.isfile()][:10]}
    finally:
        out.close()
        with contextlib.suppress(OSError):
            path.unlink()
