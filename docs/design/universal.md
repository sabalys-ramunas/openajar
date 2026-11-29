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
| Anchors | `runner/listanchors.py`, `ExtractField.past` | a field found by its place keeps what the elements before it held when marked (the byline before the first paragraph), and every read checks it, so a field the page shifted fails instead of reading its neighbour |
| A list that scrolls | `ListShape.scroll`, `extracting._scroll_more`, the drivers' `scroll_down` | reads on down the page as a reader does until new records come; a step whose next link is gone learns its own shape scrolling, as an alternate |
| The benchmark | `tests/universal/` | Daybreak (news, shop, billing, report, search), eight drifts, a new day, the harness, a rehearsal on the dev node |

## 3. The rules kept

Every rule of docs/design/rescue.md section 2 holds; a list fix adds none of its own asks and loosens none:

- **Never twice, nothing posted.** A list is fixed only in a flow whose effective effect is read: no input step
  anywhere, an interruption's included. A fix never clicks or types; it reads the outline and the list.
- **The proof decides.** The checks are a read flow's readback. A fix is a shape or a wait, never a check:
  `patch.check_fix_scope` refuses any other change to an extract (fields, `min_items`, `max_items`, `save_as`,
  `more`, `count`). A step with no checks is never fixed. A repair is proven only when its run ended
  `succeeded_verified`.
- **Next to the old.** Shapes are alternates after the step's own (at most 4). A shape may carry how it loads more (`next`, or `scroll` in
  place of the step's next link), never what a record must be; a field's anchors (`past`) are where too, and are
  checked like a pattern.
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

### On a real browser (a cloud computer, 29 Nov 2026)

`scripts/universal-bench.sh up` on one cloud computer (Hetzner cx33: 4 CPU, 8 GB, no Docker) ran two nodes side by
side, each with Daybreak, its lanes on real Camoufox and a clean browser per task: `new` (this branch) and
`baseline` (80a5ff7 with the benchmark's files copied in, its agent given that code's own lanes skill through
`BENCH_SKILL`). The agents were `claude -p` with Haiku 5.5 on the computer where it is signed in, reaching each
node's MCP and checker through the environment's port forwards; no model credential was on the VM. Two passes of
each way, each on a fresh node. The public rows ran once (pass 1), one page at a time at each site's own pace.
Raw rows: `tests/universal/results/2026-11-29-real-*.jsonl`.

Pass 1's `new` node ran f4514c0f; the code fixes this run found (listed below) came after it, and pass 2's node ran
them. Both passes were judged by the fixed harness: pass 1's rows that the harness had judged wrongly were judged
again with `rejudge` (the saved flow run again, with no model), and are marked `rejudged`.

**Making the job a flow** (2 passes of each way; public rows 1 pass; "owner asked" is per run of the saved flow):

| way | task | right data | right next day | calls (median) | tokens read (median) | $ a session (mean) | owner asked |
|---|---|---|---|---|---|---|---|
| baseline | u01 section's 5 newest, each read | 0 of 2 | 0 of 2 | 49.5 | 17,303 | 0.038 | 0, 1 |
| baseline | u02 12 newest over two pages | 0 of 2 | 0 of 2 | 16 | 14,036 | 0.015 | 0, 0 |
| baseline | u03 lamps by price, first 6 | 0 of 2 | - | 15.5 | 10,464 | 0.012 | 0, 0 |
| baseline | u04 a month's invoices downloaded | 2 of 2 | - | 29 | 13,401 | 0.020 | 1, 1 |
| baseline | u05 a report across its pages | 0 of 2 | - | 18 | 12,580 | 0.016 | 0, 0 |
| baseline | u06 a search, the word an input | 0 of 2 | 0 of 2 | 31 | 15,478 | 0.027 | 1, 1 |
| baseline | p01 books: a category's first 4, each read | 0 of 1 | - | 19 | 30,942 | 0.027 | 0 |
| baseline | p02 quotes: a tag over its pages | 0 of 1 | - | 16 | 14,697 | 0.016 | 0 |
| baseline | p03 Hacker News: 10 newest | 0 of 1 | - | 15 | 22,696 | 0.018 | 0 |
| new | u01 | 2 of 2 | 2 of 2 | 13 | 11,056 | 0.012 | 0, 0 |
| new | u02 | 2 of 2 | 2 of 2 | 13.5 | 11,174 | 0.010 | 0, 0 |
| new | u03 | 2 of 2 | - | 21.5 | 11,791 | 0.014 | 0, 0 |
| new | u04 | 2 of 2 | - | 38.5 | 19,690 | 0.028 | 1, 1 |
| new | u05 | 2 of 2 | - | 11.5 | 10,702 | 0.010 | 0, 0 |
| new | u06 | 2 of 2 | 2 of 2 | 19 | 12,920 | 0.015 | 0, 0 |
| new | p01 | 1 of 1 | - | 12 | 20,342 | 0.020 | 0 |
| new | p02 | 1 of 1 | - | 18 | 17,361 | 0.017 | 0 |
| new | p03 | 1 of 1 | - | 18 | 35,926 | 0.028 | 0 |

`new`: 15 of 15 right (12 on Daybreak, 3 public), 6 of 6 right the next day, at a median of 16 calls and 12,494
tokens read, $0.016 a session. `baseline`: 2 of 15 right, 0 of 6 the next day, a median of 19 calls and 14,697
tokens read, $0.021 a session. Next to the rehearsal: `new` 14 of 18 there, 15 of 15 here; next day 8 of 9 there,
6 of 6 here; `baseline` 0 of 12 there, 2 of 15 here. Baseline's two are u04: a download is judged by the site's own
log, and the real node's owner approved the click flow that the rehearsal's node had nobody to approve. Every
other baseline run ended `succeeded_unverified` with no output at all. `new`'s u04 asked the owner on every run
too: in both sessions Haiku clicked the three Download links (and in pass 2 hand-wrote the extract), so the flow
holds three fixed clicks, counts as `commit`, and would miss a fourth invoice. A session that marks the list gets
a loop of visits that asks nobody, before or after the clicks now (below).

The public rows (`new`): books 4 of 4 from each book's own page, quotes 14 of 14 over two pages, Hacker News 10 of
10 newest (each title and its age read row by row, as the page writes them). No CAPTCHA or bot wall on any of them.

**Drift, no model** (the make rows' flows, pinned to the version each saved, once with `rescue="off"` and once as
the node's default; baseline flows return no data, so every baseline row is 0 of 16):

| drift | pass 1 without / with learning | pass 2 without / with | what happened |
|---|---|---|---|
| d01 markup (cards of plain boxes) | no / no | no / no | fails honestly: learning tried (about 5 s more) and no shape passed the checks; the real browser's heading levels were not enough, and why was not looked into |
| d02 moved (date and byline moved) | no / no, verified | no / no, verified | learned, and wrong: only `author` failed and was found again, while `text` stays "paragraph #1" by place, which the moved byline now makes the second paragraph; every check passed (section 6) |
| d03 renamed (section labels) | yes / yes | yes / yes | nothing to learn: the section is a visit to its address |
| d04 cookie dialog | yes / yes | yes / yes | nothing to learn: an extract reads under a dialog |
| d05 ads between stories | no / yes | no / yes | learned: the rows narrowed to the article each story holds |
| d06 slow list (12 s) | no / no | no / yes | pass 1: from a page with no records yet the read followed Next and came back, reloading the page, so the script's list never came; fixed (a page that adds no records ends the paging), and pass 2 learned the longer wait |
| d07 next link renamed | no / yes | no / yes | learned: the next link "Older stories" |
| d08 infinite scroll | no / no | no / no | fails honestly (5 of 12): a step that reads further pages by a next link may not take a scroll lesson (`apply_list_op` refuses a change to `more`), so a list that moved from pages to scrolling is not learned |

Without learning 4 of 16 right (the rehearsal: 6 of 24), with learning 9 of 16 (pass 2 alone 5 of 8; the rehearsal:
10 of 24), each lesson kept as a repair and saved as a new version.

**What the real browser found, and the fixes** (each with tests):

- The harness (58e1dfc3): the fixture tasks shared one browser, so a later session could find and edit an earlier
  one's flow (now `bench/u01` to `bench/u06`); the baseline agent read this branch's skill; a run that waited for
  the owner was judged as an empty run although node_main's owner approves it in seconds; and two nodes could not
  share a machine (the script's stop killed every node).
- The judge (60038fa7): `quote` and `first_sentence` were not names for a text field, the truth's naive sentence
  split cut "just . . . don't" short, and Hacker News' titles and ages, returned as two lists row for row, were
  read as two lists. `rejudge` judges a make row again with no model.
- Lists (30006d71): a page that adds no records now ends the paging. On the fake tab the same bug returned page 2's
  stories as the list, `succeeded_verified`.
- Recording (66e56239, 23b81d91): Download clicks made before the list was marked now become the same loop of
  visits as clicks made after it (the real browser says a click's navigation loaded no document), and clicks that
  downloaded and stay clicks are named at `flow_record_stop`, with what they cost and the fix.
- The public rows read their sites as the person running the benchmark asks, with no robots.txt gate (59149e9a).

**Spend.** Models $0.60 for these 31 Haiku sessions (15 `new`, 16 `baseline` with a smoke test), against a cap of
$5. VM: one cx33 at EUR 0.016 an hour, about 1.5 hours for phase 1.

**On the integrated branch** (`verify/universal-integrated`: integrate/0.9-all at a542d21e with this run's fixes
merged; one pass of the Daybreak rows on the same machine, after phase 1's): make 6 of 6 right and 3 of 3 the next
day, as on `flows/universal` with the fixes (pass 2); a median of 7,244 tokens read against 11,722 (38 % fewer:
0.9.0's compact tool results), 17 calls against 15.5, and $0.010 a session against $0.016. Drift was the same row
for row: 2 of 8 right without learning, 5 of 8 with. The owner was asked on every run of u03 (Haiku chose the
category and the sort in their menus before the visit to the filtered address, and the recorder kept both choices
as steps, which count as input) and on no run of u04 (Haiku marked the list first, so the downloads became a loop
of visits). Raw rows: `tests/universal/results/2026-11-29-real-integrated.jsonl`.

**The five open items, fixed** (`fix/universal-open`, on integrate/0.9-all at d58cabd7; one cx33, one node, Haiku
5.5 as above; pass 1 ran every Daybreak make row and every drift, pass 2 on a fresh node ran u01 to u04 and the three
drifts that failed, d01, d02 and d08; u04 now runs again on the next day, when billing holds a fourth October
invoice). Raw rows: `tests/universal/results/2026-11-29-real-open-*.jsonl`.

| item | before (flows/universal passes 1 and 2, integrated) | after (passes 1 and 2) | the fix |
|---|---|---|---|
| u03 menus before the visit | right; the owner asked on every run on the integrated branch | right 2 of 2, verified, owner asked 0 and 0 | a select whose field and option value the next visited address carries becomes part of that visit (`runner/recorder._choices_into_url`); one it does not carry stays a step |
| u04 every invoice | right, owner asked 1, 1 and 0; no next-day check | right 2 of 2, next day 4 of 4 both, owner asked 0 and 0 | no code change: both sessions marked the list (one before its first Download click, one before its three), so the flow visits every row's link |
| d01 markup, with learning | no, no, no | yes 5 of 5, yes 5 of 5 | discover read a card's plain boxes as nested repeats and dropped them, so the date had no column; now a card's box text is read out of the card, and a list read only to visit its items requires only its link and title |
| d02 moved, with learning | wrong `text` verified, 3 of 3 | yes 5 of 5, yes 5 of 5, the first paragraph each time | a field found by its place keeps what the elements before it held (`past`), checked on every read (`runner/listanchors.py`) |
| d08 scroll, with learning | no (5 of 12), all 3 | yes 12 of 12, yes 12 of 12 | the reader scrolls on down the page like a reader when the last record is already in view, and a step whose next link is gone learns its own shape scrolling in place of the link (an alternate, `more` untouched) |

Drift on pass 1, row by row (the unchanged rows once): without learning 2 of 8 right (d03, d04, as before), with
learning **8 of 8** (before: 5 of 8 on pass 2 and on the integrated branch). d05 to d07 learned what they learned
before (the rows narrowed to each story's article, a 24 s wait, the next link "Older stories"). Without learning
d02 now fails: `item 0 text: is not where it was recorded` beside the byline's empty author, where before the run
read the second paragraph. On pass 2, d01, d02 and d08 again failed without learning and were right with it.

The make rows (10 sessions): right 10 of 10, next day 7 of 7 (u01, u02, u04 and u06 on pass 1; u01, u02 and u04
on pass 2), at a median of 18.5 calls and 7,479 tokens read, $0.012 a session. u06 asked the owner once on pass 1:
Haiku replaced the recorder's flow (a visit to `/search?q=${query}`, verified) with its own through `flow_save`, a
`fill` and a click on Search, which count as input; nothing in the recorder changed there.

How d01 failed, from the raw rows and the code: the real browser writes a card as `generic` with
`heading [level=3]`, then `generic: 28 Nov 2026 Tomas Brazys` and `generic: <the excerpt>`. discover found the cards
(their level-3 heading) but `_own_nodes` skipped every box inside a box as "a nested repeat", so the card had only a
title and a link, the list's required date matched nothing and `_mapped` gave no shape; the fallback read the
page's main as one record, too few. That was a bug. What stays a design limit: a required field that was its own
paragraph (the list's excerpt) has no element a role can name in a card of plain boxes, and a field with no
pattern is never matched to a card's whole text (it would read the title and the date as well), so such a list
fails honestly. The recorder no longer makes such fields required on a list read only to visit its items.

**The real-site task w10** (docs/AGENT-TASKS.md section 8: record a Delfi English digest once, the section and the
count as inputs). On the integrated branch both models failed it: `flow_record_list` found no list on
www.delfi.lt/en/business/ and refused with "the article around that element is not the only one on the page", and
both wrote the flow by hand. The page's outline (a saved copy: `tests/fixtures/outlines/delfi_en_business.txt`)
shows why: `main` holds a heading and ten plain boxes of five articles each. discover saw each box as a repeat of
five, and refused it, since `article within main` reads fifty, more than the box; the boxes themselves are no
cards (each holds five headings). Fixed: blocks that are siblings of one shape are one list, `article within main`
(`discover._one_list_in_groups`); a link that holds only an image gives no title (a run reads its text as
empty), and a label every item shows ("Business") is no title, so the title is the story's heading. When a record
repeats but forms no list, the refusal now says so, what was looked for, and what to try (write the extract with
flow_save on `<role> within <landmark>`, or each=true on one item's page). The rerun found the next fault: the
recorder's own test run read all fifty stories, five fields each, to give three, and timed out (retried three times,
so the session ran past its 17 minutes, 38 calls, the check failed); a count param read by a loop now caps the list
it goes over too.

w10 with Haiku, once on each fix, through one account lane on a cloud computer (no proxy, unlike the owner's rig):
before (integrated branch, px2): fail, 51 calls, $0.29; after the list fix: fail, the list found (50 stories) but
the test run timed out, 38 calls, past 17 minutes; after the count fix: **pass**, the recorded flow saved and run
verified, 3 records the page lists, 17 calls, 5.4 minutes, $0.018. Raw results:
`tests/universal/results/2026-11-29-real-w10-*.json`.

**Spend.** Models $0.12 for the 10 Haiku benchmark sessions and about $0.2 for the two w10 sessions (the first one's
cost was not reported, as it was stopped at its time limit), against a cap of $3. VM: one cx33 at EUR 0.016 an
hour, 65 minutes for the bench and the whole unit suite and 35 for w10 (EUR 0.05 in all).

### The rehearsal on the fake tab (28 to 29 Nov 2026)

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

- **The real browser** ran (section 4): two passes of each way, the public rows once, every drift, and on
  `fix/universal-open` two more passes of the rows the open items named.
- **The whole unit suite on a cloud computer** ran on `fix/universal-open` (the cx33 above, as root, in 8 shards at
  once): 15,013 passed, 331 skipped, 48 failed. The 20 files that held a failure, run again one at a time: 40
  fail, and the same 40 fail on d58cabd7 on that machine (the plugins and client CLIs, golden launch files, root's
  file ownership, the error catalog); the other 8 failed only beside the other shards. None of the 40 is in the
  code this branch changed; they are not looked into here.
- **A first paragraph that moved** (d02): fixed for a field found by its place past elements that held other
  fields (the byline). Not caught: a field whose place counts past nothing another field reads (a new paragraph
  put before the first one, with no byline in between), and a list field that a fix maps by its name to a
  paragraph that moved with the drift (a list read only to visit its items returns none of its own fields, so no
  output carries it). The checks are still only as strong as the fields' own patterns and anchors.
- **A list that moved from pages to scrolling** (d08): learned as an alternate that scrolls in place of the next
  link, at most as many loads as the step read pages. A list that loads more behind a button ("Load more") is
  still not learned: a list fix never clicks.
- **Cards of plain boxes** (d01): learned when the list's required fields are a link, a title and fields with a
  capture (a date). A required field that was its own paragraph has no element in a card of plain boxes, and is
  left to fail honestly (section 4); a list fix for a page that needs a click first (a tab) is not learned.
- **Agents that click each download** (u04): both sessions on this code marked the list (once before the first
  click, once after three exploring clicks before the recording), so the flow visited every row's link; when an
  agent clicks every row and marks nothing, the stop still only names the fix. A stop that marks the list itself
  when every row's link was clicked would close that; it is not in this branch, since no session needed it.
- **Menu choices a visit's address already carries** (u03): fixed for a menu whose field and option value the
  address's query holds (the node now records both). A custom menu that is not a `select` (a list of buttons) is a
  click, and stays one.
- **An agent's own flow_save** can still undo what the recorder made: u06 on pass 1 replaced a verified visit with
  a `fill` and a click, which ask the owner on every run.
- **More passes** (2 is few), the public rows on this code, and the public rows' drift (none is defined).
- **Popups over a list** need nothing (an extract reads the page under them); a popup in front of a story's link
  is a click, which the recorder no longer makes for a link.
