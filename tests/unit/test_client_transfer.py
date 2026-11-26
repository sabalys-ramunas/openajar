"""`openajar send` and `openajar fetch` (openajar.client.transfer): one plain command each for an environment's
upload and download links (finding U7-13: the shell lines stopped unattended agents). A small HTTP server on
loopback stands in for the node's viewer; the node's own side is tested in test_environments_uploads.py."""

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from openajar.client import transfer


class Node:
    """The viewer's upload (PUT) and download (GET) links: what it got, and what it answers."""

    def __init__(self):
        self.bodies: list[bytes] = []
        self.answers: list[tuple[int, dict]] = []
        self.archive = b""
        node = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def do_PUT(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                node.bodies.append(body)
                status, out = node.answers.pop(0) if node.answers else (200, {"dest": "/work/shop", "files": 2,
                                                                               "bytes": len(body), "paths": []})
                data = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(node.archive)))
                self.end_headers()
                self.wfile.write(node.archive)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}/view/env/eabcd1234"

    def members(self, i: int = -1) -> list[str]:
        with tarfile.open(fileobj=io.BytesIO(self.bodies[i]), mode="r:gz") as tar:
            return sorted(m.name for m in tar.getmembers())


@pytest.fixture
def node():
    n = Node()
    yield n
    n.server.shutdown()


def _git(where: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=where, check=True, capture_output=True)


def _temp_files() -> set[str]:
    import tempfile

    return {p.name for p in Path(tempfile.gettempdir()).glob("openajar-send-*")}


def test_send_packs_what_git_does_not_ignore_and_leaves_no_file(tmp_path, node):
    repo = tmp_path / "shop"
    (repo / "src").mkdir(parents=True)
    _git(repo, "init", "-q")
    (repo / ".gitignore").write_text("dist/\n.env\n")
    (repo / "src" / "app.py").write_text("print('hi')\n")
    (repo / "README.md").write_text("# shop\n")
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "dist").mkdir()
    (repo / "dist" / "big.js").write_text("x")
    _git(repo, "add", "README.md")
    (repo / "gone.txt").write_text("x")
    _git(repo, "add", "gone.txt")
    (repo / "gone.txt").unlink()  # tracked but deleted: not packed
    before = _temp_files()
    out = transfer.send(f"{node.base}/upload?t=abc", [], where=repo)
    assert out["dest"] == "/work/shop"
    assert node.members() == [".gitignore", "README.md", "src/app.py"]  # tracked and new, no .env, no dist
    assert _temp_files() == before
    transfer.send(f"{node.base}/upload?t=abc", ["src"], where=repo)  # only what is named
    assert node.members() == ["src/app.py"]


def test_send_packs_a_plain_folder_without_dependencies_and_secrets(tmp_path, node):
    work = tmp_path / "plain"
    (work / "node_modules" / "x").mkdir(parents=True)
    (work / "node_modules" / "x" / "i.js").write_text("x")
    (work / "a.txt").write_text("a")
    (work / ".env").write_text("K=1")
    (work / "lib").mkdir()
    (work / "lib" / "b.txt").write_text("b")
    transfer.send(f"{node.base}/upload?t=abc", [], where=work)
    assert node.members() == ["a.txt", "lib/b.txt"]
    with tarfile.open(fileobj=io.BytesIO(node.bodies[-1]), mode="r:gz") as tar:
        assert all(m.uid == 0 and m.uname == "" for m in tar.getmembers())


def test_send_takes_only_this_computers_openajar_links(tmp_path, node):
    (tmp_path / "a.txt").write_text("a")
    for url in ("https://evil.example/view/env/eabcd1234/upload?t=x", "http://10.0.0.5:7410/view/env/eabcd1234/upload?t=x",
                f"{node.base}/download?t=x", "http://127.0.0.1:7410/elsewhere?t=x", f"{node.base}/upload"):
        with pytest.raises(transfer.TransferError, match="not an upload link of openajar on this computer"):
            transfer.send(url, [], where=tmp_path)
    assert node.bodies == []
    with pytest.raises(transfer.TransferError, match="outside this folder"):
        transfer.send(f"{node.base}/upload?t=x", ["../elsewhere"], where=tmp_path)


def test_send_waits_for_a_busy_node_and_says_a_refusal(tmp_path, node):
    (tmp_path / "a.txt").write_text("a")
    waited: list[float] = []
    node.answers = [(409, {"error": {"code": "busy", "message": "another upload is running"}})]
    out = transfer.send(f"{node.base}/upload?t=x", [], where=tmp_path, sleep=waited.append)
    assert waited == [transfer.BUSY_WAITS_S[0]] and out["files"] == 2 and len(node.bodies) == 2
    node.answers = [(403, {"error": {"code": "denied", "message": "This upload link is not valid"}})]
    with pytest.raises(transfer.TransferError, match="denied: This upload link is not valid"):
        transfer.send(f"{node.base}/upload?t=x", [], where=tmp_path, sleep=waited.append)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(transfer.TransferError, match="nothing to send"):
        transfer.send(f"{node.base}/upload?t=x", [], where=empty)


def _archive(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def test_fetch_unpacks_here_and_refuses_a_path_out_of_the_folder(tmp_path, node):
    import tempfile

    node.archive = _archive({"dist/app.js": b"js", "report.txt": b"ok"})
    out = transfer.fetch(f"{node.base}/download?t=x", to=tmp_path)
    assert out["files"] == 2 and (tmp_path / "dist" / "app.js").read_bytes() == b"js"
    assert not list(Path(tempfile.gettempdir()).glob("openajar-fetch-*"))
    node.archive = _archive({"../escape.txt": b"no"})
    with pytest.raises(transfer.TransferError, match="did not unpack"):
        transfer.fetch(f"{node.base}/download?t=x", to=tmp_path / "dist")
    assert not (tmp_path / "escape.txt").exists()
    with pytest.raises(transfer.TransferError, match="not a download link"):
        transfer.fetch(f"{node.base}/upload?t=x", to=tmp_path)


def test_the_commands_run_at_the_top_level():
    from typer.testing import CliRunner

    from openajar.cli import app

    res = CliRunner().invoke(app, ["send", "https://evil.example/x"])
    assert res.exit_code == 1 and "not an upload link" in res.output
    assert "fetch" in CliRunner().invoke(app, ["environments", "--help"]).output  # listed there, short at the top
