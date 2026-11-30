"""The same post from several accounts (docs/design/many-accounts.md, section 5; docs/RESPONSIBLE-USE.md
"No spam"): a run that publishes is refused when another account on the same site publishes the same
content in the same fan-out, or did within a day.

What counts as a post's content, read from the flow and the run's params:
  media  every param an `upload` step takes, as the file's bytes (sha256, from the lane's own inbox) and,
         for an image when Pillow is installed, a 64-bit difference hash, so a re-encoded or resized copy
         is the same picture. A ref the inbox cannot resolve counts by its name.
  text   every other string param, in name order, that is not a choice (an enum) and not an id or address
         (`id`, `*_id`, `url`, `*_url`, `handle`, `page`, `account`): the post's words, not where they go.
         Two texts are the same when they match after folding case, accents, spacing, punctuation and links,
         or when they are near-identical (difflib ratio at least TEXT_RATIO, on texts of at least
         NEAR_MIN_CHARS characters; shorter texts must match exactly).

Who it compares: runs of flows whose effect publishes (commit or above), on the same site (the flow's
`domain`), on another account (lane, or a connector's surface). The same account posting twice is the
twin check's business (submit.open_twin), not this one. A run that never started (cancelled while queued)
does not count; any other one does, because it may have posted.

A fan-out of a read, a draft or a download is never checked: it runs freely.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from openajar.core.errors import PolicyDenied
from openajar.core.models import Effect, RunStatus

WHY = "the same post from several accounts of one site reads as coordinated"
WINDOW = timedelta(days=1)
TEXT_RATIO = 0.9
NEAR_MIN_CHARS = 40
HASH_BITS_CLOSE = 6  # difference hashes at most this many bits apart are the same picture
_ID_NAME = re.compile(r"(^|_)(id|ids|url|urls|handle|page|account|surface|lane)$")
_LINK = re.compile(r"https?://\S+")
_PUNCT = re.compile(r"[^\w\s]")
_SPACE = re.compile(r"\s+")


class SameContent(PolicyDenied):
    """A publish refused because another account on the same site posts the same content."""

    code = "same_content"

    def __init__(self, message: str, details: dict[str, Any] | None = None):
        super().__init__(message)
        self.details = details or {}


@dataclass
class Content:
    """What one account would post: its folded text and its media fingerprints."""
    on: str
    text: str = ""
    media: set[str] = field(default_factory=set)
    pictures: list[int] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.text and not self.media


def publishes(effect: Effect | str | None) -> bool:
    """Does a run of this effect publish (commit, pay or irreversible)?"""
    try:
        rank = Effect(effect).rank if effect is not None else None
    except ValueError:
        return False
    commit = Effect.COMMIT.rank
    return rank is not None and commit is not None and rank >= commit


def fold(text: str) -> str:
    """A text as compared: no links, accents, case, punctuation or extra spacing."""
    t = unicodedata.normalize("NFKD", _LINK.sub(" ", text))
    t = "".join(c for c in t if not unicodedata.combining(c)).casefold()
    return _SPACE.sub(" ", _PUNCT.sub(" ", t)).strip()


def upload_params(definition: Any) -> set[str]:
    """The params a flow's `upload` steps take, at any depth."""
    found: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "upload" and isinstance(node.get("param"), str):
                found.add(node["param"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(definition.canonical().get("steps") if hasattr(definition, "canonical") else definition)
    return found


def _texts(props: dict[str, Any], params: dict[str, Any], media: set[str]) -> str:
    parts = []
    for name in sorted(params):
        value = params[name]
        raw = props.get(name)
        prop: dict[str, Any] = raw if isinstance(raw, dict) else {}
        if name in media or _ID_NAME.search(name.lower()) or prop.get("enum") or prop.get("format") in ("uri", "url"):
            continue
        if isinstance(value, str) and value.strip():
            parts.append(value)
    return fold(" ".join(parts))


def picture_hash(path: Path) -> int | None:
    """A 64-bit difference hash of an image, or None (not an image, or no Pillow)."""
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        with Image.open(path) as im:
            small = im.convert("L").resize((9, 8))
            px = list(small.getdata())
    except Exception:  # noqa: BLE001 - not an image this Pillow reads
        return None
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | int(px[row * 9 + col] > px[row * 9 + col + 1])
    return bits


def _media(runtime: Any, lane: str | None, value: Any, out: Content) -> None:
    refs = value if isinstance(value, list) else [value]
    for ref in refs:
        if not isinstance(ref, str) or not ref.strip():
            continue
        path = _resolve(runtime, lane, ref)
        if path is None:
            out.media.add("name:" + fold(Path(ref).name))
            continue
        out.media.add("sha256:" + hashlib.sha256(path.read_bytes()).hexdigest())
        pic = picture_hash(path)
        if pic is not None:
            out.pictures.append(pic)


def _resolve(runtime: Any, lane: str | None, ref: str) -> Path | None:
    """The file `ref` names in the lane's own inbox, or None."""
    if not lane or runtime is None or (runtime.get("lanes") is None and runtime.get("files") is None):
        return None
    from openajar.node.flow_driver import inbox_dir, resolve_inbox_file

    try:
        path = resolve_inbox_file(inbox_dir(runtime, lane), ref, files=runtime.get("files"), lane_id=lane)
        return path if path.is_file() else None
    except Exception:  # noqa: BLE001 - an upload the inbox does not have is compared by its name
        return None


def content_of(runtime: Any, fv: Any, on: str, lane: str | None, params: dict[str, Any]) -> Content:
    """What a run of `fv` on `on` (a lane, or a surface whose binding is `lane`) would post."""
    d = fv.definition
    props = (d.params or {}).get("properties") or {}
    media = upload_params(d)
    out = Content(on=on, text=_texts(props, params or {}, media))
    for name in sorted(media & set(params or {})):
        _media(runtime, lane, params[name], out)
    return out


def same(a: Content, b: Content) -> str | None:
    """Why two posts are the same content ("text", "media", "picture"), or None."""
    if a.media & b.media:
        return "media"
    if any((x ^ y).bit_count() <= HASH_BITS_CLOSE for x in a.pictures for y in b.pictures):
        return "picture"
    if a.text and b.text:
        if a.text == b.text:
            return "text"
        if min(len(a.text), len(b.text)) >= NEAR_MIN_CHARS and \
                difflib.SequenceMatcher(None, a.text, b.text, autojunk=False).ratio() >= TEXT_RATIO:
            return "text"
    return None


def check_together(posts: Iterable[Content], site: str | None) -> None:
    """Refuse posts of one fan-out when two accounts would post the same content on `site`."""
    seen: list[Content] = []
    for post in posts:
        if post.empty:
            continue
        for other in seen:
            if other.on != post.on and (kind := same(other, post)):
                raise SameContent(f"refused: {other.on} and {post.on} would post the same {kind} on "
                                  f"{site or 'the same site'} in one fan-out, and {WHY}. Give each account "
                                  "its own words and its own pictures (per_account), or post from one of them.",
                                  details={"accounts": [other.on, post.on], "same": kind, "site": site})
        seen.append(post)


def _site_of(flows: Any, run: Any, cache: dict[tuple[str, str], tuple[str | None, Any]]) -> tuple[str | None, Any]:
    key = (run.flow_id or "", run.flow_version or "")
    if key not in cache:
        try:
            fv = flows.get(run.flow_id, run.flow_version)
            cache[key] = (fv.definition.domain, fv) if publishes(fv.effect) else (None, None)
        except Exception:  # noqa: BLE001 - a flow that is gone published nothing we can compare
            cache[key] = (None, None)
    return cache[key]


def recent_posts(runner: Any, site: str | None, now: datetime, *, skip: Iterable[str] = (),
                 limit: int = 500) -> list[Content]:
    """What other runs published (or may have) on `site` in the last WINDOW, one Content per run."""
    if not site:
        return []
    skipped = set(skip)
    cache: dict[tuple[str, str], tuple[str | None, Any]] = {}
    out = []
    for run in runner.store.list_runs(limit=limit):
        if run.created_at < now - WINDOW:
            break
        if run.id in skipped or run.kind != "flow" or (run.status == RunStatus.CANCELLED and run.started_at is None):
            continue
        if posted_nothing(run):
            continue
        run_site, fv = _site_of(runner.flows, run, cache)
        if run_site != site or fv is None:
            continue
        out.append(content_of(runner.runtime, fv, run.surface or run.lane or "", run.lane, run.params))
    return out


def posted_nothing(run: Any) -> bool:
    """A failed run posted nothing: failed is nothing acted or written (else partial). Except one the owner failed at a
    step that was running when the node stopped (in_flight_unknown, its decision "fail"): that step may have happened,
    and a post it made still counts."""
    return run.status == RunStatus.FAILED and (getattr(run, "decision", None) or {}).get("choice") != "fail"


def check_recent(runner: Any, posts: Iterable[Content], site: str | None, now: datetime) -> None:
    """Refuse a post when another account published the same content on `site` within WINDOW."""
    posts = [p for p in posts if not p.empty]
    if not posts or not site:
        return
    for earlier in recent_posts(runner, site, now):
        for post in posts:
            if earlier.on != post.on and (kind := same(earlier, post)):
                raise SameContent(f"refused: {earlier.on} posted the same {kind} on {site} within the last day, "
                                  f"and {WHY}. Give {post.on} its own words and its own pictures, or leave it "
                                  "out.", details={"accounts": [earlier.on, post.on], "same": kind, "site": site})


def check_posts(runner: Any, fv: Any, posts: list[Content]) -> None:
    """Both checks for one publish (a fan-out's posts, or a single run's one), when `fv` publishes."""
    if not publishes(fv.effect):
        return
    site = fv.definition.domain
    check_together(posts, site)
    check_recent(runner, posts, site, runner.clock.now())
