"""The prototype `rescue_intent` (docs/design/intent.md), off by default: a waiting run's brief carries the
flow's title and description in its author's words, labelled untrusted, so a rescuer can tell which candidate
does what the broken step did. It changes what a rescuer reads, never what a fix may do."""

from __future__ import annotations

from rescue_support import harness, owner_flow, read_flow

from openajar.core.config import NodeConfig
from openajar.core.models import RunStatus
from openajar.pilot.repair import prompt_of, shown_brief
from openajar.runner.rescue import brief as briefs

TOPIC = {"topic": "autumn"}
INTENT = "Load one more story about the topic. Used every morning to read the feed"


async def _brief(tmp_path, **kw):
    h = harness(tmp_path, **kw)
    fv = owner_flow(h, read_flow(title="Load one more story about the topic",
                                 description="Used every morning to read the feed."))
    h.site.state["button"] = "Show more"
    run = await h.run(fv.id, TOPIC)
    assert run.status == RunStatus.WAITING_RESCUE, run.error
    return h.runner.describe(run)["rescue"]


def test_it_is_off_by_default():
    assert NodeConfig().rescue_intent is False


async def test_off_the_brief_has_no_intent(tmp_path):
    assert "intent" not in await _brief(tmp_path)


async def test_on_the_brief_says_what_the_flow_is_for_as_untrusted_words(tmp_path):
    brief = await _brief(tmp_path, rescue_intent=True)
    assert brief["intent"] == INTENT
    assert "intent" in brief["untrusted"]
    assert brief["candidates"] and brief["step"]["path"] == "1"  # the rest of the brief is as before


def test_the_recorders_stock_description_is_no_intent():
    assert briefs.intent_of("Turn off the marketing emails", briefs.RECORDED) == "Turn off the marketing emails"
    assert briefs.intent_of(None, briefs.RECORDED) is None
    assert len(briefs.intent_of("x" * 900, None) or "") < 400
    assert briefs.with_intent({"untrusted": ["a"]}, None) == {"untrusted": ["a"]}


def test_the_pilot_reads_the_intent_inside_the_fence():
    brief = briefs.with_intent({"flow": "f", "step": {"path": "1"}, "candidates": [], "untrusted": []}, INTENT)
    assert shown_brief(brief)["intent"] == INTENT
    prompt = prompt_of(shown_brief(brief), [], turns_left=6, tries_left=3, fence="abc123")
    head, fenced = prompt.split("<<<PAGE abc123", 1)
    assert INTENT not in head and INTENT in fenced
