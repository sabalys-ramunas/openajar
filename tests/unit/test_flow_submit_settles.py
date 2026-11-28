"""A click that sends a form lets it leave and settle before the next step (docs/design/intent.md, F1).

The study's recorded Harbor flow clicked Save and then opened the same page again (the recording agent's look
at its own work); on every replay that reload cancelled the form's POST before it left, so the site never saw
it and the readback failed. Every FlowDriver now returns from a click once what it sent has arrived: the fake
(a Submit), the replay (a state recorded `sent`) and the lane's (node/flow_settle.py, on a real browser in
tests/node/test_flow_driver_node.py). Each test here also runs with that wait taken out, to show the failure
the study saw. And the recorder leaves such a reload out of a new recording.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite, Harness, Submit
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flowtest import Case, Recording, ReplayDriver, run_case
from openajar.runner.recorder import Recorder

SITE = "https://harbor.example"
PAGE = f"{SITE}/settings/notifications"
LANE = "biz-a/harbor"
BOX = {"role": "checkbox", "name": "Marketing emails", "within": {"role": "group"}}
SAVE = {"role": "button", "name": "Save", "within": {"role": "main"}}
SAVED = {"type": "readback", "locator": {"role": "status"}, "condition": {"kind": "text", "contains": "Saved"}}


def as_recorded(*, reload: bool = True) -> dict:
    """The study's flow, as the recorder kept it: the reload after Save included."""
    steps = [{"type": "navigate", "url": PAGE}, {"type": "click", "locator": BOX},
             {"type": "click", "locator": SAVE}]
    if reload:
        steps.append({"type": "navigate", "url": PAGE})
    return {"id": "biz-a.harbor.marketing", "lane": LANE, "effect": "commit", "steps": [*steps, SAVED]}


def harbor() -> FakeSite:
    """The notification settings: a form whose Save posts to its own page, and a status once it saved."""
    site = FakeSite()
    site.state.update(marketing=True, form_marketing=True, saves=0)

    def toggle(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["form_marketing"] = not s.state["form_marketing"]

    def save(s: FakeSite, el: El, d: FakeDriver) -> Submit:
        def arrive(s: FakeSite) -> None:
            s.state["marketing"] = s.state["form_marketing"]
            s.state["saves"] += 1

        return Submit("POST /settings/notifications", apply=arrive)

    def page(s: FakeSite, d: FakeDriver) -> El:
        checked = "true" if s.state["form_marketing"] else "false"
        main = El("main").add(
            El("group").add(El("checkbox", "Marketing emails", key="marketing", attrs={"aria-checked": checked},
                               on_click=toggle)),
            El("button", "Save", on_click=save))
        if s.state["saves"]:
            main.add(El("status", text=f"Saved {s.state['saves']} time(s)."))
        return El("document", "Notifications").add(main)

    site.route(PAGE, page)
    return site


def harness(tmp_path: Path) -> Harness:
    h = Harness(tmp_path, site=harbor())

    def loaded(op: str, _target: object, d: FakeDriver) -> None:
        if op == "navigate":  # a fresh load shows what the site has saved
            d.site.state["form_marketing"] = d.site.state["marketing"]

    h.driver.hooks.append(loaded)
    return h


async def test_the_flow_as_recorded_passes_because_the_click_waits_for_its_post(tmp_path):
    h = harness(tmp_path)
    h.save(as_recorded())
    run = await h.run("biz-a.harbor.marketing", lane=LANE)
    assert run.status == RunStatus.SUCCEEDED_VERIFIED, run.error
    assert h.site.received == ["POST /settings/notifications"] and h.site.cancelled == []
    assert h.site.state["marketing"] is False


async def test_without_the_wait_the_reload_cancels_the_post_as_the_study_saw(tmp_path, monkeypatch):
    async def no_wait(self: FakeDriver) -> None:
        return None

    monkeypatch.setattr(FakeDriver, "settle", no_wait)
    h = harness(tmp_path)
    h.save(as_recorded())
    run = await h.run("biz-a.harbor.marketing", lane=LANE)
    assert run.status == RunStatus.PARTIAL and run.error["code"] == "readback_failed"
    assert h.site.received == [] and h.site.cancelled == ["POST /settings/notifications"]
    assert h.site.state["marketing"] is True  # the site never saw it


# ---- the replay ---------------------------------------------------------------------------------

FORM = """- main:
  - group:
    - checkbox "Marketing emails" [checked]
  - button "Save"
"""
FORM_SAVED = """- main:
  - group:
    - checkbox "Marketing emails"
  - button "Save"
  - status: Saved 1 time(s).
"""


def recording() -> Recording:
    """The pages as the recording agent met them: the form, the page Save's POST loaded, the reload."""
    return Recording.model_validate({"pages": [
        {"url": PAGE, "title": "Notifications", "outline": FORM},
        {"url": PAGE, "title": "Notifications", "after": 'click button "Save"', "sent": True, "outline": FORM_SAVED},
        {"url": PAGE, "title": "Notifications", "outline": FORM_SAVED},
    ]})


async def _replay(tmp_path: Path, rec: Recording | None = None) -> dict:
    defn = FlowDefinition.model_validate(as_recorded())
    case = Case.model_validate({"recording": "harbor.recording.yaml", "on": LANE})
    return (await run_case(defn, case, rec or recording(), tmp_path / "home")).run


async def test_on_a_replay_the_click_waits_for_what_it_sent(tmp_path):
    run = await _replay(tmp_path)
    assert run["status"] == "succeeded_verified", run.get("error")


async def test_on_a_replay_without_the_wait_the_reload_cancels_it(tmp_path, monkeypatch):
    cancelled: list[list[str]] = []
    real_navigate = ReplayDriver.navigate

    async def no_wait(self: ReplayDriver) -> None:
        return None

    async def navigate(self: ReplayDriver, url: str):
        out = await real_navigate(self, url)
        cancelled.append(list(self.site.cancelled))
        return out

    monkeypatch.setattr(ReplayDriver, "settle", no_wait)
    monkeypatch.setattr(ReplayDriver, "navigate", navigate)
    run = await _replay(tmp_path)
    assert run["status"] == "partial" and run["error"]["code"] == "readback_failed"
    assert cancelled[-1] == ['button "Save"']  # the reload cancelled Save's POST; the page is as before it


async def test_a_state_not_marked_sent_is_a_change_in_place_as_before(tmp_path):
    rec = recording()
    rec.pages[1].sent = False
    assert (await _replay(tmp_path, rec))["status"] == "succeeded_verified"


# ---- the recorder -------------------------------------------------------------------------------


def click(name: str, role: str = "button", *, sent: bool, url: str = PAGE) -> dict:
    return {"action": "click", "url": url, "from": url, "ok": True, "sent": sent,
            "locator": {"role": role, "name": name}, "state_before": {"attributes": {}}, "state_after": {"attributes": {}}}


def test_the_recorder_leaves_out_a_reload_right_after_a_click_that_sent_something():
    events = [{"action": "navigate", "url": PAGE}, click("Marketing emails", "checkbox", sent=False),
              click("Save", sent=True), {"action": "navigate", "url": PAGE + "#top"}]
    draft, notes = Recorder(store=None).build(events, lane=LANE)
    assert [s["type"] for s in draft["steps"]] == ["navigate", "wait_for", "click", "click"]
    assert any("left out a reload" in n for n in notes)


@pytest.mark.parametrize(("events", "kept"), [
    ([click("Marketing emails", "checkbox", sent=False), {"action": "navigate", "url": PAGE}], "a click that sent nothing"),
    ([click("Save", sent=True), {"action": "navigate", "url": f"{SITE}/billing"}], "another page"),
    ([click("Save", sent=True), click("Marketing emails", "checkbox", sent=False), {"action": "navigate", "url": PAGE}],
     "not right after it"),
])
def test_the_recorder_keeps_any_other_navigate(events, kept):
    draft, notes = Recorder(store=None).build([{"action": "navigate", "url": PAGE}, *events], lane=LANE)
    assert draft["steps"][-1]["type"] == "navigate", kept
    assert not any("left out a reload" in n for n in notes)


def test_an_event_without_sent_counts_a_click_whose_element_left_the_page():
    gone = {**click("Save", sent=True), "state_after": None}
    gone.pop("sent")
    draft, _ = Recorder(store=None).build([{"action": "navigate", "url": PAGE}, gone,
                                           {"action": "navigate", "url": PAGE}], lane=LANE)
    assert draft["steps"][-1]["type"] == "click"
