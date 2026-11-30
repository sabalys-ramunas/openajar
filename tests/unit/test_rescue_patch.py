"""Patches (openajar.runner.rescue.patch, docs/design/rescue.md 5.1): the five operations, apply (pure,
and no path ever moves), its refusals, rebase, what a fix may change, and when a person says yes."""

from __future__ import annotations

import copy
import itertools

import pytest
from connector_samples import SITES, commit_op, connector

from openajar.core.models import Effect
from openajar.runner.connectors.compile import compile_connector
from openajar.runner.fakes import BASE, post_flow
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flows import parse_definition
from openajar.runner.rescue.patch import (
    Patch,
    PatchRefused,
    apply,
    apply_patch,
    check_fix_scope,
    dedupe_key,
    is_removed,
    parse_ops,
    parse_patch,
    rebase,
    touches_publishing_step,
)
from openajar.runner.steps import step_at

PUBLISH = {"role": "button", "name": "Publish"}
COOKIES = {"name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
           "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all",
                                                   "within": {"role": "dialog", "name": "Cookies"}}}]}
NOT_NOW = {"type": "click", "locator": {"role": "button", "name": "Not now"}}


def post() -> FlowDefinition:
    """0 navigate, 1 wait_for (saves posts_before), 2 navigate, 3 click New post, 4 upload, 5 fill
    (inline readback), 6 pause, 7 click Share (writes), 8 readback."""
    return parse_definition(post_flow())


def nested() -> FlowDefinition:
    return parse_definition({
        "id": "biz-a.social.nested", "lane": "biz-a/social", "effect": "commit",
        "params": {"type": "object", "properties": {"quick": {"type": "boolean"}}},
        "steps": [
            {"type": "navigate", "url": f"{BASE}/"},
            {"type": "wait_for", "state": "any", "locator": {"role": "article"}, "save_as": "posts"},
            {"type": "branch", "if": {"param": "quick", "equals": True},
             "then": [{"type": "click", "locator": {"role": "button", "name": "Quick"}}],
             "else": [{"type": "wait_for", "locator": {"role": "main"}}]},
            {"type": "for_each", "over": "posts", "as": "post", "max_items": 3,
             "steps": [{"type": "scroll_to", "locator": {"role": "article"}},
                       {"type": "wait_for", "locator": {"role": "link", "within": {"role": "article"}}}]},
        ]})


def refused(reason: str, definition: FlowDefinition, ops: list, words: str = "") -> PatchRefused:
    with pytest.raises(PatchRefused) as e:
        apply(definition, ops)
    assert e.value.reason == reason, e.value.message
    assert words in e.value.message, e.value.message
    return e.value


def paths(definition: FlowDefinition) -> list[str]:
    return [p for p, _ in definition.iter_steps()]


# ---------------------------------------------------------------- each operation


def test_set_locator_replaces_the_primary():
    out = apply(post(), [{"op": "set_locator", "path": "3", "locator": PUBLISH}])
    assert out.steps[3].locator.name == "Publish" and out.steps[3].alternates is None
    assert paths(out) == paths(post())


def test_set_locator_takes_the_new_primary_out_of_the_alternates():
    with_alt = apply(post(), [{"op": "add_alternate", "path": "3", "locator": PUBLISH}])
    out = apply(with_alt, [{"op": "set_locator", "path": "3", "locator": PUBLISH}])
    assert out.steps[3].locator.name == "Publish" and out.steps[3].alternates is None
    assert out.content_hash() == apply(post(), [{"op": "set_locator", "path": "3", "locator": PUBLISH}]).content_hash()


@pytest.mark.parametrize(("flow", "path"), [(post, "3"), (post, "7"), (nested, "2.then.0"), (nested, "2.else.0"),
                                            (nested, "3.steps.1")])
def test_add_alternate_goes_after_the_primary_at_any_depth(flow, path):
    out = apply(flow(), [{"op": "add_alternate", "path": path, "locator": PUBLISH},
                         {"op": "add_alternate", "path": path, "locator": {"role": "link", "name": "Publish"}}])
    step = step_at(out.steps, path)
    assert [a.role for a in step.alternates] == ["button", "link"]
    assert step.locator == step_at(flow().steps, path).locator


def test_add_interruption_goes_at_the_end():
    one = apply(post(), [{"op": "add_interruption", "interruption": COOKIES}])
    two = apply(one, [{"op": "add_interruption", "interruption": {**COOKIES, "name": "tour"}}])
    assert [i.name for i in two.interruptions] == ["cookie banner", "tour"]
    assert paths(two) == paths(post())


@pytest.mark.parametrize(("flow", "path"), [(post, "7"), (nested, "2.then.0"), (nested, "3.steps.1")])
def test_insert_steps_go_before_the_step_and_move_no_path(flow, path):
    wait = {"type": "wait_for", "locator": {"role": "dialog"}}
    out = apply(flow(), [{"op": "insert_steps", "path": path, "steps": [wait]},
                         {"op": "insert_steps", "path": path, "steps": [{"type": "pause", "min_ms": 5, "max_ms": 9}]}])
    assert [p for p in paths(out) if ".before." not in p] == paths(flow())
    assert step_at(out.steps, f"{path}.before.0").type == "wait_for"
    assert step_at(out.steps, f"{path}.before.1").type == "pause"  # a later insert goes to the end
    assert step_at(out.steps, path).type == step_at(flow().steps, path).type
    order = paths(out)
    assert order.index(f"{path}.before.1") + 1 == order.index(path)  # they run right before it


def test_a_run_that_journaled_steps_0_to_6_goes_on_after_an_insert_before_7():
    journaled = {p: step_at(post().steps, p).type for p in map(str, range(7))}
    out = apply(post(), [{"op": "insert_steps", "path": "7", "steps": [NOT_NOW]}])
    assert {p: step_at(out.steps, p).type for p in journaled} == journaled
    assert paths(out)[7:9] == ["7.before.0", "7"]


@pytest.mark.parametrize(("flow", "path"), [(post, "6"), (nested, "2.else.0"), (nested, "3.steps.0")])
def test_remove_step_leaves_a_removed_pause_in_its_place(flow, path):
    old = step_at(flow().steps, path)
    out = apply(flow(), [{"op": "remove_step", "path": path}])
    step = step_at(out.steps, path)
    waited = old.timeout_ms if old.type == "wait_for" else 0  # a removed wait waits its timeout (D7.5, T11)
    assert is_removed(step) and step.min_ms == step.max_ms == waited and step.label.startswith("removed: ")
    assert paths(out) == paths(flow())


def test_a_removed_step_keeps_what_was_inserted_before_it():
    out = apply(nested(), [{"op": "insert_steps", "path": "2.else.0", "steps": [NOT_NOW]},
                           {"op": "remove_step", "path": "2.else.0"}])
    assert is_removed(step_at(out.steps, "2.else.0"))
    assert step_at(out.steps, "2.else.0.before.0").locator.name == "Not now"


def test_an_inserted_step_can_be_relocated_or_removed_later():
    once = apply(post(), [{"op": "insert_steps", "path": "7", "steps": [NOT_NOW, {"type": "pause", "min_ms": 1,
                                                                                    "max_ms": 2}]}])
    out = apply(once, [{"op": "add_alternate", "path": "7.before.0", "locator": {"role": "button", "name": "Later"}},
                       {"op": "remove_step", "path": "7.before.1"}])
    assert step_at(out.steps, "7.before.0").alternates[0].name == "Later"
    assert is_removed(step_at(out.steps, "7.before.1"))


def test_a_journal_path_names_the_definitions_step():
    ops = parse_ops([{"op": "add_alternate", "path": "3.each2.1", "locator": PUBLISH}])
    assert ops[0].path == "3.steps.1"


# ---------------------------------------------------------------- refusals


@pytest.mark.parametrize("path", ["9", "3.then.0", "2.steps.0", "3.steps.5", "7.before.0"])
def test_a_path_with_no_step_is_refused(path):
    flow = nested if path.startswith(("2.", "3.steps")) else post
    refused("bad_path", flow(), [{"op": "add_alternate", "path": path, "locator": PUBLISH}], "has no step")


@pytest.mark.parametrize("path", ["", "a", "3.int0.1", "3..1", "3.then", "-1"])
def test_a_path_that_is_not_a_step_path_is_invalid(path):
    refused("invalid", post(), [{"op": "remove_step", "path": path}], "not a step path")


@pytest.mark.parametrize(("op", "words"), [
    ({"op": "set_locator", "path": "0", "locator": PUBLISH}, "has no locator a fix can change"),
    ({"op": "add_alternate", "path": "8", "locator": PUBLISH}, "proves the run"),
    ({"op": "add_alternate", "path": "1", "locator": PUBLISH}, "proves the run"),
    ({"op": "remove_step", "path": "3"}, "a fix removes only a wait_for, a scroll_to or a pause"),
    ({"op": "remove_step", "path": "0"}, "a fix removes only"),
    ({"op": "remove_step", "path": "8"}, "a fix removes only"),
    ({"op": "remove_step", "path": "1"}, "saves 'posts_before'"),
])
def test_an_operation_the_step_cannot_take_is_refused(op, words):
    refused("wrong_step", post(), [op], words)


def test_a_press_without_a_locator_gets_none_from_a_fix():
    flow = post_flow()
    flow["steps"].insert(7, {"type": "press", "key": "Enter"})
    refused("wrong_step", parse_definition(flow), [{"op": "set_locator", "path": "7", "locator": PUBLISH}])


def test_steps_are_inserted_only_before_a_step_of_the_flows_own():
    once = apply(post(), [{"op": "insert_steps", "path": "7", "steps": [NOT_NOW]}])
    refused("wrong_step", once, [{"op": "insert_steps", "path": "7.before.0", "steps": [NOT_NOW]}],
            "inserted only before a step of the flow's own")


def test_removing_twice_is_refused():
    once = apply(post(), [{"op": "remove_step", "path": "6"}])
    refused("wrong_step", once, [{"op": "remove_step", "path": "6"}], "removed already")


@pytest.mark.parametrize("ops", [
    [{"op": "add_alternate", "path": "3", "locator": {"role": "button", "name": "New post"}}],
    [{"op": "set_locator", "path": "3", "locator": {"role": "button", "name": "New post", "match": "exact"}}],
    [{"op": "add_alternate", "path": "3", "locator": PUBLISH}, {"op": "add_alternate", "path": "3", "locator": PUBLISH}],
    [{"op": "add_interruption", "interruption": COOKIES}, {"op": "add_interruption", "interruption": COOKIES}],
])
def test_what_is_there_already_is_refused(ops):
    refused("duplicate", post(), ops)


def test_limits():
    alts = [{"op": "add_alternate", "path": "3", "locator": {"role": "button", "name": f"P{i}"}} for i in range(5)]
    refused("limit", post(), alts, "4 alternates")
    ints = [{"op": "add_interruption", "interruption": {**COOKIES, "name": f"popup {i}"}} for i in range(9)]
    refused("limit", post(), ints, "at most 8 interruptions")
    pauses = [{"type": "pause", "min_ms": 1, "max_ms": 2}] * 6
    refused("limit", post(), [{"op": "insert_steps", "path": "3", "steps": pauses}] * 2, "at most 10 steps")
    refused("limit", post(), [{"op": "remove_step", "path": "6"}] * 21, "at most 20 operations")


@pytest.mark.parametrize(("ops", "words"), [
    ([], "at least one operation"),
    ("remove", "list of operations"),
    ([{"op": "rename_step", "path": "3"}], "invalid patch operation"),
    ([{"op": "add_alternate", "path": "3", "locator": {"ref": "e12"}}], "snapshot refs"),
    ([{"op": "insert_steps", "path": "3", "steps": [{"type": "fill", "locator": {"role": "textbox"}, "text": "x"}]}],
     "only click, press, wait_for and pause"),
    ([{"op": "add_alternate", "path": "3", "locator": {"role": "button", "name": "${nope}"}}],
     "${nope} is not a declared param"),
    ([{"op": "insert_steps", "path": "3.steps.0", "steps": [NOT_NOW]}], ""),
])
def test_what_is_not_a_valid_patch_or_flow_is_invalid(ops, words):
    flow = nested() if ops and isinstance(ops, list) and ops[0].get("path") == "3.steps.0" else post()
    refused("invalid", flow, ops, words)


def test_an_input_inserted_into_a_loop_is_refused_as_the_flow_check_refuses_it():
    e = refused("invalid", nested(), [{"op": "insert_steps", "path": "3.steps.0", "steps": [NOT_NOW]}])
    assert "no input steps inside for_each" in e.message


def test_every_refusal_has_a_known_reason():
    with pytest.raises(ValueError, match="unknown patch refusal reason"):
        PatchRefused("nope", "x")
    assert PatchRefused("invalid", "x").code == "invalid"  # no new wire code


def test_apply_patch_refuses_another_version():
    defn = post()
    patch = {"flow": defn.id, "base": defn.content_hash(), "ops": [{"op": "remove_step", "path": "6"}]}
    assert is_removed(apply_patch(defn, patch).steps[6])
    with pytest.raises(PatchRefused) as e:
        apply_patch(defn, {**patch, "base": "sha256:0000000000000000"})
    assert e.value.reason == "wrong_base" and "rebase it first" in e.value.message
    with pytest.raises(PatchRefused) as e:
        apply_patch(defn, {**patch, "flow": "biz-a.other"})
    assert e.value.reason == "wrong_base"


# ---------------------------------------------------------------- compiled connector flows


@pytest.fixture(scope="module")
def connector_flow() -> FlowDefinition:
    """0 navigate, 1 assert_identity, 2 click New post, 3 upload, 4 fill, 5 preflight, 6 click share."""
    flow = compile_connector(connector({"post_photo": commit_op()}), sites=SITES).operations["post_photo"].flow
    assert flow is not None and flow.steps[5].type == "preflight" and flow.steps[6].label == "share"
    return flow


def test_a_connector_commit_paths_new_locator_needs_a_structural_part(connector_flow):
    refused("connector_rule", connector_flow, [{"op": "add_alternate", "path": "6", "locator": PUBLISH}],
            "structural")
    ok = {"role": "button", "names": {"en": "Post", "lt": "Skelbti"}, "within": {"role": "dialog"}}
    assert apply(connector_flow, [{"op": "add_alternate", "path": "6", "locator": ok}]).steps[6].alternates


def test_a_connector_locator_with_nth_needs_an_anchor(connector_flow):
    refused("connector_rule", connector_flow,
            [{"op": "add_alternate", "path": "2", "locator": {"role": "button", "nth": 1}}], "nth without an anchor")


def test_an_input_added_to_a_connector_flow_publishes_nothing(connector_flow):
    click = {"type": "click", "locator": {"role": "button", "within": {"role": "dialog"}}}
    refused("connector_rule", connector_flow, [{"op": "insert_steps", "path": "2", "steps": [click]}],
            '"publishes": false')
    out = apply(connector_flow, [{"op": "insert_steps", "path": "2", "steps": [{**click, "publishes": False}]}])
    assert out.steps[2].before[0].publishes is False


def test_nothing_goes_between_the_preflight_and_the_commit(connector_flow):
    refused("wrong_step", connector_flow, [{"op": "insert_steps", "path": "6", "steps": [NOT_NOW]}],
            "nothing goes between them")


# ---------------------------------------------------------------- rebase


def patch_for(defn: FlowDefinition, ops: list) -> Patch:
    return parse_patch({"flow": defn.id, "base": defn.content_hash(), "ops": ops})


def test_rebase_onto_a_version_that_kept_the_steps():
    old = post()
    newer = parse_definition(post_flow(description="Now with a description."))
    patch = patch_for(old, [{"op": "add_alternate", "path": "3", "locator": PUBLISH},
                            {"op": "insert_steps", "path": "7", "steps": [NOT_NOW]}])
    moved = rebase(patch, old, newer)
    assert moved.base == newer.content_hash() and moved.ops == patch.ops
    assert apply_patch(newer, moved).steps[3].alternates[0].name == "Publish"
    assert rebase(patch, old, old) == patch


def test_rebase_refuses_when_the_addressed_step_changed():
    old = post()
    flow = post_flow()
    flow["steps"][3]["locator"] = {"role": "button", "name": "Create"}
    patch = patch_for(old, [{"op": "add_alternate", "path": "3", "locator": PUBLISH}])
    with pytest.raises(PatchRefused) as e:
        rebase(patch, old, parse_definition(flow))
    assert e.value.reason == "rebase_conflict" and 'button "Create"' in e.value.message


def test_rebase_refuses_when_steps_moved():
    old = post()
    flow = post_flow()
    flow["steps"].insert(1, {"type": "pause", "min_ms": 1, "max_ms": 2})
    patch = patch_for(old, [{"op": "remove_step", "path": "6"}])  # the pause; in the newer one, the upload
    with pytest.raises(PatchRefused) as e:
        rebase(patch, old, parse_definition(flow))
    assert e.value.reason == "rebase_conflict"


def test_rebase_checks_a_path_the_patch_made_against_the_newer_version():
    old = post()
    flow = post_flow()
    flow["steps"][7]["before"] = [{"type": "wait_for", "locator": {"role": "dialog"}}]
    patch = patch_for(old, [{"op": "insert_steps", "path": "7", "steps": [NOT_NOW]},
                            {"op": "add_alternate", "path": "7.before.0", "locator": {"role": "button", "name": "Later"}}])
    with pytest.raises(PatchRefused) as e:
        rebase(patch, old, parse_definition(flow))
    assert e.value.reason == "rebase_conflict" and "7.before.0" in e.value.message


def test_rebase_refuses_a_result_that_no_longer_fits():
    old = post()
    newer = parse_definition(post_flow(interruptions=[COOKIES]))
    with pytest.raises(PatchRefused) as e:
        rebase(patch_for(old, [{"op": "add_interruption", "interruption": COOKIES}]), old, newer)
    assert e.value.reason == "rebase_conflict" and "cookie banner" in e.value.message


def test_rebase_refuses_a_patch_for_another_version_or_flow():
    old = post()
    patch = patch_for(old, [{"op": "remove_step", "path": "6"}])
    with pytest.raises(PatchRefused) as e:
        rebase(patch, parse_definition(post_flow(title="Other")), old)
    assert e.value.reason == "wrong_base"
    with pytest.raises(PatchRefused) as e:
        rebase(patch, old, parse_definition(post_flow(id="biz-a.social.other")))
    assert e.value.reason == "rebase_conflict"


# ---------------------------------------------------------------- what a fix may change


def scope_refused(after: dict, before: dict | None = None, words: str = "") -> None:
    with pytest.raises(PatchRefused) as e:
        check_fix_scope(parse_definition(before or post_flow()), parse_definition(after))
    assert e.value.reason == "out_of_scope", e.value.message
    assert words in e.value.message, e.value.message


def edited(edit) -> dict:
    flow = post_flow()
    edit(flow)
    return flow


@pytest.mark.parametrize(("edit", "words"), [
    (lambda f: f["params"]["properties"].update(extra={"type": "string"}), "params"),
    (lambda f: f.update(lane="biz-b/social"), "lane"),
    (lambda f: f.update(effect="draft"), "effect"),
    (lambda f: f.update(domain="other.example"), "domain"),
    (lambda f: f.update(rescue="off"), "rescue"),
    (lambda f: f.update(title="Another title"), "title"),
    (lambda f: f["steps"][0].update(url=f"{BASE}/elsewhere"), "url of step 0"),
    (lambda f: f["steps"][5].update(param="image"), "param of step 5"),
    (lambda f: f["steps"][5]["readback"]["condition"].update(equals="x"), "readback of step 5"),
    (lambda f: f["steps"][8]["condition"].update(changed_by=2), "condition of step 8"),
    (lambda f: f["steps"][8]["locator"].update(role="feed"), "locator of step 8"),
    (lambda f: f["steps"][1]["locator"].update(role="feed"), "locator of step 1"),
    (lambda f: f["steps"][7].update(writes=False), "writes of step 7"),
    (lambda f: f["steps"][3].update(publishes=False), "publishes of step 3"),
    (lambda f: f["steps"].insert(3, {"type": "pause", "min_ms": 1, "max_ms": 2}), "takes one out"),
    (lambda f: f["steps"].pop(6), "takes one out"),
    (lambda f: f["steps"].__setitem__(3, {"type": "pause", "min_ms": 0, "max_ms": 0, "label": "removed: x"}),
     "step 3 (click) cannot be removed"),
    (lambda f: f["steps"].__setitem__(6, {"type": "wait_for", "locator": {"role": "main"}}), "make it a wait_for"),
])
def test_a_fix_changes_nothing_but_where_steps_find_things(edit, words):
    scope_refused(edited(edit), words=words)


def test_a_fix_changes_no_typed_value():
    flow = post_flow()
    flow["steps"][5] = {"type": "type", "locator": {"role": "textbox"}, "text": "hello"}
    after = copy.deepcopy(flow)
    after["steps"][5]["text"] = "goodbye"
    scope_refused(after, flow, "text of step 5")


def test_a_fix_changes_no_preflight_and_no_identity_check():
    flow = post_flow()
    flow["steps"].insert(7, {"type": "preflight", "checks": [{"kind": "count", "locator": {"role": "img"}, "equals": 1}]})
    flow["steps"].insert(1, {"type": "assert_identity", "source": "url", "pattern": "/u/([a-z-]+)", "expect": "biz-a"})
    after = copy.deepcopy(flow)
    after["steps"][8]["checks"][0]["equals"] = 2
    scope_refused(after, flow, "checks of step 8")
    after = copy.deepcopy(flow)
    after["steps"][1]["pattern"] = "/p/([a-z-]+)"
    scope_refused(after, flow, "pattern of step 1")


def test_a_fix_never_changes_or_removes_an_interruption():
    before = post_flow(interruptions=[COOKIES])
    scope_refused(post_flow(), before, "never changes or removes one")
    scope_refused(post_flow(interruptions=[{**COOKIES, "when": {"role": "alertdialog"}}]), before)
    check_fix_scope(parse_definition(before), parse_definition(post_flow(interruptions=[COOKIES, {**COOKIES,
                                                                                                    "name": "tour"}])))


def test_a_fix_never_takes_out_or_changes_an_inserted_step():
    before = edited(lambda f: f["steps"][3].update(before=[NOT_NOW]))
    scope_refused(post_flow(), before, "never takes out a step inserted before step 3")
    scope_refused(edited(lambda f: f["steps"][3].update(before=[{**NOT_NOW, "key": "Escape", "type": "press"}])), before,
                  "make it a press")


def test_what_a_fix_may_change_passes():
    before = post()
    after = apply(before, [{"op": "set_locator", "path": "3", "locator": PUBLISH},
                           {"op": "add_alternate", "path": "7", "locator": {"role": "button", "name": "Post"}},
                           {"op": "insert_steps", "path": "7", "steps": [NOT_NOW]},
                           {"op": "remove_step", "path": "6"},
                           {"op": "add_interruption", "interruption": COOKIES}])
    check_fix_scope(before, after)


# ---------------------------------------------------------------- who has to say yes


def test_a_step_whose_own_readback_reads_its_target_may_be_relocated_and_a_readback_step_never():
    """Review R5: the fill at step 5 proves itself with a readback that has no locator, so it reads the step's own
    target. Since round 6 it may be relocated (D7.2 reads that readback before the step acts, and it proves the run
    only when it names what the run entered); a readback step, which is the proof, never is."""
    from openajar.runner.rescue.brief import fixes_for

    for op in ("set_locator", "add_alternate"):
        apply(post(), [{"op": op, "path": "5", "locator": {"role": "textbox", "name": "Caption"}}])
    assert "relocate" in fixes_for(post().steps[5], "5")
    readback = next(str(i) for i, s in enumerate(post().steps) if s.type == "readback")
    refused("wrong_step", post(), [{"op": "set_locator", "path": readback, "locator": {"role": "main"}}],
            "proves the run")


def test_a_patch_says_when_it_touches_a_step_that_may_publish():
    defn = post()
    assert touches_publishing_step(defn, [{"op": "add_alternate", "path": "7", "locator": PUBLISH}], False)
    assert touches_publishing_step(defn, [{"op": "insert_steps", "path": "7", "steps": [NOT_NOW]}], False)
    assert not touches_publishing_step(defn, [{"op": "remove_step", "path": "6"}], False)
    # review R1: a click the patch adds may publish too, whatever the flow's effect already is (the
    # interruption's Reject all; before, only the step a patch addressed counted)
    assert touches_publishing_step(defn, [{"op": "add_interruption", "interruption": COOKIES}], False)
    assert touches_publishing_step(defn, [{"op": "insert_steps", "path": "6", "steps": [NOT_NOW]}], False)
    wait = {"type": "wait_for", "locator": {"role": "dialog", "name": "Cookies"}, "state": "gone"}
    assert not touches_publishing_step(defn, [{"op": "insert_steps", "path": "6", "steps": [wait]}], False)


def test_an_added_click_on_a_connector_flow_is_held_by_its_commit_scope():
    """On a compiled connector flow the node marks an added click publishes: false (the egress guard holds
    the run to its one commit request), and only there does that mark count."""
    marked = {**NOT_NOW, "publishes": False}
    plain = post()
    assert touches_publishing_step(plain, [{"op": "insert_steps", "path": "6", "steps": [marked]}], True)
    connector = plain.model_copy(update={"connector": {"commit": {"step": "share"}}})
    assert not touches_publishing_step(connector, [{"op": "insert_steps", "path": "6", "steps": [marked]}], False)
    assert touches_publishing_step(connector, [{"op": "insert_steps", "path": "6", "steps": [NOT_NOW]}], False)


@pytest.mark.parametrize("key", ["x", "Control+V", "Shift+Insert", "Meta+v", "a"])
def test_an_added_press_never_types_or_pastes(key):
    with pytest.raises(PatchRefused, match="never enters text|would enter text"):
        apply(post(), [{"op": "insert_steps", "path": "6", "steps": [{"type": "press", "key": key}]}])
    with pytest.raises(PatchRefused, match="would enter text"):
        apply(post(), [{"op": "add_interruption", "interruption": {**COOKIES, "steps": [{"type": "press", "key": key}]}}])


def test_an_input_the_owner_vouched_for_is_not_a_publishing_step():
    defn = parse_definition(edited(lambda f: f["steps"][3].update(publishes=False)))
    ops = [{"op": "add_alternate", "path": "3", "locator": PUBLISH}]
    assert not touches_publishing_step(defn, ops, True)
    assert touches_publishing_step(defn, ops, False)  # an agent's mark counts for nothing


def test_a_fix_on_a_step_the_patch_inserted_is_read_from_the_patch():
    ops = [{"op": "insert_steps", "path": "6", "steps": [NOT_NOW]},
           {"op": "add_alternate", "path": "6.before.0", "locator": {"role": "button", "name": "Later"}}]
    assert touches_publishing_step(post(), patch_for(post(), ops), False)


def test_an_interruption_on_a_flow_that_only_reads_raises_its_effect():
    read = parse_definition({"id": "biz-a.social.read", "lane": "biz-a/social",
                             "steps": [{"type": "navigate", "url": f"{BASE}/"}]})
    after = apply(read, [{"op": "add_interruption", "interruption": COOKIES}])
    assert read.effective_effect(owner_saved=False)[0] == Effect.READ
    assert after.effective_effect(owner_saved=False)[0] == Effect.COMMIT  # the run's grants must allow it (gate)
    patched_post = apply(post(), [{"op": "add_interruption", "interruption": COOKIES}])
    assert patched_post.effective_effect(owner_saved=False)[0] == post().effective_effect(owner_saved=False)[0]


# ---------------------------------------------------------------- dedupe


def test_two_identical_patches_have_one_key():
    defn = post()
    a = patch_for(defn, [{"op": "add_alternate", "path": "3", "locator": PUBLISH}])
    b = patch_for(defn, [{"op": "add_alternate", "path": "3", "locator": {**PUBLISH, "match": "exact", "own": True}}])
    assert a == b and dedupe_key(a) == dedupe_key(b) == dedupe_key(a.model_dump(mode="json"))
    c = patch_for(defn, [{"op": "add_alternate", "path": "3", "locator": {"role": "button", "name": "Post"}}])
    assert dedupe_key(c) != dedupe_key(a)
    assert dedupe_key(c).startswith("sha256:")


def test_a_patch_document_parses_or_is_refused():
    with pytest.raises(PatchRefused) as e:
        parse_patch({"flow": "x", "base": "v1", "ops": []})
    assert e.value.reason == "invalid"
    with pytest.raises(PatchRefused):
        parse_patch(["not", "a", "patch"])  # type: ignore[arg-type]


# ---------------------------------------------------------------- properties


OPS = [
    {"op": "set_locator", "path": "3", "locator": PUBLISH},
    {"op": "add_alternate", "path": "7", "locator": {"role": "button", "name": "Post"}},
    # step 4 (upload), not step 5: the fill's own readback reads its target, so it feeds the proof (review R5)
    {"op": "add_alternate", "path": "4", "locator": {"role": "button", "name": "Upload a photo"}},
    {"op": "insert_steps", "path": "7", "steps": [NOT_NOW]},
    {"op": "insert_steps", "path": "3", "steps": [{"type": "press", "key": "Escape"}]},
    {"op": "remove_step", "path": "6"},
    {"op": "add_interruption", "interruption": COOKIES},
]
NESTED_OPS = [
    {"op": "add_alternate", "path": "2.then.0", "locator": PUBLISH},
    {"op": "insert_steps", "path": "2.else.0", "steps": [{"type": "pause", "min_ms": 1, "max_ms": 2}]},
    {"op": "remove_step", "path": "3.steps.0"},
    {"op": "insert_steps", "path": "3.steps.1", "steps": [{"type": "wait_for", "locator": {"role": "dialog"}}]},
    {"op": "add_alternate", "path": "3.steps.1", "locator": {"role": "link"}},
]
PAIRS = [(post, a, b) for a, b in itertools.permutations(OPS, 2)] + \
        [(nested, a, b) for a, b in itertools.permutations(NESTED_OPS, 2)]


@pytest.mark.parametrize(("flow", "a", "b"), PAIRS)
def test_apply_is_pure_and_paths_hold_across_patches(flow, a, b):
    defn = flow()
    dump, version = copy.deepcopy(defn.model_dump()), defn.content_hash()
    ops = [copy.deepcopy(a), copy.deepcopy(b)]
    kept = copy.deepcopy(ops)
    out = apply(defn, ops)
    assert defn.model_dump() == dump and defn.content_hash() == version  # the input is never changed
    assert ops == kept  # nor the operations
    assert apply(apply(defn, [a]), [b]).content_hash() == out.content_hash()  # one patch or two: the same paths
    for path, step in defn.iter_steps():  # every step is where it was: the same type, or removed
        now = step_at(out.steps, path)
        assert now.type == step.type or is_removed(now)
