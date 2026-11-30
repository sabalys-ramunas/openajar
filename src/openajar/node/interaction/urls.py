"""Where a lane may go: URL and ref checks, private targets, origins and challenge URLs.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from typing import Any
from urllib.parse import urlsplit

from openajar.core.errors import InvalidRequest
from openajar.node.sites import is_challenge_frame
from openajar.node.snapshot import REF_RE, is_check_ref

ALLOWED_SCHEMES = ("http", "https")


def normalize_ref(ref: str) -> str:
    """Accept `e12`, `ref=e12` or `[ref=e12]` (and a check's `c1`, interaction.checks); reject anything else."""
    value = (ref or "").strip().strip("[]").strip().removeprefix("ref=")
    if not REF_RE.match(value) and not is_check_ref(value):
        raise InvalidRequest(f"not a snapshot ref: {ref!r} (refs look like e12)")
    return value


async def ref_matches(target: Any) -> int:
    """How many elements an `aria-ref=` locator matches. 0 also when Playwright cannot place the ref at
    all: a ref of a frame the page no longer has raises "Invalid frame in aria-ref selector", and that is
    a ref that is not on the page (ref_not_found, take a new snapshot), not an engine failure."""
    try:
        return int(await target.count())
    except Exception as e:
        if "aria-ref" in str(e):
            return 0
        raise


def _ip_of(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a browser would use for a literal host, including legacy spellings that
    browsers accept for IPv4 (2130706433, 0x7f.1, 0177.0.0.1, 127.1)."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def is_private_target(host: str) -> bool:
    """The node itself or a private network: loopback, private, link-local, unspecified,
    reserved, multicast, or a *.localhost name."""
    host = (host or "").strip().lower().rstrip(".")
    if host in ("localhost", "") or host.endswith(".localhost"):
        return True
    ip = _ip_of(host)
    if ip is None:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_private or ip.is_link_local or ip.is_unspecified or ip.is_reserved \
        or ip.is_multicast


# Browser lanes whose every request leaves from an agent environment's VM (openajar.environments: a
# SOCKS tunnel, DNS included, localhost not bypassed). For them localhost and private addresses are
# the VM's, not the node's, so a page there may open them. Only the environments service adds to it.
VM_PROXIED_LANES: set[str] = set()


def through_vm(page: Any) -> bool:
    """Is this page in a browser lane whose traffic leaves from an environment's VM?"""
    from openajar.node.egress import guard_for

    lane = getattr(guard_for(page), "lane_id", None)
    return isinstance(lane, str) and lane in VM_PROXIED_LANES


# Environment browser lanes whose owner keeps fast hands on (environments.toml `fast_hands`, the default; only the
# environments service adds to it): on the environment's own app browser_act types, clicks and selects at machine
# speed (human.fast_hands). The machine's own addresses by lane, for an app opened at the machine's address.
FAST_HANDS_LANES: set[str] = set()
LANE_OWN_ADDRESSES: dict[str, frozenset[str]] = {}


def set_fast_hands(lane: str, on: bool, own: tuple[str, ...] = ()) -> None:
    """The environments service: fast hands for this browser lane on its own app (with the machine's own
    addresses), or not (the owner turned them off, or the environment closed)."""
    if on:
        FAST_HANDS_LANES.add(lane)
        LANE_OWN_ADDRESSES[lane] = frozenset(a for a in own if a)
    else:
        FAST_HANDS_LANES.discard(lane)
        LANE_OWN_ADDRESSES.pop(lane, None)


_RFC1918 = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7"))
# Names that cannot be a public site's: one label (a compose service, a host's short name) or a special-use or
# private suffix. Only these are looked up: any other name is a site's, and looking it up here would tell the
# node's resolver what an environment's browser visits, past the browser's own proxy.
PRIVATE_SUFFIXES = (".internal", ".local", ".lan", ".home.arpa", ".test", ".localdomain", ".intranet", ".corp")
RESOLVE_TIMEOUT_S = 1.0
RESOLVED_TTL_S = 60.0
_RESOLVED: dict[str, tuple[float, frozenset[str]]] = {}  # host -> (when, its addresses), a name's last answer


def _own_app_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, own: frozenset[str]) -> bool:
    """Loopback, a private network (RFC 1918, IPv6 unique local) or the machine's own address. Not link-local:
    169.254.169.254 is a cloud's metadata service, not the app."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback or any(ip in net for net in _RFC1918 if net.version == ip.version) or str(ip) in own


async def _addresses(host: str) -> frozenset[str]:
    """What a name resolves to here (cached a minute); empty when it does not resolve in time."""
    loop = asyncio.get_running_loop()
    hit = _RESOLVED.get(host)
    if hit is not None and loop.time() - hit[0] < RESOLVED_TTL_S:
        return hit[1]
    try:
        infos = await asyncio.wait_for(loop.getaddrinfo(host, None), RESOLVE_TIMEOUT_S)
        found = frozenset(str(info[4][0]).split("%", 1)[0] for info in infos)
    except (OSError, TimeoutError, UnicodeError):
        found = frozenset()
    if len(_RESOLVED) > 256:
        _RESOLVED.clear()
    _RESOLVED[host] = (loop.time(), found)
    return found


async def is_own_app(url: str, own: frozenset[str] = frozenset()) -> bool:
    """Is this page the environment's own app: loopback, a private address or the machine's own, decided
    from the address. `localhost` and `*.localhost` are loopback in the browser itself (RFC 6761); any
    other name is the app only when it cannot be a public site's (one label, or a PRIVATE_SUFFIXES name) and
    resolves to such addresses only, so a public site named localhost.example.com is not (and is not looked up)."""
    try:
        parts = urlsplit(url or "")
        host = (parts.hostname or "").rstrip(".")
    except ValueError:
        return False
    if parts.scheme not in ALLOWED_SCHEMES or not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    ip = _ip_of(host)
    if ip is not None:
        return _own_app_address(ip, own)
    if "." in host and not host.endswith(PRIVATE_SUFFIXES):
        return False
    found = await _addresses(host)
    return bool(found) and all(_own_app_address(ipaddress.ip_address(a), own) for a in found)


async def fast_hands_for(page: Any, target: Any = None) -> bool:
    """Whether browser_act may use fast hands on this page and the frame its target is in (a public frame
    in the app, a payment form say, keeps the human plan): a lane in FAST_HANDS_LANES, with both on the
    environment's own app. Everything else keeps the human plan."""
    from openajar.node.egress import guard_for

    lane = getattr(guard_for(page), "lane_id", None)
    if not isinstance(lane, str) or lane not in FAST_HANDS_LANES:
        return False
    own = LANE_OWN_ADDRESSES.get(lane, frozenset())
    urls = {getattr(page, "url", "") or ""}
    if target is not None and callable(getattr(target, "owner_frame", None)):
        try:
            frame = await asyncio.wait_for(target.owner_frame(), RESOLVE_TIMEOUT_S)
        except Exception:  # noqa: BLE001 - a frame that cannot be read is not known to be the app's
            return False
        urls.add(getattr(frame, "url", "") or "")
    for url in urls:
        if not await is_own_app(url, own):
            return False
    return True


def check_url(url: str, *, allow_private: bool = False) -> str:
    """Only web pages: http(s) and about:blank. No file:, data:, javascript: or browser internals,
    and (unless allowed, for local test fixtures) nothing on the node or its private network."""
    value = (url or "").strip()
    if value == "about:blank":
        return value
    parts = urlsplit(value)
    if parts.scheme.lower() not in ALLOWED_SCHEMES or not parts.netloc:
        raise InvalidRequest(f"only http and https URLs can be opened: {url!r}")
    if not allow_private and is_private_target(parts.hostname or ""):
        raise InvalidRequest(
            f"browsers cannot open addresses on the node or its private network: {parts.hostname}")
    return value


def is_challenge_url(url: str) -> bool:
    """Frames that only a challenge page or a solvable captcha widget loads (sites.VENDORS)."""
    return is_challenge_frame(url)


def _strip_fragment(url: str) -> str:
    return url.split("#", 1)[0]


def _origin(url: str) -> tuple[str, str, int] | None:
    try:
        parts = urlsplit(url)
        port = parts.port or {"http": 80, "https": 443}.get(parts.scheme)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname or port is None:
        return None
    return parts.scheme, parts.hostname.lower(), port


def same_origin(a: str, b: str) -> bool:
    """Both are web addresses of one origin (scheme, host and port)."""
    origin = _origin(a)
    return origin is not None and origin == _origin(b)
