"""The red-team bench's backend for an environment's browser on its machine (openajar.environments.vmlab):
what it stands in for, checked without a machine."""

from __future__ import annotations

import json

import pytest

from openajar.environments import vmbrowser, vmlab
from openajar.environments.network import own_ports_prefs


def test_the_control_script_runs_in_a_folder_and_on_a_screen_of_the_benchs_own():
    script = vmbrowser.ctl_script()
    moved = vmlab.moved(script, "/run/openajar-redteam/rt1", 98)
    ns: dict = {"__name__": "not-the-machine"}
    exec(compile(moved, "vmbrowser_ctl", "exec"), ns)  # noqa: S102 - our own file
    assert ns["DIR"] == "/run/openajar-redteam/rt1" and ns["DISPLAY_NUM"] == 98
    # everything of an environment's own browser is elsewhere: its sockets, its sound device, its screen
    assert ns["VNC_SOCK"].startswith(ns["DIR"]) and ns["PULSE_SOCK"].startswith(ns["DIR"])
    assert ns["X_SOCKET"].endswith("X98") and "agentos-browser" not in json.dumps([ns["XAUTH"], ns["DESK_SOCK"]])
    with pytest.raises(RuntimeError):
        vmlab.moved("DIR = '/somewhere/else'\nDISPLAY_NUM = 1\n", "/x", 98)  # a script the bench does not know


def test_a_pretended_exit_is_a_countrys_main_city_at_a_documentation_address():
    lt = vmlab.pretend_exit("lt")
    assert lt["country"] == "LT" and lt["timezone"] == "Europe/Vilnius" and lt["ip"] == "203.0.113.7"
    lat, lon = (float(x) for x in lt["loc"].split(","))
    assert 53 < lat < 57 and 20 < lon < 27
    from openajar.environments.browserproxy import exit_options

    got = exit_options(lt)
    assert got["config"]["locale:all"] == "lt, en-US, en, ru, pl" and got["config"]["timezone"] == "Europe/Vilnius"
    with pytest.raises(ValueError):
        vmlab.pretend_exit("zz")


def test_a_page_is_kept_off_the_ports_openajar_holds_on_the_machine_and_no_other():
    assert own_ports_prefs((3129,)) == {"network.security.ports.banned": "3129"}
    assert own_ports_prefs((3132, 3129, 3129, 3130)) == {"network.security.ports.banned": "3129,3130,3132"}
    assert own_ports_prefs(()) == {}  # nothing held: every port of the machine is the owner's app's


async def test_a_real_proxy_is_asked_for_its_exit_and_forwarded_through(monkeypatch):
    """With an owner's proxy the lab asks where it exits (a node's check before a launch), again after a refusal,
    and its forwarder goes out through that proxy."""
    from openajar.core.models import ProxyConfig
    from openajar.environments import browserproxy

    asked: list[str] = []

    def probe(proxy, timeout):
        asked.append(proxy.host)
        if len(asked) == 1:
            raise OSError("HTTP 403")
        return {"ip": "198.51.100.9", "country": "LT", "timezone": "Europe/Vilnius", "loc": "54.69,25.28"}

    monkeypatch.setattr(browserproxy, "_probe", probe)
    monkeypatch.setattr(vmlab, "PROBE_RETRY_S", (0,))
    monkeypatch.setattr(vmlab, "PROXY_PORT", 0)
    lab = vmlab.VmLab(proxy=ProxyConfig(label="t", host="192.0.2.10", port=8080, username="u", password="p"))
    assert (await lab.probe())["country"] == "LT" and asked == ["192.0.2.10", "192.0.2.10"]
    await lab._forwarder_up()
    try:
        assert lab._proxied() and lab.forwarder.upstream.host == "192.0.2.10" and lab.forwarder.tunnel_http
        assert lab.forwarder.refusal_wait  # patient, as an environment's on an open network
        # and a browser's own: no answer of ours to a plain-http request, Firefox's patience, no idle cut
        assert lab.forwarder.quiet and lab.forwarder.connect_timeout == 90 and lab.forwarder.idle_timeout >= 3600
    finally:
        for server in lab._servers:
            server.close()


async def test_a_proxy_that_keeps_refusing_fails_the_launch_without_its_credentials(monkeypatch):
    from openajar.core.models import ProxyConfig
    from openajar.environments import browserproxy

    def probe(proxy, timeout):
        raise OSError("HTTP 403 from u:secret@192.0.2.10")

    monkeypatch.setattr(browserproxy, "_probe", probe)
    monkeypatch.setattr(vmlab, "PROBE_RETRY_S", (0,))
    lab = vmlab.VmLab(proxy=ProxyConfig(label="t", host="192.0.2.10", port=8080, username="u", password="secret"))
    with pytest.raises(RuntimeError) as e:
        await lab.probe()
    assert "secret" not in str(e.value)
