# Design: universal playbooks (lists, each item, learning lists)

Status: built on `flows/universal` (from `intent/round2`), Nov 2026. Where this note and the code differ, the code and
docs/WORKFLOWS.md ("Lists: playbooks that read", "List fixes, with no model") win.

Words: a "playbook" in talk is a **flow** in the code (`openajar.runner`).

## 1. The ask

"Even actions like visiting a news site, opening the relevant category, then taking a number of the new articles
and reading from inside them. It needs to be quite universal, any task, super easy tools to create playbooks, and
learning from mistakes when running a playbook."

What stood in the way before this branch (measured in section 4):

- A plain flow could `extract` a list and loop over it, but a run **returned none of it**: only a connector's run
  had an `output`, and a site API (the typed path) needs a person to activate it and may not visit a page a site
  named (`${vars...}` in a URL is refused there).
- The recorder recorded clicks and typing only. A click on a story's link was a click, so every such flow counted as
  `commit`: it asked the owner before each run and was never rescued once the click acted (rescue.md 13, D1).
- Nothing said what a list's records must be, so a list whose markup changed returned an empty list, verified.

## 2. What was built

| Part | Where | What |
|---|---|---|
| The extract's checks | `runner/extracting.py`, `steps.ExtractStep` | `min_items`, a field's `required`, its pattern, format and capture; `timeout_ms` reads again until they pass; `count` (a param) caps a run's records and a run that asked for N fails with fewer |
| Shapes and pages | `runner/listshape.py` | `alternates`: other shapes of a list (where, never what); `more`: a next link followed or a scroll |
| Outputs | `runner/flowoutput.py`, `FlowDefinition.outputs` | a plain flow returns the records it read, typed, capped, labelled untrusted, verified when every list passed |
| Recording a list | `runner/record_tools.py`, `runner/listpropose.py`, `runner/recordlists.py` | `flow_record_list`: point at one item; `each=true` on an item's page; `field=`, `fields=` |
| Stop with params | `runner/recordlists.apply_params`, `tools.flow_record_stop` | literals become params, a number becomes the count; `suggested_params` |
| A test before saving | `runner/record_test.py` | a flow that only reads lists runs once staged and is saved only when its data passes |
| Visits, not clicks | `runner/recorder._visit`, `node/flow_settle.Sent.writes` | a link, or a search sent with GET, is recorded as a visit to the address (a read); the typed word goes into the address |
| Downloads in a loop | `recordlists.click_in_list`, `node/interaction/navigation._goto` | a click on an item's link that downloads becomes a loop of visits; a visit that is a download keeps the page |
| List fixes | `runner/rescue/lists.py` (new) | a longer wait, another shape (discover), the rows narrowed to what each story holds, another next link: proven by the checks, kept as repairs |
| The benchmark | `tests/universal/` | Daybreak (news, shop, billing, report, search), eight drifts, a new day, the harness, a rehearsal on the dev node |

## 3. The rules kept

Every rule of docs/design/rescue.md section 2 holds; a list fix adds none of its own asks and loosens none:

- **Never twice, nothing posted.** A list is fixed only in a flow whose effective effect is read: no input step
  anywhere, an interruption's included. A fix never clicks or types; it reads the outline and the list.
- **The proof decides.** The checks are a read flow's readback. A fix is a shape or a wait, never a check:
  `patch.check_fix_scope` refuses any other change to an extract (fields, `min_items`, `max_items`, `save_as`,
  `more`, `count`). A step with no checks is never fixed. A repair is proven only when its run ended
  `succeeded_verified`.
- **Next to the old.** Shapes are alternates after the step's own (at most 4).
- **Bounded.** One lesson per step, 3 per run, 6 shapes tried, the wait at most 60 s in all.
- **Page text is data.** Shapes come from discover's plain labels; a run shows record and field names, never a
  value; outputs are untrusted and label the caller.
- **The switch.** `rescue="off"`, a try, a challenge page and a connector learn nothing.
- **Loops only read.** A for_each still holds no input step. A download in a loop is a visit (`navigate`, a read in
  the code); a click that downloads never runs in a loop.

Tests: `tests/unit/test_flow_lists.py` (checks, outputs, pages, each fix and each refusal),
`tests/unit/test_flow_record_list.py` (the tool on the dev node's tab, the recorder's loops, visits and params),
`tests/unit/test_universal_bench.py` (the fixture, the tasks, the judge).

## 4. The numbers

See section 5 for how each was measured.

(filled below)
