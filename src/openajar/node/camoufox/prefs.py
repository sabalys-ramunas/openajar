"""The Firefox prefs a lane launches with: the private-network guard (WebRTC through the proxy on a
proxied lane), the cache, steady chrome, the wheel notch and the Linux host's text rendering."""

from __future__ import annotations

from typing import Any

PRIVATE_NET_PAC = """// openajar network guard: pages in a lane cannot reach the node or its private networks.
// isInNet only ever sees dotted IPv4: Firefox's isInNet reads an IPv6 string as 0, which
// would match 0.0.0.0/8 and blackhole every IPv6-reachable site.
var BLOCK = "PROXY 127.0.0.1:9";
function isV4(s) { return /^[0-9]{1,3}(\\.[0-9]{1,3}){3}$/.test(s); }
function isV6(s) { return s.indexOf(":") >= 0; }
function privateV4(ip) {
  return isInNet(ip, "127.0.0.0", "255.0.0.0") || isInNet(ip, "10.0.0.0", "255.0.0.0") ||
         isInNet(ip, "172.16.0.0", "255.240.0.0") || isInNet(ip, "192.168.0.0", "255.255.0.0") ||
         isInNet(ip, "169.254.0.0", "255.255.0.0") || isInNet(ip, "100.64.0.0", "255.192.0.0") ||
         isInNet(ip, "0.0.0.0", "255.0.0.0");
}
function privateV6(ip) {
  var s = ip.replace(/^\\[|\\]$/g, "").toLowerCase();
  if (s == "::1" || s == "::") return true;
  if (/^fe[89ab]/.test(s) || /^f[cd]/.test(s)) return true;
  var m = s.match(/^::ffff:([0-9.]+)$/);
  return m ? (isV4(m[1]) && privateV4(m[1])) : false;
}
function classify(a) {
  if (isV6(a)) return privateV6(a) ? BLOCK : "DIRECT";
  if (isV4(a)) return privateV4(a) ? BLOCK : "DIRECT";
  return null;
}
function FindProxyForURL(url, host) {
  var h = host.toLowerCase();
  if (h == "localhost" || dnsDomainIs(h, ".localhost") || isPlainHostName(h)) return BLOCK;
  var literal = classify(h);
  if (literal) return literal;
  var ip = dnsResolve(h);
  if (!ip) return "DIRECT";
  return classify(ip) || "DIRECT";
}"""


# Firefox's smart sizing lets the disk cache of one profile grow to about 1 GB; on a small node
# with many lanes that fills the disk, and a failed write during a cookie flush can leave the
# profile logged out (AUD-23). 256 MB per lane is plenty for a cache.
# WebRTC on a proxied lane. Camoufox's proxy_only_if_behind_proxy keeps STUN behind the proxy only
# on documents loaded through it: an about:blank document, or a blank iframe any page can make,
# sends STUN over UDP from the node's own IP (measured, tests/node/test_lanecheck_node.py). proxy_only closes that. A page loaded through the proxy already behaved this way, so
# what a site sees on a normal page does not change.
WEBRTC_PROXY_PREFS: dict[str, Any] = {"media.peerconnection.ice.proxy_only": True}

# A proxied browser makes no request of its own, beside the pages': each of these would either leave without
# the proxy or show the exit as a browser whose background traffic no person's browsing makes. Camoufox's build
# sets most of them as its defaults (camoufox.cfg); as prefs of the launch they hold whatever a build ships.
# Not in its defaults, and Firefox's own are the risky way: failover_direct (true) and the DoH mode.
PROXIED_QUIET_PREFS: dict[str, Any] = {
    # a proxy that fails is never skipped for a direct connection from the machine's datacenter address
    "network.proxy.failover_direct": False,
    # the connectivity and captive portal checks (detectportal.firefox.com on a timer): a failed one marks
    # the browser offline or behind a portal, and they run whatever the page does
    "network.connectivity-service.enabled": False, "network.captive-portal-service.enabled": False,
    # DNS over HTTPS off by choice (5): names are the proxy's to look up, never a resolver of the browser's
    "network.trr.mode": 5,
    # telemetry, health reports, studies (Normandy) and the region lookup: uploads and polls to Mozilla
    "toolkit.telemetry.enabled": False, "datareporting.healthreport.uploadEnabled": False,
    "datareporting.policy.dataSubmissionEnabled": False, "app.normandy.enabled": False,
    "app.shield.optoutstudies.enabled": False, "browser.region.update.enabled": False,
    "browser.region.network.url": "",
    # Safe Browsing: its lists are polled from Google every half hour while it is on
    "browser.safebrowsing.malware.enabled": False, "browser.safebrowsing.phishing.enabled": False,
}

# An account lane behind its own proxy (docs/design/many-accounts.md): nothing it sends may leave another
# way, not even before its first page. Names go to the proxy (an HTTP proxy resolves them), so DNS prefetch,
# the predictor's early connections and link prefetch are off, HTTP/3 (UDP, which an HTTP proxy cannot carry)
# is off, and the quiet prefs above keep the browser's own background traffic from leaving at all.
OWN_EXIT_PREFS: dict[str, Any] = {
    "network.http.http3.enable": False, "network.dns.disablePrefetch": True,
    "network.dns.disablePrefetchFromHTTPS": True, "network.predictor.enabled": False,
    "network.prefetch-next": False, **PROXIED_QUIET_PREFS,
}


CACHE_PREFS: dict[str, Any] = {
    "browser.cache.disk.smart_size.enabled": False,
    "browser.cache.disk.capacity": 262144,  # KB
}

# Browser chrome that would change the page's size from one launch to the next. On its second
# start a profile shows Firefox's one-time "Open previous tabs?" bar, 41 px tall, so that launch
# alone reports a smaller window.innerHeight. -1 turns the bar off (as Firefox's own remote agent
# does); a page cannot read the pref.
STEADY_CHROME_PREFS: dict[str, Any] = {
    "browser.startup.couldRestoreSession.count": -1,
}

# What a wheel notch scrolls: nothing is set, on purpose. A notch of a real wheel in an untouched Firefox 158 on
# Linux reads 6 lines (deltaMode first) or 132 px (deltaY first), wheelDelta 120, and scrolls 132 px (measured
# with an X button 5 click on stock Firefox 158.0.1 on a Hetzner machine, 2026-11-29: Firefox doubles the
# system's 3 lines while the multiplier is at its default). Camoufox's humanize re-snaps every wheel call to
# whole notches of the browser's own, so with no pref a page reads exactly that, and human.py's NOTCH_PX is it.
# Up to 0.8.1 the multiplier was 275, set when a build's notch was 48 px: on the current build a page then
# read 8.25 lines and 181.5 px a notch, a count of lines no wheel sends, the same on every lane (the red
# team's wheel.line_delta), and every gesture scrolled 1.4 times what human.py counted on.
WHEEL_PREFS: dict[str, Any] = {}

# Text a page measures on a Linux node. Firefox's GTK font fallback can measure the first use of a
# character that only a bundled font has before that font's character map is loaded, so canvas
# measureText of an emoji or a rare letter changed between launches (a macOS identity read 178 on
# 2 launches in 6, 181 on the rest). Camoufox turns async fallback off for Linux identities only,
# because a real Mac falls back through CoreText; on this host every identity falls back through
# GTK, so it is off for all of them (181 on 10 launches in 10).
LINUX_HOST_PREFS: dict[str, Any] = {
    "gfx.font_rendering.fallback.async": False,
}


# Firefox's Split View (two tabs side by side in one window, each with its own scroll). This build ships it on
# (firefox.js: browser.tabs.splitView.enabled true), and it is made from a menu, an alt-click or a shortcut; the
# pref gates the first two, not the shortcut (see SPLIT_VIEW_KEYS). Checked against the Camoufox 158.0.1 beta.41
# omni.ja. The session prefs restate what camoufox.cfg already ships (resume_from_crash false, startup.page 0,
# max_resumed_crashes 0), so a profile cannot turn a restore back on: a restore brings a split pair back as it
# was, and does not read the split pref.
SPLIT_VIEW_PREFS: dict[str, Any] = {
    "browser.tabs.splitView.enabled": False,
    "browser.sessionstore.resume_from_crash": False,
    "browser.sessionstore.resume_session_once": False,
    "browser.startup.page": 0,  # the blank page, as camoufox.cfg ships it: never 3, the previous session
}

# The shortcuts that make a split and take one apart, cleared in the lane's customKeys.json (Firefox's
# customizable shortcuts: an entry with no keys is a shortcut with none). Written before each launch.
SPLIT_VIEW_KEYS: tuple[str, ...] = ("key_addTabSplitView", "key_separateTabSplitView")
