"""A field found by its place keeps what the elements before it held, and every read checks it (runner.listanchors):
the real browser's d02, where the byline moved under the text and `paragraph #1` read the text's second paragraph,
verified. The outlines here are a real browser's (headless Chromium, Playwright's AI snapshot as the node reads
it) of Daybreak's story page before and after that drift (tests/universal/site.py)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from openajar.core.config import NodeConfig
from openajar.core.models import RunStatus
from openajar.runner import listanchors
from openajar.runner.fakes import El, FakeSite, Harness
from openajar.runner.flows import parse_definition
from openajar.runner.listpropose import propose
from openajar.runner.listshape import ListShape
from openajar.runner.record_tools import _renamed

STORY = "http://127.0.0.1:7823/a/2025"
BASE = """- main:
  - article:
    - heading "Summit market story 2025 in tech" [level=1]
    - paragraph:
      - text: By
      - link "Tomas Brazys" [ref=f3e19] -> /people/1
      - text: ·
      - time: 28 Nov 2026
    - paragraph: The summit report number 2025 opens with what happened by the market, as the tech desk heard it this week.
    - paragraph: More about the market follows, with notes from the team.
    - paragraph: The story will be updated.
"""
MOVED = """- main:
  - article:
    - heading "Summit market story 2025 in tech" [level=1]
    - paragraph: The summit report number 2025 opens with what happened by the market, as the tech desk heard it this week.
    - paragraph: More about the market follows, with notes from the team.
    - paragraph: The story will be updated.
    - generic:
      - strong: Written by Tomas Brazys
      - text: ","
      - time: 28 Nov 2026
"""
FIELDS = {"title": {"locator": {"role": "heading"}, "read": "text"},
          "date": {"locator": {"role": "time"}, "read": "text"},
          "text": {"locator": {"role": "paragraph", "nth": 1}, "read": "text", "past": {"author": 0, "date": 0}},
          "author": {"locator": {"role": "link"}, "read": "text"}}


def story_shape(**over: Any) -> ListShape:
    return ListShape.model_validate({"items": {"role": "article"}, "fields": {**FIELDS, **over}})


def test_marking_a_story_page_anchors_its_first_paragraph_to_the_byline_it_counts_past():
    got = propose(BASE, STORY, "", single=True)
    assert got["fields"]["text"]["locator"] == {"role": "paragraph", "nth": 1}
    assert got["fields"]["text"]["past"] == {"author": 0, "date": 0}
    assert all("past" not in got["fields"][k] for k in ("title", "date", "author"))  # none found by its place


def test_the_moved_page_says_the_text_is_not_where_it_was_and_the_unchanged_one_says_nothing():
    found = listanchors.problems(MOVED, story_shape(), 1, 1)
    assert found and found[0].startswith("item 0 text: is not where it was recorded")
    assert "Tomas" not in found[0] and "summit" not in found[0]  # names fields, never a value
    assert listanchors.problems(BASE, story_shape(), 1, 1) == []


@pytest.mark.parametrize("why,outline", [
    ("the byline's name is plain text now, in the same paragraph",
     BASE.replace('- link "Tomas Brazys" [ref=f3e19] -> /people/1', "- strong: Tomas Brazys")),
    ("the date moved, the author is still in the byline", BASE.replace("      - time: 28 Nov 2026\n", "")
     + "    - time: 28 Nov 2026\n"),
    ("no field the place counted past is on the page", BASE.replace("      - time: 28 Nov 2026\n", "").replace(
        '      - link "Tomas Brazys" [ref=f3e19] -> /people/1\n', "")),
])
def test_an_anchor_that_still_holds_or_cannot_be_told_flags_nothing(why: str, outline: str):
    assert listanchors.problems(outline, story_shape(), 1, 1) == [], why


def test_a_records_count_the_outline_does_not_line_up_with_flags_nothing():
    assert listanchors.problems(MOVED, story_shape(), 1, 2) == []  # the driver found two: the outline cannot tell


def test_past_belongs_to_a_field_found_by_its_place_and_names_the_steps_own_fields():
    with pytest.raises(ValueError, match="found by its place"):
        ListShape.model_validate({"items": {"role": "article"}, "fields": {
            "text": {"locator": {"role": "paragraph"}, "read": "text", "past": {"author": 0}}}})
    with pytest.raises(ValueError, match="before the field's own"):
        ListShape.model_validate({"items": {"role": "article"}, "fields": {
            "text": {"locator": {"role": "paragraph", "nth": 1}, "read": "text", "past": {"author": 1}}}})
    flow = story_flow()
    flow["steps"][2]["steps"][1]["fields"]["text"]["past"] = {"byline": 0}
    with pytest.raises(Exception, match="past names other fields"):
        parse_definition(flow)


def test_renaming_or_dropping_a_field_follows_into_what_the_others_count_past():
    ev = {"name": "story", "fields": {k: dict(v) for k, v in FIELDS.items()}, "present": dict.fromkeys(FIELDS, 1.0)}
    out = _renamed(ev, {"author": "writer", "date": ""})
    assert out["fields"]["text"]["past"] == {"writer": 0}
    assert FIELDS["text"]["past"] == {"author": 0, "date": 0}  # the event it came from is left as it was
    assert "past" not in _renamed(ev, {"author": "", "date": ""})["fields"]["text"]


# ---------------------------------------------------------------- a run on the fake tab, Daybreak's shape

NEWS = "https://news.example"
LANE = "biz-a/news"


def site(state: dict[str, Any]) -> FakeSite:
    s = FakeSite()
    s.state = state

    def home(_s: FakeSite, _d: Any) -> El:
        items = [El("listitem", children=[El("heading", name=f"Story {i}", children=[
            El("link", name=f"Story {i}", text=f"Story {i}", attrs={"href": f"/a/{i}"})])]) for i in range(4)]
        return El("document", name="News", children=[El("main", children=[El("list", name="Latest", children=items)])])

    def story(_s: FakeSite, d: Any) -> El:
        i = int(d.url.rsplit("/", 1)[1])
        when = El("time", text=f"2026-11-{10 + i:02d}")
        paras = [El("paragraph", text=f"First paragraph of story {i}."), El("paragraph", text="More follows."),
                 El("paragraph", text="The story will be updated.")]
        if state.get("moved"):  # Daybreak's `moved`: the byline went under the text, "Written by ..."
            kids = [*paras, El("group", children=[El("strong", text=f"Written by Writer {i}"), when])]
        else:
            kids = [El("paragraph", text="By", children=[El("link", name=f"Writer {i}", text=f"Writer {i}",
                                                            attrs={"href": f"/w/{i}"}), when]), *paras]
        return El("document", name=f"Story {i}", children=[El("article", children=[
            El("heading", name=f"Story {i}", text=f"Story {i}"), *kids])])

    s.route(f"{NEWS}/", home)
    s.route(f"{NEWS}/a/*", story)
    s.refs = True
    return s


def story_flow() -> dict[str, Any]:
    fields = {k: {**v, "required": True} for k, v in FIELDS.items()}
    fields["date"]["pattern"] = r"\d"
    return {"id": "biz-a.news.read", "lane": LANE, "domain": "news.example", "effect": "read",
            "description": "The newest stories, each read.",
            "steps": [{"type": "navigate", "url": f"{NEWS}/"},
                      {"type": "extract", "save_as": "articles", "max_items": 10, "min_items": 3,
                       "items": {"role": "listitem", "within": {"role": "list", "name": "Latest"}},
                       "fields": {"url": {"locator": {"role": "link"}, "attr": "href", "format": "uri",
                                          "required": True}}},
                      {"type": "for_each", "over": "articles", "as": "item", "max_items": 3,
                       "steps": [{"type": "navigate", "url": "${vars.item.url}"},
                                 {"type": "extract", "save_as": "story", "max_items": 1, "min_items": 1,
                                  "items": {"role": "article"}, "fields": fields}]}],
            "outputs": {"stories": "story"}}


async def run(h: Harness, **kw: Any) -> Any:
    out = await h.run("biz-a.news.read", {}, **kw)
    for _ in range(20):
        await asyncio.sleep(0)
    return out


@pytest.mark.asyncio
async def test_a_first_paragraph_the_drift_shifted_is_noticed_and_found_again(tmp_path: Path):
    state: dict[str, Any] = {}
    h = Harness(tmp_path, site=site(state), services={"config": NodeConfig(home=tmp_path, rescue_accept="proven")})
    h.save(story_flow())
    base = await run(h)
    assert base.status == RunStatus.SUCCEEDED_VERIFIED, base.error  # the anchors hold on the page as recorded
    assert base.output["data"]["stories"]["items"][0]["text"] == "First paragraph of story 0."
    state["moved"] = True
    off = await run(h, rescue="off")
    assert off.status == RunStatus.FAILED and off.error["code"] == "extract_check_failed"
    assert "text: is not where it was recorded" in off.error["message"]
    r = await run(h)
    assert r.status == RunStatus.SUCCEEDED_VERIFIED, r.error
    got = r.output["data"]["stories"]["items"]
    assert [s["text"] for s in got] == [f"First paragraph of story {i}." for i in range(3)]  # not "More follows."
    assert [s["author"] for s in got] == [f"Written by Writer {i}" for i in range(3)]
    shape = r.patch["ops"][0]["shape"]["fields"]
    assert shape["text"]["locator"]["role"] == "paragraph" and not shape["text"]["locator"].get("nth")
    assert shape["author"]["locator"]["role"] == "strong" and "past" not in shape["text"]


# ---------------------------------------------------------------- d01: cards of plain boxes

MARKUP = """- main:
  - heading "Tech" [level=1]
  - generic:
""" + "".join(f"""    - generic:
      - heading [level=3]:
        - link "Story {i} in tech" [ref=e{20 + i}] -> /a/{i}
      - generic: {28 - i // 2} Nov 2026 Writer {i}
      - generic: The report number {i} opens with what happened
""" for i in range(6))


def test_a_cards_plain_box_text_is_read_out_of_the_card_so_a_date_with_its_capture_is_found_again():
    """The real browser's d01 (the outline as headless Chromium writes Daybreak's cards): the date sits in a plain
    box's own text. discover made no column of it, as a plain box inside a plain box counted as a nested repeat, so
    the list's date had nothing to match and no shape was tried; now the card's text holds it."""
    from openajar.runner.recordlists import DATE_CAPTURE
    from openajar.runner.rescue.lists import proposals
    from openajar.runner.siteapis.discover import discover
    from openajar.runner.steps import ExtractStep

    cards = [c for c in discover(MARKUP.replace("-> /", "-> https://news.example/"), "https://news.example/c/tech")[
        "candidates"] if c.get("pick") == "card"]
    assert cards and "28 Nov 2026" in cards[0]["sample"]["rows"][0]["text"]
    step = ExtractStep.model_validate({
        "type": "extract", "save_as": "stories", "max_items": 20, "min_items": 3,
        "items": {"role": "listitem", "within": {"role": "list", "name": "Latest stories"}},
        "fields": {"title": {"locator": {"role": "heading"}, "read": "text", "required": True},
                   "url": {"locator": {"role": "link"}, "attr": "href", "format": "uri", "required": True},
                   "date": {"locator": {"role": "time"}, "read": "text", "capture": DATE_CAPTURE},
                   "text_2": {"locator": {"role": "paragraph", "nth": 1}, "read": "text", "past": {"date": 0}}}})
    shape = next(s for s in proposals(step, MARKUP, "http://news.example/c/tech") if s.pick == "card")
    assert shape.items.role == "heading" and shape.items.level == 3
    assert shape.fields["date"].locator is None and shape.fields["title"].locator.role == "heading"
    # a required paragraph has no element in a card of plain boxes: no shape is guessed for it
    hard = step.model_copy(update={"fields": {**step.fields, "text_2": step.fields["text_2"].model_copy(
        update={"required": True})}})
    assert not any(s.pick == "card" for s in proposals(hard, MARKUP, "http://news.example/c/tech"))
