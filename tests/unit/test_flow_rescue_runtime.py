"""Alternates and interruptions at run time (docs/design/rescue.md 3, runner.alternates and
runner.interruptions), on the fake driver: which locator matched, what stood in the way and how the
run got past it, the limits, and resume from the journal around an interruption."""

from __future__ import annotations

import asyncio
from typing import Any

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite, Harness, SimulatedCrash
from openajar.runner.interruptions import MAX_PER_RUN, run_counts
from openajar.runner.records import StepStatus

BASE = "https://shop.example"
COOKIES = {"name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
           "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all",
                                                   "within": {"role": "dialog", "name": "Cookies"}}}]}


class CountingDriver(FakeDriver):
    """A FakeDriver that keeps every find with the wait it asked for."""

    def __init__(self, site: FakeSite):
        super().__init__(site)
        self.finds: list[tuple[str, int]] = []

    async def find(self, locator, *, timeout_ms: int = 0):
        self.finds.append((locator.describe(), timeout_ms))
        return await super().find(locator, timeout_ms=timeout_ms)


def shop(button: str = "Post", *, dialogs: tuple[str, ...] = (), sticky: bool = False, rearm: bool = False,
         twins: int = 1) -> FakeSite:
    """A page with a button named `button` (`twins` of them) and the named dialogs over it. While a
    dialog shows, the page behind it is not in the tree (a modal). Each dialog's "Close" (Cookies:
    "Reject all") takes it away, unless `sticky`. `rearm`: pressing the button brings Cookies back."""
    site = FakeSite()
    site.state = {"dialogs": list(dialogs), "pressed": 0}

    def close(name: str):
        def go(s: FakeSite, el: El, d: FakeDriver) -> None:
            if not sticky and name in s.state["dialogs"]:
                s.state["dialogs"].remove(name)
        return go

    def press(s: FakeSite, el: El, d: FakeDriver) -> None:
        s.state["pressed"] += 1
        if rearm:
            s.state["dialogs"] = ["Cookies"]

    def home(s: FakeSite, d: FakeDriver) -> El:
        doc = El("document", "Shop")
        if s.state["dialogs"]:
            for name in s.state["dialogs"]:
                label = "Reject all" if name == "Cookies" else "Close"
                doc.add(El("dialog", name).add(El("button", label, on_click=close(name))))
            return doc
        main = El("main").add(*[El("button", button, on_click=press) for _ in range(twins)])
        main.add(El("status", "Done", text=f"{s.state['pressed']} pressed"))
        return doc.add(main)

    site.route(f"{BASE}/", home)
    return site


def flow(*steps: dict[str, Any], interruptions: list[dict[str, Any]] | None = None, **kw: Any) -> dict[str, Any]:
    out = {"id": "acme.shop.press", "title": "Press the button", "lane": "acme/shop", "effect": "commit",
           "domain": "shop.example",
           "params": {"type": "object", "properties": {"who": {"type": "string", "description": "a hidden name"}}},
           "steps": [{"type": "navigate", "url": f"{BASE}/"}, *steps], **kw}
    if interruptions:
        out["interruptions"] = interruptions
    return out


def press(name: str = "Post", alternates: list[str] | None = None, **kw: Any) -> dict[str, Any]:
    step = {"type": "click", "locator": {"role": "button", "name": name}, **kw}
    if alternates:
        step["alternates"] = [{"role": "button", "name": a} for a in alternates]
    return step


def harness(tmp_path, site: FakeSite, **kw: Any) -> Harness:
    return Harness(tmp_path, site=site, driver=CountingDriver(site), **kw)


def journal(h: Harness, run) -> dict[str, Any]:
    return {r.path: r for r in h.store.steps(run.id)}


def clicks(h: Harness, name: str) -> int:
    return sum(1 for op, what in h.driver.log if op == "click" and what.startswith(f'button "{name}"'))


# ---------------------------------------------------------------- alternates


async def test_the_primary_matches_and_says_so(tmp_path):
    h = harness(tmp_path, shop("Post"))
    h.save(flow(press("Post", ["Publish"])))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    assert journal(h, run)["1"].result["matched"] == 0
    assert h.driver.finds == [('button "Post"', 0)]  # the alternate was never asked for
    assert h.site.state["pressed"] == 1


async def test_alternate_n_matches_when_the_primary_finds_nothing(tmp_path):
    h = harness(tmp_path, shop("Publish now"))
    h.save(flow(press("Post", ["Publish", "Publish now"])))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    assert journal(h, run)["1"].result["matched"] == 2
    assert h.driver.finds == [('button "Post"', 0), ('button "Publish"', 0), ('button "Publish now"', 0)]
    assert run_counts(h.store.steps(run.id)) == {"alternates_matched": 1, "interruptions_handled": 0}


async def test_when_none_matches_the_error_is_the_primarys_with_what_was_tried(tmp_path):
    h = harness(tmp_path, shop("Send"))
    h.save(flow(press("Post", ["Post as ${who}"], timeout_ms=0)))
    run = await h.run("acme.shop.press", {"who": "Ieva Secretname"})
    assert run.status == RunStatus.FAILED
    err = run.error
    assert err["code"] == "element_not_found" and err["locator_text"] == 'button "Post"'
    assert err["tried"] == {"alternates": ['button "Post as ${who}"']}
    assert "also tried 1 alternate" in err["message"]
    shown = repr(err) + repr([r.error for r in h.store.steps(run.id)])
    assert "Secretname" not in shown  # a hidden param in an alternate is scrubbed as in the primary
    assert ('button "Post as Ieva Secretname"', 0) in h.driver.finds  # it was rendered to find it


async def test_an_ambiguous_primary_never_falls_to_an_alternate(tmp_path):
    h = harness(tmp_path, shop("Post", twins=2))
    h.save(flow(press("Post", ["Publish"], timeout_ms=5000)))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.FAILED and run.error["code"] == "ambiguous_locator"
    assert {d for d, _ in h.driver.finds} == {'button "Post"'}
    assert h.site.state["pressed"] == 0


async def test_the_timeout_is_spent_once_on_the_whole_set(tmp_path):
    h = harness(tmp_path, shop("Send"))
    h.save(flow(press("Post", ["Publish"], timeout_ms=2000)))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.FAILED
    # rounds at 0, 0.5, 1, 1.5 and 2 s (the executor's poll): each asks once per locator, never waiting
    assert h.driver.finds == [('button "Post"', 0), ('button "Publish"', 0)] * 5
    assert sum(h.clock.slept) == 2.0


async def test_a_step_with_no_alternates_finds_as_before(tmp_path):
    h = harness(tmp_path, shop("Post"))
    h.save(flow(press("Post")))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED
    assert h.driver.finds == [('button "Post"', 10_000)]
    assert "matched" not in journal(h, run)["1"].result


async def test_reads_and_waits_use_the_element_that_matched(tmp_path):
    h = harness(tmp_path, shop("Publish"))
    status = {"role": "status", "name": "Done"}
    h.save(flow(
        {"type": "wait_for", "locator": {"role": "button", "name": "Post"},
         "alternates": [{"role": "button", "name": "Publish"}]},
        {"type": "wait_for", "state": "any", "locator": {"role": "button", "name": "Post"},
         "alternates": [{"role": "button", "name": "Publish"}], "save_as": "before"},
        press("Post", ["Publish"], readback={"condition": {"kind": "exists"}}),
        {"type": "readback", "locator": {"role": "status", "name": "Gone"}, "alternates": [status],
         "condition": {"kind": "text", "contains": "1 pressed"}},
        {"type": "scroll_to", "locator": {"role": "button", "name": "Post"},
         "alternates": [{"role": "button", "name": "Publish"}]},
    ))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_VERIFIED, run.error
    steps = journal(h, run)
    assert [steps[p].result["matched"] for p in "12345"] == [1, 1, 1, 1, 1]
    assert [rb["check"]["locator"]["name"] for rb in run.proof["readbacks"]] == ["Publish", "Done"]


async def test_steps_in_a_branch_arm_and_a_for_each_body_use_alternates(tmp_path):
    h = harness(tmp_path, shop("Publish"))
    h.save(flow(
        {"type": "extract", "items": {"role": "button", "within": {"role": "main"}},
         "fields": {"name": {"read": "text"}}, "save_as": "buttons", "max_items": 5},
        {"type": "for_each", "over": "buttons", "as": "b", "max_items": 5, "steps": [
            {"type": "wait_for", "locator": {"role": "button", "name": "Post"},
             "alternates": [{"role": "button", "name": "Publish"}]}]},
        {"type": "branch", "if": {"param": "who", "is_set": False},
         "then": [press("Post", ["Publish"])]},
        interruptions=[COOKIES],
    ))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    steps = journal(h, run)
    assert steps["2.each0.0"].result["matched"] == 1 and steps["3.then.0"].result["matched"] == 1


# ---------------------------------------------------------------- interruptions


async def test_an_interruption_is_handled_and_the_step_passes(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    steps = journal(h, run)
    assert steps["1"].result["interruptions"] == ["cookie banner"]
    assert steps["1.int0.0"].status == "done" and steps["1.int0.0"].result["interruption"] == "cookie banner"
    assert clicks(h, "Reject all") == 1 and h.site.state["pressed"] == 1
    assert run_counts(h.store.steps(run.id)) == {"alternates_matched": 0, "interruptions_handled": 1}
    assert run.proof["acted"] == 2  # the interruption's click is an input step as any


async def test_a_good_run_never_looks_at_interruptions(tmp_path):
    h = harness(tmp_path, shop("Post"))
    reads: list[str] = []
    h.driver.hooks.append(lambda op, target, d: reads.append(op) if op in ("read_state", "signal") else None)
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED
    assert reads == [] and set(journal(h, run)) == {"0", "1"} and "interruptions" not in journal(h, run)["1"].result


async def test_two_interruptions_in_one_step(tmp_path):
    rate = {"name": "rate us", "when": {"role": "dialog", "name": "Rate us"},
            "steps": [{"type": "click", "locator": {"role": "button", "name": "Close"}}]}
    h = harness(tmp_path, shop("Post", dialogs=("Cookies", "Rate us")))
    h.save(flow(press("Post"), interruptions=[COOKIES, rate]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    assert journal(h, run)["1"].result["interruptions"] == ["cookie banner", "rate us"]
    assert run_counts(h.store.steps(run.id))["interruptions_handled"] == 2


async def test_one_that_does_not_clear_the_way_is_not_handled_again(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",), sticky=True))
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.PARTIAL  # its click may have published: a person decides
    err = run.error
    assert err["code"] == "element_not_found" and err["step"] == "1" and err["locator_text"] == 'button "Post"'
    assert err["tried"] == {"interruptions": ["cookie banner"]}
    assert "interruptions handled: cookie banner, and the step still failed" in err["message"]
    assert clicks(h, "Reject all") == 1


async def test_at_most_three_per_step(tmp_path):
    names = ("A", "B", "C", "D")
    ints = [{"name": f"dialog {n}", "when": {"role": "dialog", "name": n},
             "steps": [{"type": "click", "locator": {"role": "button", "name": "Close", "within": {
                 "role": "dialog", "name": n}}, "publishes": False}]} for n in names]
    h = harness(tmp_path, shop("Post", dialogs=names))
    h.save(flow(press("Post"), interruptions=ints))
    run = await h.run("acme.shop.press")
    assert run.error["tried"] == {"interruptions": ["dialog A", "dialog B", "dialog C"]}
    assert h.site.state["dialogs"] == ["D"]


async def test_at_most_ten_per_run(tmp_path):
    h = harness(tmp_path, shop("Next", dialogs=("Cookies",), rearm=True))
    h.save(flow(*[press("Next") for _ in range(MAX_PER_RUN + 1)], interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.error["step"] == str(MAX_PER_RUN + 1) and run.error["code"] == "element_not_found"
    assert "no interruption cleared the way" in run.error["message"]
    assert clicks(h, "Reject all") == MAX_PER_RUN and h.site.state["pressed"] == MAX_PER_RUN


async def test_a_wait_for_timeout_meets_an_interruption(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))

    def slow(op, target, d):
        if op == "find" and "Post" in target.describe() and d.site.state["dialogs"]:
            from openajar.core.driver import DriverTimeout
            raise DriverTimeout("the page did not answer")
    h.driver.hooks.append(slow)
    h.save(flow({"type": "wait_for", "locator": {"role": "button", "name": "Post"}}, interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.SUCCEEDED_UNVERIFIED, run.error
    assert journal(h, run)["1"].result["interruptions"] == ["cookie banner"]


async def test_signals_win_over_interruptions(tmp_path):
    from openajar.core.models import Signal

    site = shop("Post", dialogs=("Cookies",))
    h = harness(tmp_path, site)

    def captcha(op, target, d):
        if op == "click" and target.name == "Reject all":
            site.signal = Signal.CAPTCHA
    h.driver.after_hooks.append(captcha)
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.error["code"] == "signal_captcha" and h.site.state["pressed"] == 0
    # a captcha already showing: nothing is clicked at all
    site2 = shop("Post", dialogs=("Cookies",))
    site2.signal = Signal.CAPTCHA
    h2 = harness(tmp_path / "2", site2)
    h2.save(flow(press("Post"), interruptions=[COOKIES]))
    run2 = await h2.run("acme.shop.press")
    assert run2.error["code"] == "signal_captcha" and clicks(h2, "Reject all") == 0


# ---------------------------------------------------------------- resume


def crash_on(h: Harness, op_name: str, name: str, *, after: bool = False, nth: int = 1):
    seen = {"n": 0}

    def hook(op, target, d):
        what = target.describe() if hasattr(target, "describe") else str(target)
        if op == op_name and (f'"{name}"' in what or what == name):
            seen["n"] += 1
            if seen["n"] == nth:
                raise SimulatedCrash(f"node died during {op}")
    (h.driver.after_hooks if after else h.driver.hooks).append(hook)


async def crash(h: Harness, flow_id: str):
    run = h.submit(flow_id)
    results = await asyncio.gather(*await h.runner.dispatch_once(), return_exceptions=True)
    assert any(isinstance(r, SimulatedCrash) for r in results)
    return run


def restart(h: Harness) -> Harness:
    return harness(h.home, h.site, clock=h.clock)


async def test_resume_after_a_crash_before_the_interruption(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow({"type": "wait_for", "locator": {"role": "button", "name": "Post"}}, interruptions=[COOKIES]))
    crash_on(h, "read_state", "Cookies")  # reading `when`: the step is started, nothing of it ran
    run = await crash(h, "acme.shop.press")
    assert {p: r.status for p, r in journal(h, run).items()} == {"0": "done", "1": "started"}
    h2 = restart(h)
    assert h2.runner.recover() == {"requeued": 1, "needs_decision": 0}  # a wait_for is safe to repeat
    await h2.runner.run_until_idle()
    done = h2.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    assert clicks(h2, "Reject all") == 1 and journal(h2, run)["1"].result["interruptions"] == ["cookie banner"]


async def test_a_crash_inside_one_asks_a_person_and_never_repeats_the_click_on_its_own(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    crash_on(h, "click", "Reject all", after=True)  # it happened, and the node died before the journal
    run = await crash(h, "acme.shop.press")
    steps = journal(h, run)
    assert steps["1"].status == "pending" and steps["1.int0.0"].status == "started"
    h2 = restart(h)
    assert h2.runner.recover() == {"requeued": 0, "needs_decision": 1}
    waiting = h2.runner.get(run.id)
    assert waiting.status == RunStatus.PARTIAL and waiting.decision["needed"]["path"] == "1.int0.0"
    await h2.runner.decide(run.id, "skip")  # the person saw the banner gone: it happened
    await h2.runner.run_until_idle()
    done = h2.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    assert clicks(h2, "Reject all") == 0 and h.site.state["pressed"] == 1
    assert journal(h2, run)["1"].result["interruptions"] == ["cookie banner"]


async def test_retry_after_a_crash_inside_one_runs_that_step_and_goes_on(tmp_path):
    two = {**COOKIES, "steps": [COOKIES["steps"][0],
                                {"type": "wait_for", "state": "gone", "locator": {"role": "dialog"}}]}
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow(press("Post"), interruptions=[two]))
    crash_on(h, "click", "Reject all")  # before it acted
    run = await crash(h, "acme.shop.press")
    h2 = restart(h)
    assert h2.runner.recover()["needs_decision"] == 1
    await h2.runner.decide(run.id, "retry")
    await h2.runner.run_until_idle()
    done = h2.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    steps = journal(h2, run)
    assert clicks(h2, "Reject all") == 1 and steps["1.int0.1"].status == "done"
    assert h.site.state["pressed"] == 1


async def test_resume_between_its_steps_goes_on_from_the_next_one(tmp_path):
    two = {**COOKIES, "steps": [COOKIES["steps"][0],
                                {"type": "wait_for", "state": "gone", "locator": {"role": "dialog"}}]}
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow(press("Post"), interruptions=[two]))
    crash_on(h, "read_state", "dialog")  # the second step's first read
    run = await crash(h, "acme.shop.press")
    steps = journal(h, run)
    assert steps["1"].status == "pending" and steps["1.int0.0"].status == "done"
    assert steps["1.int0.1"].status == "started"
    h.store.step_set(run.id, "1.int0.1", StepStatus.PENDING)  # as a person's retry leaves it
    h2 = restart(h)
    assert h2.runner.recover() == {"requeued": 1, "needs_decision": 0}
    await h2.runner.run_until_idle()
    done = h2.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    assert clicks(h, "Reject all") == 1 and clicks(h2, "Reject all") == 0  # once, across both processes


async def test_resume_after_the_interruption(tmp_path):
    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    h.save(flow({"type": "wait_for", "locator": {"role": "button", "name": "Post"}}, interruptions=[COOKIES]))
    crash_on(h, "find", "Post", nth=2)  # the step's second try, after the banner went
    run = await crash(h, "acme.shop.press")
    steps = journal(h, run)
    assert steps["1"].status == "started" and steps["1.int0.0"].status == "done"
    h2 = restart(h)
    assert h2.runner.recover() == {"requeued": 1, "needs_decision": 0}
    await h2.runner.run_until_idle()
    done = h2.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    assert clicks(h2, "Reject all") == 0
    assert journal(h2, run)["1"].result["interruptions"] == ["cookie banner"]
    assert run_counts(h2.store.steps(run.id))["interruptions_handled"] == 1


async def test_an_interruption_step_that_failed_while_acting_is_never_repeated_on_its_own(tmp_path):
    from openajar.core.driver import DriverError

    h = harness(tmp_path, shop("Post", dialogs=("Cookies",)))
    fired = {"n": 0}

    def broken(op, target, d):
        if op == "click" and target.name == "Reject all" and not fired["n"]:
            fired["n"] += 1
            d.site.state["dialogs"] = []  # it took effect, then the driver lost the page
            raise DriverError("the page went away during the click")
    h.driver.after_hooks.append(broken)
    h.save(flow(press("Post"), interruptions=[COOKIES]))
    run = await h.run("acme.shop.press")
    assert run.status == RunStatus.PARTIAL and run.decision["needed"]["path"] == "1"
    assert "the interruption 'cookie banner' failed at its step 1.int0.0 (click) while acting" in run.error["message"]
    assert journal(h, run)["1.int0.0"].status == "failed" and h.site.state["pressed"] == 0
    await h.runner.decide(run.id, "retry")
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_UNVERIFIED, done.error
    assert clicks(h, "Reject all") == 1 and h.site.state["pressed"] == 1
