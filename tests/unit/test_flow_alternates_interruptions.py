"""The flow format for rescue (docs/design/rescue.md 3): `alternates` on a step, `interruptions` and
`rescue` on the flow, and `before` (steps a fix inserted). Validation, lint, effect, the YAML file."""

from __future__ import annotations

import copy

import pytest
from connector_samples import SITES, commit_op, connector, read_op

from openajar.core.errors import InvalidRequest
from openajar.core.models import Effect
from openajar.runner.connectors.compile import ConnectorInvalid, compile_connector
from openajar.runner.connectors.lint import lint_connector, param_problems, template_problems
from openajar.runner.connectors.models import Connector
from openajar.runner.connectors.steps import step_locators, step_needs, validate_step
from openajar.runner.fakes import BASE, post_flow
from openajar.runner.flowdoc import FlowVersion
from openajar.runner.flowfiles import load_yaml, readable, render, secret_problems
from openajar.runner.flows import lint, parse_definition
from openajar.runner.steps import interruption_steps, locators_of, static_path, step_at

PUBLISH = {"role": "button", "name": "Publish"}
COOKIES = {"name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
           "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all",
                                                   "within": {"role": "dialog", "name": "Cookies"}}}]}


def changed(i: int | None = None, **fields) -> dict:
    """post_flow with step i (or the flow itself) given these fields."""
    flow = post_flow()
    if i is None:
        flow.update(fields)
    else:
        flow["steps"][i] = {**flow["steps"][i], **fields}
    return flow


def refused(raw: dict, words: str) -> None:
    with pytest.raises(InvalidRequest) as e:
        parse_definition(raw)
    assert words in e.value.message, e.value.message


def read_flow(**fields) -> dict:
    return {"id": "biz-a.social.read", "lane": "biz-a/social", "effect": "read",
            "steps": [{"type": "navigate", "url": f"{BASE}/u/biz-a"},
                      {"type": "wait_for", "locator": {"role": "main"}}], **fields}


# ---------------------------------------------------------------- alternates


@pytest.mark.parametrize("i", [1 + 2, 4, 5, 7])  # click, upload, fill, the commit click
def test_an_input_step_takes_alternates(i):
    defn = parse_definition(changed(i, alternates=[PUBLISH]))
    assert step_at(defn.steps, str(i)).alternates[0].name == "Publish"


@pytest.mark.parametrize("step", [
    {"type": "wait_for", "locator": {"role": "main"}, "alternates": [{"role": "region"}]},
    {"type": "scroll_to", "locator": {"role": "main"}, "alternates": [{"role": "region"}]},
    {"type": "press", "key": "Enter", "locator": {"role": "textbox"}, "alternates": [{"role": "searchbox"}]},
    {"type": "select", "locator": {"role": "combobox"}, "option": "a", "alternates": [{"role": "listbox"}]},
    {"type": "type", "locator": {"role": "textbox"}, "text": "a", "alternates": [{"role": "searchbox"}]},
    {"type": "readback", "locator": {"role": "main"}, "condition": {"kind": "exists"},
     "alternates": [{"role": "region"}]},
])
def test_every_step_with_a_locator_takes_alternates(step):
    flow = read_flow(effect="commit")
    flow["steps"].append(step)
    defn = parse_definition(flow)
    assert len(defn.steps[-1].alternates) == 1


@pytest.mark.parametrize("step", [
    {"type": "navigate", "url": f"{BASE}/", "alternates": [PUBLISH]},
    {"type": "pause", "min_ms": 1, "max_ms": 2, "alternates": [PUBLISH]},
    {"type": "assert_identity", "expect": "x", "alternates": [PUBLISH]},
])
def test_a_step_with_no_element_to_find_takes_no_alternates(step):
    flow = read_flow()
    flow["steps"].append(step)
    refused(flow, "alternates")


def test_alternates_need_a_primary_locator():
    flow = read_flow(effect="commit")
    flow["steps"].append({"type": "press", "key": "Enter", "alternates": [PUBLISH]})
    refused(flow, "alternates need the step's own locator")


def test_at_most_four_alternates():
    parse_definition(changed(3, alternates=[{"role": "button", "name": f"P{i}"} for i in range(4)]))
    refused(changed(3, alternates=[{"role": "button", "name": f"P{i}"} for i in range(5)]), "at most 4")


def test_an_alternate_repeating_the_primary_or_another_is_refused():
    refused(changed(3, alternates=[{"role": "button", "name": "New post"}]), "same as the step's locator")
    refused(changed(3, alternates=[PUBLISH, dict(PUBLISH)]), "alternate 1 is the same as alternate 0")


def test_an_alternate_never_holds_a_snapshot_ref():
    refused(changed(3, alternates=[{"ref": "e12"}]), "snapshot refs")
    refused(changed(3, alternates=[{"css": "[ref=e12]"}]), "snapshot refs")


def test_an_alternate_names_only_declared_params():
    parse_definition(changed(3, alternates=[{"role": "button", "name": "${caption}"}]))
    refused(changed(3, alternates=[{"role": "button", "name": "${nope}"}]), "${nope} is not a declared param")


def test_an_alternate_regex_is_checked_like_the_primary():
    refused(changed(3, alternates=[{"role": "button", "name": "(", "match": "regex"}]), "invalid name regex")


def test_no_alternates_reads_and_hashes_as_before():
    plain = parse_definition(post_flow())
    assert parse_definition(changed(3, alternates=[])).content_hash() == plain.content_hash()
    assert parse_definition(changed(3, alternates=None)).content_hash() == plain.content_hash()
    assert "alternates" not in str(plain.canonical())


def test_locators_of_is_the_primary_then_the_alternates():
    step = parse_definition(changed(3, alternates=[PUBLISH])).steps[3]
    assert [loc.name for loc in locators_of(step)] == ["New post", "Publish"]
    assert locators_of(parse_definition(post_flow()).steps[0]) == []


def test_lint_reads_alternates_as_it_reads_the_primary():
    warnings = lint(parse_definition(changed(3, alternates=[{"css": ".post"}, {"role": "button", "nth": 1}])))
    assert any("step 3 alternate 0 uses a css-only locator" in w for w in warnings)
    assert any("step 3 alternate 1 picks by nth without an anchor" in w for w in warnings)


def test_a_literal_typed_into_an_alternate_that_reads_like_a_password_is_a_secret():
    flow = read_flow(effect="commit")
    flow["steps"].append({"type": "type", "locator": {"role": "textbox", "name": "Email"}, "text": "hunter2",
                          "alternates": [{"role": "textbox", "name": "Password"}]})
    assert any("looks like a password field" in p for p in secret_problems(parse_definition(flow)))


# ---------------------------------------------------------------- interruptions


def test_a_flow_takes_interruptions():
    defn = parse_definition(read_flow(interruptions=[COOKIES]))
    assert defn.interruptions[0].name == "cookie banner"
    assert [p for p, _ in interruption_steps(defn.interruptions)] == ["interruptions.0.steps.0"]
    assert [p for p, _ in defn.all_steps()] == ["0", "1", "interruptions.0.steps.0"]


def test_iter_steps_leaves_interruptions_out_so_main_paths_never_move():
    with_int = parse_definition(read_flow(interruptions=[COOKIES]))
    assert [p for p, _ in with_int.iter_steps()] == [p for p, _ in parse_definition(read_flow()).iter_steps()]


@pytest.mark.parametrize(("bad", "words"), [
    ({"steps": [{"type": "type", "locator": {"role": "textbox"}, "text": "x"}]}, "only click, press, wait_for and pause"),
    ({"steps": [{"type": "navigate", "url": f"{BASE}/"}]}, "only click, press, wait_for and pause"),
    ({"steps": [{"type": "wait_for", "locator": {"role": "main"}, "save_as": "x"}]}, "saves nothing"),
    ({"steps": [{"type": "click", "locator": {"role": "button"}, "writes": True,
                 "readback": {"condition": {"kind": "exists"}}}]}, "writes nothing"),
    ({"steps": []}, "at least 1"),
    ({"steps": [{"type": "pause", "min_ms": 1, "max_ms": 2}] * 5}, "at most 4"),
    ({"name": ""}, "name"),
    ({"name": "two\nlines"}, "name"),
    ({"when": {"ref": "e3"}}, "snapshot refs"),
])
def test_an_interruption_only_dismisses(bad, words):
    refused(read_flow(interruptions=[{**COOKIES, **bad}]), words)


def test_at_most_eight_interruptions_with_unique_names():
    many = [{**COOKIES, "name": f"popup {i}"} for i in range(8)]
    parse_definition(read_flow(interruptions=many))
    refused(read_flow(interruptions=[*many, {**COOKIES, "name": "one more"}]), "at most 8")
    refused(read_flow(interruptions=[COOKIES, copy.deepcopy(COOKIES)]), "named 'cookie banner' twice")


def test_an_interruption_names_only_declared_params():
    refused(read_flow(interruptions=[{**COOKIES, "when": {"role": "dialog", "name": "${who}"}}]),
            "${who} is not a declared param")
    bad_step = {**COOKIES, "steps": [{"type": "click", "locator": {"role": "button", "name": "${who}"}}]}
    refused(read_flow(interruptions=[bad_step]), "${who} is not a declared param")


def test_an_interruptions_click_counts_toward_the_effect():
    defn = parse_definition(read_flow(interruptions=[COOKIES]))
    assert defn.effective_effect(owner_saved=False) == (Effect.COMMIT, "step interruptions.0.steps.0 (click)")
    vouched = copy.deepcopy(COOKIES)
    vouched["steps"][0]["publishes"] = False
    defn = parse_definition(read_flow(interruptions=[vouched]))
    assert defn.effective_effect(owner_saved=True)[0] == Effect.DRAFT
    assert defn.effective_effect(owner_saved=False)[0] == Effect.COMMIT  # an agent's mark counts for nothing
    fv = FlowVersion(definition=defn, version=defn.content_hash())
    assert fv.effect == Effect.COMMIT and "interruptions.0.steps.0" in (fv.effect_reason or "")


def test_lint_reads_an_interruptions_locators():
    noisy = {**COOKIES, "when": {"css": ".cookie"}}
    warnings = lint(parse_definition(read_flow(interruptions=[noisy])))
    assert any("interruption 'cookie banner' uses a css-only locator" in w for w in warnings)


def test_no_interruptions_reads_and_hashes_as_before():
    plain = parse_definition(read_flow())
    assert parse_definition(read_flow(interruptions=[])).content_hash() == plain.content_hash()
    assert parse_definition(read_flow(interruptions=None)).content_hash() == plain.content_hash()


# ---------------------------------------------------------------- rescue


@pytest.mark.parametrize("mode", ["off", "caller", "pilot"])
def test_a_flow_says_who_may_rescue_it(mode):
    defn = parse_definition(read_flow(rescue=mode))
    assert defn.rescue == mode and defn.canonical()["rescue"] == mode
    assert defn.content_hash() != parse_definition(read_flow()).content_hash()


def test_rescue_is_one_of_three_or_the_nodes_default():
    refused(read_flow(rescue="always"), "rescue")
    defn = parse_definition(read_flow())
    assert defn.rescue is None and "rescue" not in defn.canonical()


# ---------------------------------------------------------------- before (inserted steps)


def test_steps_inserted_before_a_step_keep_every_path():
    flow = post_flow()
    flow["steps"][3]["before"] = [{"type": "click", "locator": {"role": "button", "name": "Not now"}},
                                  {"type": "pause", "min_ms": 10, "max_ms": 20}]
    defn = parse_definition(flow)
    paths = [p for p, _ in defn.iter_steps()]
    assert paths[:6] == ["0", "1", "2", "3.before.0", "3.before.1", "3"]
    assert [p for p in paths if ".before." not in p] == [p for p, _ in parse_definition(post_flow()).iter_steps()]
    assert step_at(defn.steps, "3.before.0").locator.name == "Not now"
    assert step_at(defn.steps, "3").locator.name == "New post"


def test_inserted_steps_in_a_loop_keep_their_paths_in_the_journal():
    flow = {"id": "biz-a.social.loop", "lane": "biz-a/social", "connector": None,
            "steps": [{"type": "wait_for", "state": "any", "locator": {"role": "article"}, "save_as": "posts"},
                      {"type": "for_each", "over": "posts", "as": "post", "max_items": 3,
                       "steps": [{"type": "scroll_to", "locator": {"role": "article"},
                                  "before": [{"type": "wait_for", "locator": {"role": "main"}}]}]}]}
    defn = parse_definition(flow)
    assert "1.steps.0.before.0" in [p for p, _ in defn.iter_steps()]
    assert static_path("1.each2.0.before.0") == "1.steps.0.before.0"
    assert step_at(defn.steps, "1.each2.0.before.0").type == "wait_for"


def test_an_input_inserted_inside_a_loop_is_refused_like_any_input_there():
    flow = {"id": "biz-a.social.loop", "lane": "biz-a/social",
            "steps": [{"type": "wait_for", "state": "any", "locator": {"role": "article"}, "save_as": "posts"},
                      {"type": "for_each", "over": "posts", "as": "post", "max_items": 3,
                       "steps": [{"type": "scroll_to", "locator": {"role": "article"},
                                  "before": [{"type": "click", "locator": {"role": "button"}}]}]}]}
    refused(flow, "no input steps inside for_each (step 0.before.0 is click)")


@pytest.mark.parametrize(("before", "words"), [
    ([{"type": "fill", "locator": {"role": "textbox"}, "text": "x"}], "only click, press, wait_for and pause"),
    ([{"type": "pause", "min_ms": 1, "max_ms": 2, "before": [{"type": "pause", "min_ms": 1, "max_ms": 2}]}],
     "inserts nothing before itself"),
    ([{"type": "pause", "min_ms": 1, "max_ms": 2}] * 11, "at most 10"),
])
def test_what_may_be_inserted(before, words):
    refused(changed(3, before=before), words)


def test_an_inserted_click_counts_toward_the_effect():
    flow = read_flow()
    flow["steps"][1]["before"] = [{"type": "click", "locator": {"role": "button", "name": "Continue"}}]
    defn = parse_definition(flow)
    assert defn.effective_effect(owner_saved=False) == (Effect.COMMIT, "step 1.before.0 (click)")


def test_no_before_reads_and_hashes_as_before():
    assert parse_definition(changed(3, before=[])).content_hash() == parse_definition(post_flow()).content_hash()


# ---------------------------------------------------------------- the YAML file


def everything() -> dict:
    flow = post_flow(rescue="caller", interruptions=[COOKIES])
    flow["steps"][3] = {**flow["steps"][3], "alternates": [PUBLISH],
                        "before": [{"type": "press", "key": "Escape"}]}
    return flow


def test_the_new_fields_round_trip_through_the_file_byte_for_byte():
    defn = parse_definition(everything())
    text = render(defn)
    again = parse_definition(load_yaml(text, "rendered"))
    assert again.content_hash() == defn.content_hash()
    assert render(again) == text


def test_the_file_puts_the_new_fields_in_a_fixed_place():
    data = readable(parse_definition(everything()))
    keys = list(data)
    assert keys.index("rescue") == keys.index("effect") + 1
    assert keys.index("interruptions") == keys.index("steps") + 1
    step = list(data["steps"][3])
    assert step.index("alternates") == step.index("locator") + 1
    assert step[-1] == "before"
    assert data["interruptions"][0]["steps"][0]["type"] == "click"  # a step keeps its type inside one
    assert list(data["interruptions"][0]) == ["name", "when", "steps"]
    assert "match" not in str(data["steps"][3]["alternates"])  # defaults left out, as for the primary


# ---------------------------------------------------------------- connectors


def commit_connector(**share_fields) -> dict:
    op = commit_op()
    share = next(s for s in op["steps"] if s.get("label") == "share")
    share.update(share_fields)
    return connector({"post_photo": op})


def issues(doc: dict) -> list[str]:
    return [str(i) for i in lint_connector(Connector.model_validate(doc), sites=SITES)]


def test_a_connector_step_takes_alternates_and_the_compiled_flow_keeps_them():
    op = read_op()
    op["steps"][3]["alternates"] = [{"role": "feed", "within": {"role": "main"}}]
    validate_step(op["steps"][3])
    assert ("alternate 0", op["steps"][3]["alternates"][0]) in step_locators(op["steps"][3])
    compiled = compile_connector(connector({"profile_summary": op}), sites=SITES).operations["profile_summary"]
    assert compiled.flow is not None and compiled.flow.steps[3].alternates[0].role == "feed"


def test_a_commit_steps_alternates_need_a_structural_locator_as_its_primary_does():
    good = {"role": "button", "names": {"en": "Post", "lt": "Skelbti"}, "within": {"role": "dialog"}}
    assert not [i for i in issues(commit_connector(alternates=[good])) if "alternate" in i]
    bad = issues(commit_connector(alternates=[{"role": "button", "names": {"en": "Post", "lt": "Skelbti"}}]))
    assert any("steps.5 alternate 0" in i and "structural" in i for i in bad)


def test_a_connector_alternate_obeys_the_names_rule():
    bad = issues(commit_connector(alternates=[{"role": "button", "names": {"en": "Post"}, "within": {"role": "dialog"}}]))
    assert any("alternate 0" in i and "names has no entry for lt" in i for i in bad)


def test_a_connector_alternate_names_only_declared_params():
    op = read_op()
    op["steps"][3]["alternates"] = [{"role": "feed", "attr": {"name": "data-id", "equals": "${nope}"}}]
    problems = template_problems(Connector.model_validate(connector({"profile_summary": op})).operations["profile_summary"])
    assert any("alternate 0: ${nope} is not a declared param" in p for p in problems)


def test_a_site_api_alternate_takes_no_param():
    op = Connector.model_validate(connector({"profile_summary": read_op()})).operations["profile_summary"]
    op.steps[3]["alternates"] = [{"role": "feed", "name": "${acts_as_id}"}]
    assert any("alternate 0" in where for where, _ in param_problems(op))


def test_an_alternate_with_an_extension_needs_that_capability():
    step = {"type": "click", "locator": {"role": "button"},
            "alternates": [{"role": "button", "attr": {"name": "type", "equals": "submit"}}]}
    assert {"locator:attr", "action:alternates"} <= step_needs(step)


def test_a_connector_step_has_no_before():
    with pytest.raises(ValueError, match="before"):
        validate_step({"type": "wait_for", "locator": {"role": "main"},
                       "before": [{"type": "pause", "min_ms": 1, "max_ms": 2}]})
    op = read_op()
    op["steps"][3]["before"] = [{"type": "pause", "min_ms": 1, "max_ms": 2}]
    with pytest.raises(ConnectorInvalid):
        compile_connector(connector({"profile_summary": op}), sites=SITES)
