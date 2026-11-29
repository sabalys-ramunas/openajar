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

**What these numbers are, and are not.** The VM pool (2 machines, shared with other builders) stayed full for the
whole session, and once answered with the provider's hourly API limit, so nothing here ran on a real browser.
Every row below ran on this computer through `tests/universal/rehearse.py`: the node's own composition over the dev
fakes (`openajar dev up`), Daybreak's real HTML turned into the fake tab's element tree (`tests/universal/fakeweb.py`),
and real agents: `claude -p` with Haiku 5.5 over MCP with the openajar-lanes skill, the way `tests/universal/run.py`
runs them on the cloud computer. The fake tab runs no script and has no network, so the drifts that need a script
(`cookie`'s Accept, `slow`, `scroll`), heading levels (`markup`'s cards) and real downloads are not measured truly
here; the public rows (`p01` to `p03`) did not run. The harness, the node script (`scripts/universal-bench.sh`)
and the tasks are ready for the real run (tests/universal/README.md).

`baseline` is 80a5ff7 (`intent/round2`, the tools agents had), with only the benchmark's files and the dev tab's
recording hook copied in; `new` is this branch. Each pass starts a fresh node, each task its own clean browser.
Raw rows: `tests/universal/results/2026-11-29-rehearsal-*.jsonl`.

**Making the job a flow** (3 passes of `new`, 2 of `baseline`; "right data" is the flow's own run with no model,
judged against Daybreak's truth; "next day" runs it again after three new stories opened each section):

| way | task | right data | right next day | calls (median) | tokens read (median) | $ a session (mean) |
|---|---|---|---|---|---|---|
| baseline | u01 section's 5 newest, each read | 0 of 2 | 0 of 2 | 26 | 12,132 | 0.027 |
| baseline | u02 12 newest over two pages | 0 of 2 | 0 of 2 | 20 | 16,625 | 0.020 |
| baseline | u03 lamps by price, first 6 | 0 of 2 | - | 26 | 15,794 | 0.020 |
| baseline | u04 a month's invoices downloaded | 0 of 2 | - | 30 | 17,339 | 0.024 |
| baseline | u05 a report across its pages | 0 of 2 | - | 18 | 14,769 | 0.017 |
| baseline | u06 a search, the word an input | 0 of 2 | 0 of 2 | 27 | 15,128 | 0.023 |
| new | u01 | 3 of 3 | 3 of 3 | 14 | 13,223 | 0.012 |
| new | u02 | 3 of 3 | 3 of 3 | 13 | 10,670 | 0.010 |
| new | u03 | 2 of 3 | - | 19 | 14,066 | 0.016 |
| new | u04 | 1 of 3 | - | 27 | 14,665 | 0.020 |
| new | u05 | 3 of 3 | - | 11 | 12,262 | 0.012 |
| new | u06 | 2 of 3 | 2 of 3 | 16 | 12,499 | 0.012 |

Today's tools: every session saved a flow and none returned data. A plain flow's run returned nothing it read (the
agents said so: "the run API does not return its extracted values"), and the flows that clicked into stories or
pressed Search counted as `commit`, so their runs waited for the owner. This branch: 14 of 18 right, and every
right flow was right again on the next day, at about half the calls and 15 % fewer tokens read. The misses: u03 once
dropped the category filter from its own hand-written flow; u04 on the fake tab, where a PDF visit is a stub page
(two of three right); u06 once met the dev node's egress card for a search address (no owner on the rehearsal node
to answer it), which the real node's owner loop answers.

**Drift, no model** (the make rows' flows, pinned to the version each saved, once with `rescue="off"` and once as
the node's default; 3 passes; baseline flows return no data, so every baseline row is 0):

| drift | right without learning | right with learning | what happened |
|---|---|---|---|
| d01 markup (cards of plain boxes) | 0 of 3 | 0 of 3 | fails honestly: the fake tab has no heading levels, so discover finds no card shape (real browsers give levels) |
| d02 moved (date and byline moved) | 0 of 3 | 0 of 3 | learned: the list's date (from the item's text, by its capture) and the byline's name; in pass 3 the title, date and author were right and `text` read the second paragraph (below) |
| d03 renamed (section labels) | 3 of 3 | 3 of 3 | nothing to learn: the recorder made the section's link a visit to its address |
| d04 cookie dialog | 3 of 3 | 3 of 3 | nothing to learn: an extract reads under a dialog |
| d05 ads between stories | 0 of 3 | 3 of 3 | learned: the rows narrowed to the article each story holds |
| d06 slow list (12 s) | 0 of 3 | 0 of 3 | fails honestly: no script on the fake tab, so the list never comes |
| d07 next link renamed | 0 of 3 | 1 of 3 | learned in pass 3, once a run that asks 12 fails with 10 (passes 1 and 2 returned 10 of 12, verified: the gap this fixed) |
| d08 infinite scroll | 0 of 3 | 0 of 3 | pass 3 fails honestly (5 of 12) where passes 1 and 2 returned 5 as verified; the scroll lesson cannot load more on a fake tab |

Without learning, 6 of the 24 drift runs were right (the two drifts a visit and a read under a dialog never
notice) and the rest failed `extract_check_failed` (or, before the count check, returned too few as verified). With
learning, 10 of 24 were right with no model and nobody asked, each lesson kept as a repair and saved as a new
version. The unit tests prove each lesson on the fake driver: a slower page,
changed markup, a moved field, ads, a renamed next link and infinite scroll (`tests/unit/test_flow_lists.py`).

**The danger the drift rows found.** In passes 1 and 2 a list fix on a story page passed every check with wrong
values: with no pattern to hold them, the date, the text and the author were all matched to the headline. Fixed
(`rescue/lists._one_record`): only the fields that failed are found again, each on an element no other field reads
and whose words are no other field's, a byline's name before a paragraph, a heading only for a field named like a
title (`test_a_refound_field_never_takes_another_fields_words_and_the_rest_stay`). What remains: a field found by its
place (`paragraph #1`) that the drift shifted reads the next one and passes, because nothing says what a first
paragraph is. The checks are only as strong as the fields' own patterns; a field with none proves only that
something is there.

**Spend.** Models $0.86 (every Haiku session on this computer, rehearsal passes and their debugging), against a
cap of $5. VM hours: 0 (none was free).

## 5. How it was measured

`tests/universal/run.py`: `make` resets Daybreak, opens the task's start page, runs the agent with the task's prompt
and a footer asking for the flow's id, finds the flow it saved, runs it with `flow_run` (its own defaults, no model)
and judges the returned records against `/truth/<what>` field by field (`tasks.compare`: one case, one space, a date
in any of the site's formats, in order). `drift` runs each make row's flow, pinned to the saved version, under a
drift switch. Calls are the agent's tool calls; tokens read are every tool result's characters / 4 (the env_eval
measure); cost is the stream's `total_cost_usd`.

## 6. Not done, and what is next

- **The real browser.** The same harness on a cloud computer (`scripts/universal-bench.sh up`, an ssh tunnel), the
  public rows, and the drifts that need a script. Nothing in the code under test is fake-only: the fake tab only
  stands in for Camoufox.
- **The whole unit suite on a cloud computer**, compared with 87be1df: not run (no machine). On this computer the
  suites this branch touches ran: the rescue, flow, recorder, site API, connector, workflow engine, runner tools,
  dev node, toolsets, front door, error catalog and env_eval selections (about 3,000 tests), all passing.
- **A first paragraph that moved.** A field found by place passes when the drift shifts it. A recorder that writes a
  pattern for long text (more than a few words) would catch the byline taking its place; not done.
- **Cards of plain boxes** on the dev fake (no heading levels in its tree) and, everywhere, a list fix for a page
  that needs a click first (a tab, a "Load more" button): a list fix never clicks.
- **Popups over a list** need nothing (an extract reads the page under them); a popup in front of a story's link
  is a click, which the recorder no longer makes for a link.
