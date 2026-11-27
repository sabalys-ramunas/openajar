"""A compiled connector flow with an interruption (docs/design/rescue.md 3.2): the interruption's click
runs before the composer opens, is never the commit step, and the commit posts once; at the commit step
itself no interruption is handled, so the operation is broken as before."""

from __future__ import annotations

from connector_samples import BASE, LANE, SITES, bind, comments_op, commit_op, connector, connector_site, live

from openajar.core.models import RunStatus
from openajar.runner.connectors.compile import compile_connector
from openajar.runner.connectors.service import ConnectorService
from openajar.runner.fakes import OWNER, El, FakeLanes, FakeNotifier, Harness
from openajar.runner.models import NodeInstall
from openajar.runner.rescue.patch import apply

FLOW = "connector.social.post_photo"
PARAMS = {"caption": "Autumn at the lake", "image": "photo.jpg"}


def popup_site(where: str):
    """connector_site with a Cookies banner in front of `where` until it is rejected: on the home page it
    hides the page, in the composer only the Share button (the commit step's target)."""
    site = connector_site()
    site.state["popup"] = True
    inner = site.routes[f"{BASE}{where}"]

    def reject(s, el, d):
        s.state["popup"] = False

    def page(s, d):
        doc = inner(s, d)
        if not s.state["popup"]:
            return doc
        banner = El("alertdialog", "Cookies").add(El("button", "Reject all", on_click=reject))
        if where == "/":
            return El("document", "Cookies").add(banner)
        dialog = doc.children[0]
        dialog.children = [c for c in dialog.children if c.name != "Share"]
        return doc.add(banner)

    site.route(f"{BASE}{where}", page)
    return site


def harness(tmp_path, site, *, label: str | None = None) -> Harness:
    h = Harness(tmp_path, site=site, services={"lanes": FakeLanes([LANE]), "notifier": FakeNotifier()})
    live(h.driver)
    service = ConnectorService(h.flows, sites=SITES)
    service.install(compile_connector(connector({"post_photo": commit_op(), "list_comments": comments_op()}),
                                      sites=SITES), by=OWNER)
    fv = h.flows.get(FLOW)
    click = {"type": "click", "locator": {"role": "button", "name": "Reject all",
                                          "within": {"role": "alertdialog", "name": "Cookies"}},
             "publishes": False, **({"label": label} if label else {})}
    patched = apply(fv.definition, [{"op": "add_interruption", "interruption": {
        "name": "cookie banner", "when": {"role": "alertdialog", "name": "Cookies"}, "steps": [click]}}])
    h.flows.save(patched, by=NodeInstall(fv.saved_by))
    bind(h)
    return h


async def test_an_interruption_before_the_commit_is_never_the_commit(tmp_path):
    h = harness(tmp_path, popup_site("/"), label="share")  # even with the commit step's own label
    run = await h.run(FLOW, PARAMS, lane=LANE)
    assert run.status == RunStatus.SUCCEEDED_VERIFIED, run.error
    steps = {r.path: r for r in h.store.steps(run.id)}
    assert steps["2"].result["interruptions"] == ["cookie banner"] and steps["2.int0.0"].status == "done"
    assert len(h.site.state["posts"]) == 1
    assert run.proof["acted"] == 1  # only the commit counts as what may have published


async def test_the_commit_step_handles_no_interruption(tmp_path):
    h = harness(tmp_path, popup_site("/compose"))
    run = await h.run(FLOW, PARAMS, lane=LANE)
    assert run.status == RunStatus.FAILED
    assert run.error["code"] == "connector_contract_broken" and run.error["cause"] == "element_not_found"
    assert run.error["step"] == "6" and "tried" not in run.error
    assert h.site.state["posts"] == [] and h.site.state["popup"] is True  # nothing was clicked in between
