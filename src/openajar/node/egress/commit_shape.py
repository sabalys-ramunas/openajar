"""The shape of a flow's commit request (docs/design/rescue.md 13, round 7's R7.1): what the commit sent the one time
it acted and the run was verified, so a rescue that later moves the commit onto another control may send its one
submission only when it is that same request.

A shape holds no value a person typed. It names the method, the host, the path as a pattern (a segment of digits
or a long id is `*`), every field key of the body (JSON paths, form and multipart names, as `shapes.body_fields` reads
them), the keys the flow's own text was in, the value of each field that holds a word or a flag (an audience, a
mode, a submitter's `name=value`: `consts`), and the submitter's name and value when the commit element has a name.
`problem` compares a request with a shape: the same method, host and path pattern, no key the shape does not have,
every const the same, and the flow's text, on word boundaries, in a key it was in before.
"""

from __future__ import annotations

import contextlib
import json
import re
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from openajar.node.egress.constants import SHAPE_PARSE_MAX

_ID_SEGMENT = re.compile(r"^(\d+|[0-9a-fA-F]{12,}|[0-9a-fA-F-]{32,}|[A-Za-z0-9_-]{20,})$")
_CONST = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,23}$")
_MULTIPART = re.compile(rb'name="([^"]{1,80})"(?:; filename="[^"]*")?\r?\n(?:[^\r\n]*\r?\n)*?\r?\n(.*?)\r?\n--',
                        re.DOTALL)
MAX_KEYS = 200


def path_pattern(url: str) -> str:
    """The URL's path with each segment that names one thing (digits, a long id) as `*`."""
    try:
        path = urlsplit(url).path or "/"
    except ValueError:
        return "/"
    return "/".join("*" if seg and _ID_SEGMENT.match(seg) else seg for seg in path.split("/"))


def _ctype(headers: dict[str, str] | None) -> str:
    low = {k.lower(): v for k, v in (headers or {}).items()}
    return (low.get("content-type") or "").split(";")[0].strip().lower()


def _walk(value: Any, prefix: str, out: dict[str, list[str]], depth: int) -> None:
    if len(out) > MAX_KEYS or depth > 8:
        return
    if isinstance(value, dict):
        for k, v in value.items():
            _walk(v, f"{prefix}.{k}" if prefix else str(k), out, depth + 1)
    elif isinstance(value, list):
        for v in value:
            _walk(v, f"{prefix}[]" if prefix else "[]", out, depth + 1)
        if not value:
            out.setdefault(f"{prefix}[]" if prefix else "[]", [])
    else:
        text = value if isinstance(value, str) else json.dumps(value)
        out.setdefault(prefix, []).append(text)
        if isinstance(value, str) and value[:1] in "{[":  # a field that holds JSON (a GraphQL variables field)
            with contextlib.suppress(ValueError):
                _walk(json.loads(value), prefix, out, depth + 1)


def fields(headers: dict[str, str] | None, body: bytes | None) -> dict[str, list[str]] | None:
    """{key path: its scalar values as text} of a JSON, form or multipart body; None when it cannot be read."""
    if body is None:
        return None
    if len(body) > SHAPE_PARSE_MAX:
        return None
    ctype = _ctype(headers)
    out: dict[str, list[str]] = {}
    if "multipart/" in ctype:
        for name, value in _MULTIPART.findall(body):
            out.setdefault(name.decode("utf-8", "replace"), []).append(value[:4096].decode("utf-8", "replace"))
        return out
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError:
        return None
    if "json" in ctype or (not ctype and text.lstrip()[:1] in "[{"):
        try:
            _walk(json.loads(text), "", out, 0)
        except ValueError:
            return None
        return out
    if "x-www-form-urlencoded" in ctype or (not ctype and "=" in text):
        for key, value in parse_qsl(text, keep_blank_values=True):
            _walk(value, key, out, 1)
        return out
    return {} if not text.strip() else None


def _const(values: list[str]) -> str | None:
    if len(values) != 1:
        return None
    v = values[0]
    if v in ("true", "false", "null") or (len(v) == 1 and v.isdigit()):
        return v
    if _CONST.match(v) and sum(c.isdigit() for c in v) < 4:
        return v
    return None


def shape_of(method: str, url: str, headers: dict[str, str] | None, body: bytes | None, texts: tuple[str, ...],
             submitter: tuple[str, str] | None = None) -> dict[str, Any] | None:
    """The shape of one request (the module's docstring), or None when its body cannot be read."""
    from openajar.node.egress.sites import host_of
    from openajar.node.egress.write_window import carries

    got = fields(headers, body)
    if got is None:
        return None
    text_keys = sorted(k for k, vs in got.items() if any(carries((t,), v.encode()) for t in texts for v in vs))
    consts = {k: c for k, vs in got.items() if k not in text_keys and (c := _const(vs)) is not None}
    shape: dict[str, Any] = {"method": method.upper(), "host": (host_of(url) or "").lower(),
                             "path": path_pattern(url), "type": _ctype(headers) or None, "keys": sorted(got),
                             "text_keys": text_keys, "consts": consts}
    if submitter is not None:
        shape["submitter"] = list(submitter)
    return shape


def problem(shape: dict[str, Any], method: str, url: str, headers: dict[str, str] | None, body: bytes | None,
            texts: tuple[str, ...]) -> str | None:
    """Why this request is not the shape's request (the module's docstring), or None when it is."""
    from openajar.node.egress.sites import host_of
    from openajar.node.egress.write_window import carries

    if method.upper() != shape.get("method"):
        return f"a {method.upper()}, where the flow's commit sent a {shape.get('method')}"
    host = (host_of(url) or "").lower()
    if host != shape.get("host") or path_pattern(url) != shape.get("path"):
        return f"a request to {host}{path_pattern(url)}, where the flow's commit went to {shape.get('host')}" \
               f"{shape.get('path')}"
    got = fields(headers, body)
    if got is None:
        return "a body the guard cannot read, so it cannot be told from another request"
    extra = sorted(set(got) - set(shape.get("keys") or ()))
    if extra:
        return f"fields the flow's commit never sent ({', '.join(extra[:5])})"
    for key, want in (shape.get("consts") or {}).items():
        if _const(got.get(key, [])) != want:
            return f"{key} other than the flow's commit sent it"
    sub = shape.get("submitter")
    if sub and got.get(sub[0]) != [sub[1]]:
        return "another submitter than the flow's commit"
    keys = shape.get("text_keys") or []
    if texts and keys and not all(any(carries((t,), v.encode()) for k in keys for v in got.get(k, [])) for t in texts):
        return "the flow's text in no field it was in before"
    return None
