"""A save of a repository with links in it, and a pack that a file leaving mid-way does not fail (field report
2026-11-29: an environment holding the openajar repository failed every autosave, first on its own relative link
tests/fixtures/site/fingerprint.html -> ../../../src/openajar/stealth/stealth_probe.html, read as "a link that
leaves its folder", then with only tar's "Exiting with failure status due to previous errors").

A link that ends inside the saved folders is saved as the link it is and comes back as one; a link that ends
outside them refuses the save, naming the link, where it points and the fix. On the fake disk cloud of
test_environments_saves (real git, the real save scripts)."""

from __future__ import annotations

import io
import os
import tarfile
import tempfile
from pathlib import Path

import pytest
from test_environments_saves import TITLE, disk, git, node, opened  # noqa: F401 - node is the fixture

from openajar.environments.errors import SaveFailed
from openajar.environments.saves import SaveCorrupt, check_files_tar, open_payload, resolve_in


def _files_only(node) -> None:  # noqa: F811
    mgr = node["mgr"]
    mgr.settings = mgr.settings.model_copy(update={"snapshots": False})


async def _members(mgr, save_id: str) -> dict[str, tarfile.TarInfo]:
    m, path = mgr.saves().find(save_id)
    key = await mgr._saves_key(create=False) if m.encrypted else None
    with tempfile.TemporaryDirectory() as t:
        files = open_payload(m, path, Path(t), key)
        with tarfile.open(files["files.tgz"]) as tf:
            return {i.name.removeprefix("./"): i for i in tf.getmembers()}


def _repo_link(work: Path) -> None:
    """The openajar repository's own shape: a fixture that is a relative link to a file three folders up (not
    committed, so the file part holds it), and a link next to it to that link."""
    (work / "src" / "stealth").mkdir(parents=True)
    (work / "src" / "stealth" / "probe.html").write_text("<p>probe</p>\n")
    git(work, "add", "src")
    git(work, "commit", "-qm", "the probe")
    (work / "tests" / "fixtures" / "site").mkdir(parents=True)
    os.symlink("../../../src/stealth/probe.html", work / "tests" / "fixtures" / "site" / "fingerprint.html")
    os.symlink("fingerprint.html", work / "tests" / "fixtures" / "site" / "local.html")


async def test_a_link_inside_the_repository_is_saved_as_a_link_and_comes_back_as_one(node):  # noqa: F811
    _files_only(node)
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    work = disk(node, out["id"]) / "work" / "shop"
    _repo_link(work)
    (work / "src" / "stealth" / "probe.html").write_text("<p>probe, edited</p>\n")
    closed = await node["call"]("environment_close")
    assert closed["saved"]["save_id"], closed
    got = await _members(mgr, closed["saved"]["save_id"])
    link = got["work/shop/tests/fixtures/site/fingerprint.html"]
    assert link.issym() and link.linkname == "../../../src/stealth/probe.html"
    assert got["work/shop/tests/fixtures/site/local.html"].issym()
    again = await node["call"]("environment_open", title=TITLE, session="chat-2")
    assert again["resumed"]["from"] == "files", again["resumed"]
    w = disk(node, again["id"]) / "work" / "shop" / "tests" / "fixtures" / "site"
    assert (w / "local.html").is_symlink() and os.readlink(w / "local.html") == "fingerprint.html"
    assert (w / "fingerprint.html").is_symlink()
    assert os.readlink(w / "fingerprint.html") == "../../../src/stealth/probe.html"
    assert (w / "local.html").read_text() == "<p>probe, edited</p>\n"


async def test_a_link_that_leaves_the_saved_folders_refuses_the_save_naming_it_and_the_fix(node):  # noqa: F811
    _files_only(node)
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    work = disk(node, out["id"]) / "work" / "shop"
    os.symlink("../../../etc/hostname", work / "host.txt")
    with pytest.raises(SaveFailed) as e:
        await mgr.save_env(mgr.get(out["id"]), kind="autosave", snapshot=False)
    msg = e.value.message
    assert "/work/shop/host.txt -> ../../../etc/hostname" in msg, msg
    assert "rm /work/shop/host.txt" in msg and "cp --remove-destination" in msg, msg
    assert "—" not in msg


def _tar(entries: list[tuple[str, str | None]]) -> Path:
    """A file part with these members: (name, link target), None for a plain file."""
    fd, name = tempfile.mkstemp(suffix=".tgz")
    os.close(fd)
    with tarfile.open(name, "w:gz") as tf:
        for member, target in entries:
            info = tarfile.TarInfo(member)
            if target is None:
                info.size = 1
                tf.addfile(info, io.BytesIO(b"x"))
            else:
                info.type, info.linkname = tarfile.SYMTYPE, target
                tf.addfile(info)
    return Path(name)


@pytest.mark.parametrize(("entries", "ok"), [
    ([("work/a/b/c.html", "../../x/y.html")], True),               # relative, inside work
    ([("work/a/c.html", "/work/x/y.html")], True),                 # absolute, inside work
    ([("work/a/c.html", "../../../etc/passwd")], False),           # climbs out of work
    ([("work/a/c.html", "/etc/passwd")], False),                   # absolute, outside
    ([("work/a/up", ".."), ("work/a/c", "up/..")], False),          # inside lexically, out through another link
    ([("work/a/l1", "l2"), ("work/a/l2", "l1")], False),            # a loop
    ([("work/a/c.html", "../../root/.claude/x")], True),            # into a kept folder
    ([("work/a/c.html", "../../root/other")], False),               # next to a kept folder, not in it
])
def test_a_link_is_judged_by_where_it_ends_on_the_machine(entries, ok):
    path = _tar(entries)
    try:
        if ok:
            assert check_files_tar(path, ["work", "root/.claude"]) == len(entries)
        else:
            with pytest.raises(SaveCorrupt, match="a link that leaves the saved folders"):
                check_files_tar(path, ["work", "root/.claude"])
    finally:
        path.unlink()


def test_resolve_follows_the_archives_own_links():
    links = {"work/a/up": "..", "work/b": "/work/a"}
    assert resolve_in("work/b/up/c", links) == "work/c"
    assert resolve_in("work/a/up/../..", links) is None


# ------------------------------------------------------------------ the pack on the machine


def _fake_tar(bin_dir: Path, body: str) -> None:
    tar = bin_dir / "tar"
    tar.write_text("#!/bin/sh\n" + body)
    tar.chmod(0o755)


async def test_a_file_that_goes_while_the_files_are_packed_does_not_fail_the_save(node):  # noqa: F811
    """GNU tar fails (2) on a listed file that is gone by the time it reads it: a test run's temp file. The save
    packs again without it."""
    _files_only(node)
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    work = disk(node, out["id"]) / "work" / "shop"
    (work / "notes.md").write_text("kept\n")
    (work / "tmp.log").write_text("gone soon\n")
    state = node["machines"].tmp / "tar.calls"
    _fake_tar(node["machines"].tmp / "bin", (
        f'if [ ! -e "{state}" ]; then : > "{state}"; rm -f "{work}/tmp.log"\n'
        '  echo "tar: work/shop/tmp.log: Cannot stat: No such file or directory" >&2\n'
        '  echo "tar: Exiting with failure status due to previous errors" >&2; exit 2; fi\n'
        'exec /usr/bin/tar "$@"\n'))
    m = await mgr.save_env(mgr.get(out["id"]), kind="autosave", snapshot=False)
    names = set(await _members(mgr, m.id))
    assert "work/shop/notes.md" in names and "work/shop/tmp.log" not in names, names


async def test_a_file_tar_cannot_read_is_named_with_the_fix_not_tars_last_line(node):  # noqa: F811
    _files_only(node)
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    (disk(node, out["id"]) / "work" / "shop" / "secret.bin").write_text("x\n")
    _fake_tar(node["machines"].tmp / "bin", (
        'echo "tar: work/shop/secret.bin: Cannot open: Permission denied" >&2\n'
        'echo "tar: Exiting with failure status due to previous errors" >&2; exit 2\n'))
    with pytest.raises(SaveFailed) as e:
        await mgr.save_env(mgr.get(out["id"]), kind="autosave", snapshot=False)
    msg = e.value.message
    assert "work/shop/secret.bin: Cannot open: Permission denied" in msg, msg
    assert "Exiting with failure status" not in msg and "make that file readable" in msg, msg
