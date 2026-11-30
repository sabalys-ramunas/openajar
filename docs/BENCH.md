# Benchmarks, soak and chaos

Numbers and breakage tests on a real node, run in a dev slot next to the owner's lanes. Everything
here uses `openajar.dev.slotnode`: the production agentosd (`openajar.node.daemon.serve`, real
Camoufox, Xvfb, x11vnc, policy and MCP) in a throwaway home under `.node-home/`, on the slot's
displays and ports. Two seams keep it on the node:

- Every lane goes through a stand-in proxy on loopback (basic auth, like a paid proxy). It is
  also the only web the lanes see: it serves `tests/fixtures/site/` as `http://site.bench.example`,
  answers the exit check at `http://ip.bench.example/ip` with an address the test picks, refuses
  CONNECT and never forwards. Stopping it is how a proxy goes away.
- Camoufox's geoip lookup is off and the node's own IP is a TEST-NET address, not a lookup.

Agents call with their own grant (`openajar grants issue`, kind agent, ceiling draft), not the node
token: the node token is the owner, and a human passes the hold gate.

A fresh venv on the node has no Camoufox fingerprint model, and the slot daemon cannot download it.
Run `uv run python -m fpgen fetch` once in that checkout (the harness says so if it is missing).

Detection (can a bot defence tell a lane is automated?) has its own bench, `openajar lane redteam`,
with its history in `bench/redteam.jsonl`: [design/redteam.md](design/redteam.md).

## Lane benchmarks

```
make bench                        # slot 53, 5 runs; appends bench/results.jsonl, then compares
BENCH_RUNS=10 OPENAJAR_TEST_SLOT=54 make bench
OPENAJAR_TEST_SLOT=53 scripts/node-test.sh bench --python scripts/bench_node.py --runs 2
uv run python scripts/bench_compare.py [--threshold 0.2] [--against <sha>]
```

`scripts/bench_node.py` measures one lane over MCP, as an agent sees it. Each metric is the median
of every sample over the runs (one cold wake per run; 3 screenshots, 3 acts and 5 whoami calls per
run):

| Metric | What |
|---|---|
| `first_launch_s` | the lane's very first `browser_open` (pins the fingerprint, makes the display); one sample |
| `wake_cold_s` | `browser_open` of a cold lane until it is warm: browser, display, x11vnc, exit check |
| `navigate_ms` | the first `browser_navigate` after a wake (the fixture feed) |
| `first_snapshot_ms` | the first `browser_snapshot` of that page |
| `screenshot_ms` | `browser_screenshot` of a warm lane |
| `act_ms` | `browser_act` round trip: a click with the human pause and the read-back |
| `mcp_overhead_ms` | `whoami`: transport, grant check, policy and trace, no page |
| `warm_lane_rss_mb`, `warm_lane_pss_mb` | the warm browser's whole process group (RSS counts shared pages in every process, PSS splits them) |
| `close_ms` | `browser_close` back to cold |

A result is one JSON line with the commit (and whether the checkout was dirty), the date, the
Camoufox package and browser versions, the host, the medians and each metric's min and max.
`bench_compare.py` takes the newest line and the one before it from the same host, and fails when a
metric is more than 20% slower and also above its noise floor (0.15 s, 15 ms or 25 MB).

### Baseline (2026-11-04, commit 6025f9d)

Camoufox 0.5.9, browser 158.0.1-beta.41, the node VM (2 vCPU, 3.8 GB), 5 runs:

| Metric | Median | Min | Max |
|---|---|---|---|
| first launch | 22.3 s | | |
| cold wake | 5.2 s | 3.6 s | 11.5 s |
| first navigate | 869 ms | 570 ms | 3002 ms |
| first snapshot | 480 ms | 244 ms | 664 ms |
| screenshot | 351 ms | 127 ms | 1232 ms |
| browser_act (click) | 2306 ms | 1661 ms | 3557 ms |
| MCP call (whoami) | 26 ms | 14 ms | 64 ms |
| warm lane RSS | 981 MB | 965 MB | 1160 MB |
| warm lane PSS | 480 MB | 400 MB | 728 MB |
| browser_close | 491 ms | 457 ms | 1088 ms |

The spread is wide because the node is shared: the owner's lanes and other agents' tests ran at
the same time (one owner lane's content process held 2.3 GB during the first attempts, and the bench
waited for memory). Compare medians over several runs before calling a change a regression. Most
of `act_ms` is the human pause and the read-back, by design; `first_launch_s` is mostly Camoufox
resolving and pinning the identity once.

## Soak and chaos

```
OPENAJAR_TEST_SLOT=53 scripts/node-test.sh soak -m soak tests/soak -q
OPENAJAR_TEST_SLOT=53 scripts/node-test.sh soak -m soak tests/soak/test_chaos.py -q
OPENAJAR_SOAK_SECONDS=600 OPENAJAR_TEST_SLOT=53 scripts/node-test.sh soak -m soak tests/soak/test_soak.py -q -s
```

The tests are marked `soak`, so neither the normal run nor `pytest -m node` collects them. Each
gets its own daemon; they skip when the node has less than 1.8 GB available. After every test the
slot must be empty (no browser whose profile is under the home, no Xvfb or x11vnc on the slot's
displays, no display files, no listener on the slot's lane ports), and no secret (the node token,
the agent's grant, the proxy password or its basic auth) may appear in agentosd's log files or its
output.

**Soak** (`test_soak.py`): two lanes open, navigate, snapshot, click, screenshot, fill a field and
close, over and over for an hour (`OPENAJAR_SOAK_SECONDS`). After every cycle nothing of theirs may
be left; over the run agentosd's own RSS may grow at most 40 MB and its file descriptors at most 8
(the last quarter of the run against the first, after three warm-up cycles). The samples go to
`soak-report.json` next to the homes (or `OPENAJAR_SOAK_REPORT`).

**Chaos** (`test_chaos.py`), each while a `browser_act` fill or a slow navigation is in flight:

| Case | What must hold |
|---|---|
| the browser is killed | the fill is reported failed (to the agent and in the action log); the browser's processes go; the next navigate brings the lane back with one browser and one display |
| agentosd is killed (SIGKILL) and started again | the restarted daemon clears the orphaned browser and display; the lane comes back cold; a captcha hold is still a hold (agents get `agent_paused`); a quarantine (the gateway's exit moved) is still a quarantine and starts no browser; the cut call has a failed end in the action log; the lane works again |
| the proxy goes away | the navigation is reported failed; nothing goes around the proxy; the lane closes; a cold open is quarantined (the exit check fails) and keeps no browser; once the proxy is back the lane opens and browses |
| the disk fills past the floor | the warm lane's fill finishes; opening another lane is refused with `resources_low` naming the disk and starts nothing; it opens once space is back |

### What the first runs found (2026-11-04)

- **A fill cut by a dying browser came back `ok: true`** ("the tab closed during the fill (a popup or
  sign-in window finishing)"). `browser_act` took any closed tab for a popup that closed itself. Now,
  when no tab is left in the browser, it raises `engine_error` saying the action may be half done
  (`node/interaction/`, test in `test_interaction_wait.py`).
- **A call cut off by a killed agentosd stayed "started" in the action log forever.** On start, the
  policy service now gives every `tool_start` without an end a `tool_end` with status error,
  "interrupted: agentosd stopped before this call finished" (`TraceStore.end_unfinished`, test in
  `test_policy_traces.py`). The chaos test fails without it.
- Holds, quarantines, the disk floor, the proxy outage and the cleanup of orphans after a crash
  behaved as designed.

### First soak run

The first hour failed: 98 cycles, and agentosd's memory kept climbing from 253 to 359 MB, a growth
of 67.5 MB between the first and last quarter, over the 40 MB limit. No process, display, port or
file descriptor leaked. A traced run put it at about 0.8 MB per lane launch: the registries keyed
weakly by context and page held values pointing back at their keys, so no entry ever went, and each
one kept a closed lane's whole Playwright connection. A closed session now drops its entries
(`forget_context`, test in `test_engine_forget.py`).

The second hour, on the fix, passed: 131 cycles and 2,358 tool calls in 3,612 s, nothing leaked, file
descriptors 42 to 42, no waits for memory.

| Cycles | agentosd RSS | Growth per cycle |
|---|---|---|
| first quarter (warm-up) | 225 to 307 MB | 2.07 MB |
| second quarter | 307 to 308 MB | 0.04 MB |
| third quarter | 308 to 310 MB | 0.03 MB |
| last quarter | 310 MB | 0.01 MB |

The chaos suite passed on the same code, 4 of 4 in about 3 minutes.


## Live sites: flows, rescue and the text tools

The live suite (tests/live/README.md) records, runs, breaks and rescues flows on real public sites with
a real browser, over the node's MCP tools with an agent's grant, and asks the debugging tools three
questions per site. Practice sites and public pages only, read only or with the demo logins the
sites print, one browser, a pause after every page load. Not in CI.

```
scripts/live-rescue.sh                 # every site: 48 minutes on 2026-11-28
scripts/live-rescue.sh books,quotes    # some sites
```

On a Mac the script runs the suite inside the environment image on Docker (`agentos-env:latest`,
from `uv run openajar environments setup --build`), which carries the node's pinned Camoufox; on a
node it runs in the checkout. It writes `live-<date>.json` and prints the table below.

### First table (2026-11-28, commit 3aa4172)

The plan's work packages 1, 2, 3, 4 and 8 merged (rescue/9-live at 3aa4172), Camoufox 0.5.9 on
Xvfb in the environment image on Docker Desktop (macOS), a residential connection in Lithuania.
25 flows on 12 sites, 0 screenshots. Tokens are characters / 4.
"brief tok" is the rescue brief, "calls" the scripted rescuer's tool calls, "read tok" everything
the rescuer read (the brief, browser_find, browser_inspect and run_rescue answers).

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 311 | 9 | 3929 | 0 | 23 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 345 | 9 | 4000 | 0 | 22 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 417 | 9 | 4504 | 0 | 23 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 335 | 8 | 3767 | 0 | 19 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | FAIL | skip | skip | – | – | – | – | – | 0 | 68 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | FAIL | skip | skip | no | 3 | 276 | 8 | 3391 | 0 | 27 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | FAIL | skip | skip | – | – | – | – | – | 0 | 89 |
| internet | entry-ad | popup | ok | ok | ok | skip | FAIL | skip | skip | no | 1 | 229 | 2 | 964 | 0 | 13 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 192 | 10 | 3223 | 0 | 24 |
| internet | challenging | renamed: "quux" | ok | xfail | ok | ok | FAIL | skip | skip | no | 3 | 340 | 8 | 3907 | 0 | 23 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 202 | 10 | 3323 | 0 | 26 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | ok | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 527 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 102 |
| playground | text-input | renamed: "Button That Changes Its Name" | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 98 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | FAIL | skip | skip | – | – | – | – | – | 0 | 106 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 245 | 8 | 3224 | 0 | 24 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | FAIL | skip | skip | – | – | – | – | – | 0 | 109 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | FAIL | FAIL | skip | skip | – | – | – | – | – | 0 | 100 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | FAIL | skip | skip | – | – | – | – | – | 0 | 74 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 431 | 8 | 4464 | 0 | 20 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 374 | 10 | 4529 | 0 | 42 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 355 | 10 | 4465 | 0 | 63 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 352 | 10 | 4317 | 0 | 44 |
| didomi | consent | popup | ok | ok | ok | skip | FAIL | skip | skip | no | 3 | 441 | 10 | 4856 | 0 | 26 |
| onetrust | consent | popup | ok | FAIL | ok | skip | FAIL | skip | skip | no | 3 | 389 | 10 | 4648 | 0 | 35 |

What it says:

- **Authoring and plain runs hold on real pages.** 23 flows were saved (6 recorded with
  flow_record_start and browser_act, 17 written by hand) and 20 ran `succeeded_verified` with no
  model. One more failed only because its labels change on every load (expected), and two failed on
  the flow's own mistakes: quotes/delayed waited 20 s for a tag that did not show, and
  onetrust/consent read the URL back after a link that opens a new tab. 22 broken copies broke where
  they should, at the renamed step or behind the real popup.
- **Fixes as data work.** The stale locator with today's as an alternate, or the popup as an
  interruption, ran verified with no model on 17 flows (package 2 on real pages). sauce/cart's failed because the
  lane's own cart from an earlier run had turned the button into Remove.
- **No rescue succeeded in the suite.** Every relocate was refused by run_rescue with "matches 0
  elements on the page now" for a locator that is on the page, and the next try found the brief's
  refs stale. Cause found: the suite (like any agent) opens the page with browser_navigate before it
  runs the flow; without that, the same rescue on the same commit waits for a person and the run
  ends verified (test_findings.py reproduces it). So repair and run again had nothing to work on.
- **Forms cannot be rescued.** Six login and form flows broke after a typed field and ended
  `partial` instead of waiting, because a typed field counts as an action that may publish
  (docs/design/rescue.md 4.1).
- uitestingplayground.com timed out on this run (45 s), so its rows skipped with that reason.

The debugging tools alone, on the page the broken step acts on (the screenshot is an estimate for a
1280 x 800 viewport and was never taken):

| site | question | tool | answer tok | snapshot tok | screenshot tok (est.) | saving vs snapshot |
|---|---|---|---|---|---|---|
| books | is it there | browser_find | 231 | 6998 | 1366 | 97% |
| books | why does my click do nothing | browser_inspect | 237 | 6998 | 1366 | 97% |
| books | which steps still match | flow_probe | 211 | 6998 | 1366 | 97% |
| quotes | is it there | browser_find | 288 | 2096 | 1366 | 86% |
| quotes | why does my click do nothing | browser_inspect | 233 | 2096 | 1366 | 89% |
| quotes | which steps still match | flow_probe | 222 | 2096 | 1366 | 89% |
| internet | is it there | browser_find | 137 | 348 | 1366 | 61% |
| internet | why does my click do nothing | browser_inspect | 228 | 348 | 1366 | 34% |
| internet | which steps still match | flow_probe | 291 | 348 | 1366 | 16% |
| playground | is it there | browser_find | 160 | 493 | 1366 | 68% |
| playground | why does my click do nothing | browser_inspect | 249 | 493 | 1366 | 49% |
| playground | which steps still match | flow_probe | 225 | 493 | 1366 | 54% |
| demoqa | is it there | browser_find | 128 | 574 | 1366 | 78% |
| demoqa | why does my click do nothing | browser_inspect | 210 | 574 | 1366 | 63% |
| demoqa | which steps still match | flow_probe | 294 | 574 | 1366 | 49% |
| sauce | is it there | browser_find | 137 | 166 | 1366 | 17% |
| sauce | why does my click do nothing | browser_inspect | 266 | 166 | 1366 | -60% |
| sauce | which steps still match | flow_probe | 281 | 166 | 1366 | -69% |
| pst | is it there | browser_find | 290 | 3487 | 1366 | 92% |
| pst | why does my click do nothing | browser_inspect | 225 | 3487 | 1366 | 94% |
| pst | which steps still match | flow_probe | 325 | 3487 | 1366 | 91% |
| wiki | is it there | browser_find | 274 | 9095 | 1366 | 97% |
| wiki | why does my click do nothing | browser_inspect | 351 | 9095 | 1366 | 96% |
| wiki | which steps still match | flow_probe | 239 | 9095 | 1366 | 97% |
| hn | is it there | browser_find | 296 | 9928 | 1366 | 97% |
| hn | why does my click do nothing | browser_inspect | 236 | 9928 | 1366 | 98% |
| hn | which steps still match | flow_probe | 223 | 9928 | 1366 | 98% |
| mdn | is it there | browser_find | 297 | 9358 | 1366 | 97% |
| mdn | why does my click do nothing | browser_inspect | 272 | 9358 | 1366 | 97% |
| mdn | which steps still match | flow_probe | 241 | 9358 | 1366 | 97% |

On the long pages (a catalogue, Wikipedia, Hacker News, MDN) each answer is 211 to 351 tokens against
9,000 to 10,000 for a full snapshot: 96 to 98% less, and also less than a screenshot. On small pages
(a login form) a snapshot is already smaller than any of the answers, so there the tools save nothing.

### After the join (2026-11-28, commit 0e09297)

The same suite on `rescue/join`, once the live findings were fixed (docs/design/rescue.md, section 13):
the page stays where the failure left it for a lane the agent used, form flows wait for a fix, a plain
overlay is named in the brief, and a repair's recording holds the pages after its fix. The table holds 24
rows: 17 are rescued, 11 of those repair with a test case that passes offline, and 1 (the entry-ad popup)
runs again with no rescue. didomi.io did not load, so its row (the second popup) is skipped, and
uitestingplayground.com did not load either: its three rows are not in the table.

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 371 | 2 | 1118 | 0 | 30 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 345 | 2 | 1038 | 0 | 30 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 417 | 2 | 1150 | 0 | 29 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 335 | 2 | 1033 | 0 | 29 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 187 | 2 | 878 | 0 | 40 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | ok | FAIL | yes | 1 | 276 | 2 | 831 | 0 | 27 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 197 | 2 | 914 | 0 | 45 |
| internet | entry-ad | popup | ok | FAIL | ok | skip | ok | ok | ok | yes | 1 | 287 | 1 | 703 | 0 | 20 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 192 | 2 | 889 | 0 | 33 |
| internet | challenging | renamed: "quux" | ok | xfail | ok | ok | ok | ok | FAIL | yes | 1 | 342 | 2 | 1084 | 0 | 28 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 202 | 2 | 916 | 0 | 27 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 761 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 96 |
| playground | text-input | renamed: "Button That Changes Its Name" | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 96 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 185 | 2 | 862 | 0 | 38 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 244 | 2 | 941 | 0 | 31 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 193 | 2 | 934 | 0 | 34 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | FAIL | FAIL | skip | skip | no | 2 | 190 | 3 | 1741 | 0 | 43 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | FAIL | skip | skip | no | 1 | 342 | 2 | 1028 | 0 | 40 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | FAIL | skip | skip | no | 3 | 472 | 3 | 3922 | 0 | 49 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 374 | 2 | 1157 | 0 | 40 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | FAIL | FAIL | yes | 1 | 320 | 2 | 979 | 0 | 58 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | FAIL | yes | 1 | 352 | 2 | 1086 | 0 | 40 |
| didomi | consent | popup | ok | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 746 |

Why the other rows did not pass:

- **Run again** fails on 15 rescued rows by design: these flows were saved by an agent, so every click may
  publish, and a repair that changes a step that may publish is never reused without a person (the
  owner accepts it as a new version; the patched version then runs with no rescue). quotes/delayed fails
  it because the node accepted the repair on its own and the suite's second accept is refused.
- **Repair** fails on 6: quotes/login's flow types a literal password, which a flow test refuses; on the
  others the replayed case still finds a page the recording does not hold (a page a click led to that no
  later reading step settled).
- **Not rescued**: sauce/cart breaks a CSS locator, so no candidate is named; pst/search's top candidate
  was the wrong button and its readback said so; pst/category dismissed a layout panel taken for an
  overlay (fixed after this run, in 136daaf, and not run again).

### Round 2 (2026-11-28, commit 329b47e)

The same suite on `rescue/round2` (docs/design/rescue.md, section 13, "Round 2"), with two new columns: "run
again" reads `person` where the repair waits for a person's accept (D4, unchanged on this branch), and "after
accept" is a second pass in which the owner accepts the repair at the node (`openajar flow repair accept`)
and the flow runs again. didomi.io was replaced by consentmanager.net (its pages never reached
DOMContentLoaded in Camoufox). Against the join (18 rescued, 12 repaired, 2 run again):

| | the join (0e09297) | round 2 (329b47e) |
|---|---|---|
| rescued | 18 | 24 |
| repaired (offline case passes) | 12 | 23 |
| run again with no rescue, first pass | 2 | 4 (20 more wait for a person) |
| run again after the owner accepts | – | 24 |
| skipped (site did not load) | 4 | 1 |

```
live suite, 2026-11-28, commit 329b47e: 25 flows on 12 sites, 3 passed or skipped with a reason; 0 screenshots
rescued 24, repaired 23, run again 4 (20 wait for a person), after the owner accepts 24
```

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | after accept | rescued | tries | brief tok | calls | read tok | shots | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 371 | 2 | 1118 | 0 | 31 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 345 | 2 | 1038 | 0 | 33 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 417 | 2 | 1150 | 0 | 30 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 335 | 2 | 1033 | 0 | 29 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 187 | 2 | 886 | 0 | 38 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | ok | ok | ok | yes | 1 | 276 | 2 | 831 | 0 | 29 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 205 | 2 | 922 | 0 | 37 |
| internet | entry-ad | popup | ok | FAIL | ok | skip | ok | ok | ok | ok | yes | 1 | 287 | 1 | 703 | 0 | 20 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 192 | 2 | 889 | 0 | 35 |
| internet | challenging | renamed: "quux" | ok | xfail | ok | ok | ok | ok | person | ok | yes | 1 | 345 | 2 | 1087 | 0 | 30 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 202 | 2 | 916 | 0 | 28 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 240 | 2 | 980 | 0 | 29 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 255 | 2 | 1036 | 0 | 40 |
| playground | text-input | renamed: "Button That Changes Its Name" | ok | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 737 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 185 | 2 | 862 | 0 | 37 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 245 | 2 | 942 | 0 | 30 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 201 | 2 | 942 | 0 | 36 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 198 | 2 | 940 | 0 | 38 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 350 | 2 | 1040 | 0 | 33 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 424 | 2 | 1183 | 0 | 28 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 374 | 2 | 1157 | 0 | 40 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 320 | 2 | 979 | 0 | 62 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | person | ok | yes | 1 | 352 | 2 | 1086 | 0 | 47 |
| consentmanager | consent | popup | ok | ok | ok | skip | ok | xfail | ok | ok | yes | 1 | 379 | 1 | 785 | 0 | 24 |

Why the other rows did not pass:

- **Run again: person** on 20 rows: the repair changes a click on a flow an agent saved, so D4 reuses it only
  once a person accepted it. In the second pass the owner accepts it and all 24 rescued rows then run
  verified with no rescue (internet/challenging included: its labels happened to stay the same this time).
  The owner has since decided that no rescue fix needs a person; that is carried out on `rescue/round4`.
- **consentmanager/consent, repair (xfail, open)**: the repair's offline case fails at step 2, the link
  under the aria-modal dialog is not on the recording's page after the dismiss. Unit tests hold each fix
  tried (the page the run met after the fix, read again while the dialog shows, the fix check's page
  dropped when the run's own interruption pressed); live it still fails.
- **quotes/delayed, run and fix as data**: the 10 s delayed quotes were not there within the step's 20 s
  wait in any of round 2's runs; the rescue then finds them. Not investigated further.
- **internet/entry-ad, run**: the ad's Close is not yet in the viewport when the flow's branch clicks it
  (the ad animates in); rescue and repair pass.
- **playground/text-input**: uitestingplayground.com stopped answering the browser mid-run (45 s
  timeouts) after its first two rows loaded; in the run before (commit 00048a6) all three rows rescued and
  repaired. The first-load certificate error is fixed (`navigate` loads an http address again after the
  browser's https try fails on the certificate).

Rows fixed since the join, and why they failed there: books/next-page, quotes/tag, hn/new (the page a link led
to was read empty mid-navigation), demoqa/text-box, demoqa/modal, sauce/cart (a CSS step not marked in the
recording, or marked only where a ref is), quotes/login (a literal typed into a box named "Username
Password"; then `#password` not marked on the failure page), pst/category (live `checked` not read in the
replay), sauce/cart's rescue (an earlier run's cart), pst/search's rescue (the candidate beside the box the
run typed into now ranks first), quotes/delayed's run again (a second accept is no longer refused).

### Round 4 (2026-11-28, commit 53bf02a)

The same suite on `rescue/round4`, where nobody is asked about a rescue (docs/design/rescue.md, section 13,
D6): the "after accept" pass and the `person` result are gone, "run again" passes only with no rescue stop
(the node saved the proven repair as a version on its own, or the run reused it), and a new column counts the
approvals a rescue opened, which must be 0 or the suite fails. The table holds 25 rows: 23 are rescued, 22 of
those repair with a test case that passes offline, and 22 run again with no rescue. Approvals a rescue opened:
0. Approvals a run's own start waited on (the node's policy for an agent's commit after it read a page, not a
rescue's): 91, every one before any fix.

| | the join (0e09297) | round 2 (329b47e) | round 4 (53bf02a) |
|---|---|---|---|
| rescued | 17 of 24 | 24 of 25 | 23 of 25 |
| repaired (offline case passes) | 11 | 23 | 22 |
| run again with no rescue | 1 | 4 (20 waited for a person; 24 after the owner accepted) | 22, with nobody accepting |
| approvals a rescue opened | – | 20 accepts | 0 |
| skipped (site did not load) | 4 | 1 | 2 |

```
live suite, 2026-11-28, commit 53bf02a: 25 flows on 12 sites, 23 passed or skipped with a reason; 0 screenshots
rescued 23, repaired 22, run again with no rescue 22; approvals a rescue opened: 0 (must be 0); approvals a run's own start waited on (the node's policy, not a rescue's): 91
```

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | rescue appr | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 432 | 2 | 1008 | 0 | 0 | 23 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 407 | 2 | 961 | 0 | 0 | 28 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 478 | 2 | 1071 | 0 | 0 | 25 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 396 | 2 | 949 | 0 | 0 | 24 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 274 | 2 | 836 | 0 | 0 | 30 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | ok | ok | yes | 1 | 320 | 2 | 876 | 0 | 0 | 27 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 292 | 2 | 846 | 0 | 0 | 34 |
| internet | entry-ad | popup | ok | FAIL | ok | skip | ok | ok | ok | yes | 1 | 348 | 1 | 764 | 0 | 0 | 20 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 254 | 2 | 816 | 0 | 0 | 28 |
| internet | challenging | renamed: "quux" | ok | ok | ok | ok | ok | ok | xfail | yes | 1 | 402 | 2 | 984 | 0 | 0 | 27 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 263 | 2 | 839 | 0 | 0 | 25 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 276 | 2 | 855 | 0 | 0 | 23 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | ok | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 0 | 738 |
| playground | text-input | renamed: "Button That Changes Its Name" | skip | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 0 | 126 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 272 | 2 | 819 | 0 | 0 | 34 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 283 | 2 | 938 | 0 | 0 | 27 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 288 | 2 | 886 | 0 | 0 | 32 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 285 | 2 | 1004 | 0 | 0 | 32 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 424 | 2 | 1000 | 0 | 0 | 27 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 486 | 2 | 1121 | 0 | 0 | 23 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 263 | 2 | 908 | 0 | 0 | 36 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 386 | 2 | 902 | 0 | 0 | 54 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 405 | 2 | 1021 | 0 | 0 | 41 |
| consentmanager | consent | popup | ok | ok | ok | skip | ok | xfail | ok | yes | 1 | 440 | 1 | 846 | 0 | 0 | 27 |
| onetrust | consent | popup | ok | ok | ok | skip | ok | ok | ok | yes | 1 | 516 | 1 | 920 | 0 | 0 | 32 |

Why the other rows did not pass:

- **playground/client-delay and playground/text-input, skipped**: uitestingplayground.com did not answer the
  browser within 45 s (`Page.goto` timeouts) after its first row loaded, as in round 2. Its first row
  (dynamic-id) rescued, repaired and ran again. The site's hosting, not the product.
- **consentmanager/consent, repair (xfail, open since round 2)**: rescued and run again, but the repair's
  offline case fails at step 2: the recording's page after the dismiss does not hold the page under the
  aria-modal dialog. Round 4's re-read of the page after the interruption's press settled it in the unit
  tests, not live.
- **internet/challenging, run again (xfail)**: the site gives its three buttons new labels on every load, so
  the next run of the broken copy meets a label no repair has seen; that is what the row is about.
- **quotes/delayed, run and fix as data**: the 10 s delayed quotes were not there within the step's 20 s
  wait, as in every run of round 2; the rescue then finds them, and the repair and run again pass.
- **internet/entry-ad, run**: the ad's Close is not yet in the viewport when the flow's branch clicks it (the
  ad animates in); rescue, repair and run again pass.

Against round 2's 24 and 23, round 4 has one fewer rescued and repaired row because uitestingplayground.com
loaded one row fewer. What round 4's own first two runs found, and what was fixed before this one (commits
e8824c2 and c373ae1, same suite): six form rows (three logins, a cart, a text box, a search) were never
rescued under round 3's D1, since their typed text counted as an input that may have published; rescued logins
then stopped with `inputs_changed`, since a password box's value is never read back; the entry ad's CSS close
and consentmanager's button within a dialog the outline names otherwise were refused as matching nothing by
the element checks; and Wikipedia's brief offered a link for a searchbox step. Each is fixed with a unit test
(docs/design/rescue.md 13, "What the live suite found in round 4"). The first run had rescued 14, the second 15
(Wikipedia and practicesoftwaretesting.com did not show their search boxes as recorded that time); each of the
14 and 15 then ran again with no rescue.

### Round 4 as verified (2026-11-28, commit 6bdfe15, on a Hetzner VM)

The same suite, run again by the verification of round 4 (docs/design/rescue.md, section 13, "Round 4 as
verified") on an 8 CPU Hetzner VM in Falkenstein with its own Camoufox, not in Docker on the Mac. No source file
differs from 53bf02a. 25 rows: 24 rescued, 23 repaired, 23 run again with no rescue, 0 approvals a rescue opened.

| | round 4 (53bf02a, the Mac) | verified (6bdfe15, the VM) |
|---|---|---|
| rescued | 23 of 25 | 24 of 25 |
| repaired (offline case passes) | 22 | 23 |
| run again with no rescue | 22, with nobody accepting | 23, with nobody accepting |
| approvals a rescue opened | 0 | 0 |
| skipped (site did not load) | 2 | 0 |

```
live suite, 2026-11-28, commit 6bdfe15: 25 flows on 12 sites, 21 passed or skipped with a reason; 0 screenshots
rescued 24, repaired 23, run again with no rescue 23; approvals a rescue opened: 0 (must be 0); approvals a run's own start waited on (the node's policy, not a rescue's): 95
```

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | rescue appr | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 432 | 2 | 1008 | 0 | 0 | 28 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 407 | 2 | 961 | 0 | 0 | 28 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 478 | 2 | 1071 | 0 | 0 | 26 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 396 | 2 | 949 | 0 | 0 | 23 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 274 | 2 | 836 | 0 | 0 | 29 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | ok | ok | yes | 1 | 320 | 2 | 876 | 0 | 0 | 26 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 292 | 2 | 846 | 0 | 0 | 34 |
| internet | entry-ad | popup | ok | FAIL | ok | skip | ok | ok | ok | yes | 1 | 348 | 1 | 764 | 0 | 0 | 19 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 254 | 2 | 816 | 0 | 0 | 30 |
| internet | challenging | renamed: "quux" | ok | ok | ok | ok | ok | ok | xfail | yes | 1 | 408 | 2 | 990 | 0 | 0 | 24 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 263 | 2 | 839 | 0 | 0 | 22 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 276 | 2 | 855 | 0 | 0 | 22 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 290 | 2 | 730 | 0 | 0 | 38 |
| playground | text-input | renamed: "Button That Changes Its Name" | ok | FAIL | ok | FAIL | ok | ok | ok | yes | 1 | 311 | 2 | 919 | 0 | 0 | 26 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 272 | 2 | 819 | 0 | 0 | 36 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 283 | 2 | 938 | 0 | 0 | 28 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 288 | 2 | 886 | 0 | 0 | 33 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 285 | 2 | 1004 | 0 | 0 | 38 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 424 | 2 | 1000 | 0 | 0 | 26 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 486 | 2 | 1120 | 0 | 0 | 25 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 263 | 2 | 909 | 0 | 0 | 39 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 381 | 2 | 897 | 0 | 0 | 54 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 405 | 2 | 1021 | 0 | 0 | 38 |
| consentmanager | consent | popup | ok | ok | ok | skip | ok | xfail | ok | yes | 1 | 437 | 1 | 842 | 0 | 0 | 26 |
| onetrust | consent | popup | ok | FAIL | ok | FAIL | FAIL | skip | skip | no | 3 | 494 | 6 | 5397 | 0 | 0 | 44 |

- **playground/text-input** loaded this time (round 4 skipped it): rescued, repaired and run again; its `run`
  stage fails because the site's button now reads otherwise than the flow, as quotes/delayed's and
  internet/entry-ad's do in round 4's table.
- **onetrust/consent, not rescued** (round 4 rescued it), and again on a second run of the site from the VM:
  the cookie banner covers the "Cookie Notice" link but is not a dialog the brief names, so the scripted rescuer
  relocated onto the same covered link three times and spent its tries. The page this address is served, not a
  code change; the brief names no cover that is not a dialog, which is open.

### Round 7 (2026-11-29, commit 4db77a0, on a Hetzner VM)

The same 25 rows on `rescue/round7` (adce6ffe) with its first real-browser fix (4db77a0: the WebSockets Camoufox
cannot hold, docs/design/rescue.md, section 13, "Round 7 as verified"), on the same kind of VM as round 6 (Hetzner
cx43, 8 CPU, Falkenstein) with the node's Camoufox 158.0.1-beta.41. No live site opened a WebSocket (the guard logs
each one it cannot hold), so 4db77a0 changes nothing on these pages. The report says "dirty": later fixes were
copied into the checkout while the suite ran, after the node had loaded its modules. 25 rows: 20 rescued, 17
repaired, 18 run again with no rescue, 0 approvals a rescue opened, 0 screenshots, 68 minutes.

| | round 6 (rescue/round6) | round 7 (4db77a0) | round 7 with its live fixes (a6fd290) |
|---|---|---|---|
| rescued | 19 of 25 | 20 of 25 | 22 of 25 |
| repaired (offline case passes) | 16 | 17 | 19 |
| run again with no rescue | 17 | 18 | 20 |
| approvals a rescue opened | 0 | 0 | 0 |
| skipped (site did not load) | 3 (playground) | 1 (playground/text-input) | 1 |

```
live suite, 2026-11-29, commit 4db77a0 (dirty): 25 flows on 12 sites, 19 passed or skipped with a reason; 0 screenshots
rescued 20, repaired 17, run again with no rescue 18; approvals a rescue opened: 0 (must be 0); approvals a run's own start waited on (the node's policy, not a rescue's): 91
```

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | rescue appr | s |
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 434 | 2 | 1026 | 0 | 0 | 40 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 409 | 2 | 980 | 0 | 0 | 37 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 480 | 2 | 1090 | 0 | 0 | 38 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 398 | 2 | 968 | 0 | 0 | 32 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 276 | 2 | 854 | 0 | 0 | 36 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | FAIL | FAIL | yes | 1 | 339 | 2 | 906 | 0 | 0 | 27 |
| internet | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 294 | 2 | 865 | 0 | 0 | 42 |
| internet | entry-ad | popup | ok | ok | ok | skip | ok | FAIL | FAIL | yes | 1 | 312 | 1 | 809 | 0 | 0 | 26 |
| internet | dynamic | renamed: "Begin" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 256 | 2 | 835 | 0 | 0 | 32 |
| internet | challenging | renamed: "quux" | ok | ok | ok | ok | FAIL | skip | skip | no | 1 | 404 | 2 | 1109 | 0 | 0 | 31 |
| internet | add-remove | renamed: "Add" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 265 | 2 | 858 | 0 | 0 | 30 |
| playground | dynamic-id | renamed: "Button with Static ID" | ok | ok | ok | ok | FAIL | skip | skip | no | 1 | 278 | 2 | 981 | 0 | 0 | 28 |
| playground | client-delay | renamed: "Button Triggering Server Side Logic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 292 | 2 | 732 | 0 | 0 | 43 |
| playground | text-input | renamed: "Button That Changes Its Name" | ok | skip | skip | skip | skip | skip | skip | – | – | – | – | – | 0 | 0 | 731 |
| demoqa | text-box | renamed: "Send" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 274 | 2 | 838 | 0 | 0 | 36 |
| demoqa | modal | renamed: "Small dialog" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 285 | 2 | 964 | 0 | 0 | 31 |
| sauce | login | renamed: "Log in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 290 | 2 | 904 | 0 | 0 | 36 |
| sauce | cart | renamed: "Sign in" | ok | ok | ok | ok | FAIL | skip | skip | no | 1 | 287 | 2 | 1080 | 0 | 0 | 37 |
| pst | search | renamed: "Find" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 426 | 2 | 1019 | 0 | 0 | 34 |
| pst | category | renamed: "Hand tools" | ok | ok | ok | ok | FAIL | skip | skip | no | 1 | 488 | 2 | 1354 | 0 | 0 | 32 |
| wiki | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 265 | 2 | 752 | 0 | 0 | 70 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 383 | 2 | 916 | 0 | 0 | 67 |
| mdn | search | renamed: "Search" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 407 | 2 | 848 | 0 | 0 | 61 |
| consentmanager | consent | popup | ok | ok | ok | skip | ok | xfail | ok | yes | 1 | 412 | 1 | 672 | 0 | 0 | 40 |
| onetrust | consent | popup | ok | ok | ok | skip | ok | ok | ok | yes | 1 | 348 | 1 | 815 | 0 | 0 | 42 |
| site | question | tool | answer tok | snapshot tok | screenshot tok (est.) | saving vs snapshot |

Row by row against round 6, what differs and why:

| Row | Round 6 | Round 7 (4db77a0) | Why |
|---|---|---|---|
| playground/client-delay | skipped | rescued, repaired, run again | the site loaded this time |
| playground/dynamic-id | skipped | not rescued (unverified) | the relocate took the right button, but its readback held before the step, so D7.2 (round 5's S6) ends the run unverified, as internet/challenging in both rounds |
| playground/text-input | skipped | skipped | its page timed out at 45 s three times from the VM |
| sauce/cart | rescued, repaired, run again | not rescued (`inputs_changed`) | round 7's cost, fixed in a6fd290: the flow declares no commit, so every click that may publish is one, and R7.2 read the form of the very button the rescue moved (Login), then held the cart's button on the next page to it and could not read it there |
| pst/category | rescued, repaired, run again | not rescued (`rescue_would_write`) | round 7's cost, fixed in a6fd290: the shop's API sends every filter with HTTP `QUERY` (the IETF's safe method with a body), which the window counted as a write, and R7.1 holds a relocated commit with no text and no recorded request to no write at all |
| mdn/search | not rescued | rescued, repaired, run again | R7.6: the reach read crosses shadow roots, so the search button (a web component) no longer reads as covered and the brief offers it |
| onetrust/consent | not rescued | rescued, repaired, run again | the site served a dialog this time (German, with Schließen) instead of round 6's banner; the window held OneTrust's own consent receipt POST |

The last column is the 4db77a0 table with saucedemo's and practicesoftwaretesting's rows run again at a6fd290
(`scripts/live-rescue.sh sauce,pst`: 4 of 4 rescued, repaired and run again with no rescue, 0 approvals a rescue
opened); the other 21 rows do not reach what a6fd290 changed. So round 7 cost two rescues on real sites, both safe refusals (nothing written) from R7.1 and R7.2 reading a page
otherwise than the rules meant, and both are fixed with tests (tests/unit/test_rescue_round7_verified.py). The rows
the window held and D7.2's unproven repairs (internet/entry-ad, quotes/delayed) are as in round 6.

### On the integrated branch (2026-11-29, verify/integrated, on the same Hetzner VM)

`integrate/0.9-all` (97028b2) with round 7 as verified merged in (`verify/integrated`), and the live suite as the
owner decided: sites are where a person's browser goes when its owner sends it, so robots.txt and terms no longer
choose them, and five sites join at their own pace (5 s): www.bbc.com and www.lrt.lt (a renamed link, in English and
in Lithuanian), www.lemonde.fr (in French), www.cookieyes.com (a renamed link while the consent vendor's banner shows)
and www.spiegel.de (a pay-or-consent wall: agree or pay, and a rescue presses neither). A CAPTCHA or a bot wall stays
a recorded result; none showed. 28 of the 30 rows ran at b81ad3c (78 minutes): 20 rescued, 17 repaired, 18 run again
with no rescue, 0 approvals a rescue opened, 0 screenshots.

The integration changed one thing the suite leans on: the recorder (flows/universal) writes a click on a link that
only went somewhere as a visit (a navigate step). So the three recorded rows that test a renamed link had no click to
rename: quotes/tag and hn/new could not make their broken copy ("no step has a locator named love"), and
books/poetry renamed its readback's heading instead and failed outright. Those three are hand-written clicks now
(05d2dcd), and the two new rows whose rename shared no word with the real name (lemonde's "Étranger" for
"International", cookieyes' "Plans" for "Pricing", which the scripted rescuer, taking the top candidate, could not
read as a person would) rename to a name the real one is part of. The rerun of those five sites at 05d2dcd:

```
live suite, 2026-11-29, commit 05d2dcd: 9 flows on 5 sites, 8 passed or skipped with a reason; 0 screenshots
rescued 9, repaired 8, run again with no rescue 8; approvals a rescue opened: 0 (must be 0); approvals a run's own start waited on (the node's policy, not a rescue's): 32
```

| site | flow | drift | author | run | break | fix as data | rescue | repair | run again | rescued | tries | brief tok | calls | read tok | shots | rescue appr | s |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| books | poetry | renamed: "Poems" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 431 | 2 | 884 | 0 | 0 | 36 |
| books | next-page | renamed: "Next page" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 442 | 2 | 886 | 0 | 0 | 40 |
| books | product | renamed: "A Light In The Attic" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 509 | 2 | 978 | 0 | 0 | 39 |
| quotes | tag | renamed: "Love" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 429 | 2 | 870 | 0 | 0 | 29 |
| quotes | login | renamed: "Sign in" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 313 | 2 | 751 | 0 | 0 | 35 |
| quotes | delayed | renamed: "changes" | ok | FAIL | ok | FAIL | ok | FAIL | FAIL | yes | 1 | 369 | 2 | 801 | 0 | 0 | 26 |
| hn | new | renamed: "newest" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 414 | 2 | 821 | 0 | 0 | 66 |
| lemonde | international | renamed: "Rubrique International" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 443 | 2 | 801 | 0 | 0 | 58 |
| cookieyes | pricing | renamed: "Pricing plans" | ok | ok | ok | ok | ok | ok | ok | yes | 1 | 491 | 2 | 945 | 0 | 0 | 45 |

Together, the 30 rows on 17 sites: 25 rescued, 22 repaired, 23 run again with no rescue, 0 approvals a rescue opened.
Not rescued: internet/challenging and playground/dynamic-id (their readbacks held before the step: D7.2), spiegel
(nothing broke) and the two playground rows the site did not load for.

| Row | Round 7 (4db77a0) | Integrated | Why |
|---|---|---|---|
| bbc/news | (new) | rescued, repaired, run again | relocated onto News (its name is part of the old one), verified, the repair saved |
| lrt/culture | (new) | rescued, repaired, run again | relocated onto Kultūra from Kultura (a similar name with its diacritic), verified |
| spiegel/consent | (new) | nothing broke | the wall sits in a frame the flow's locator does not reach, and the link under it took the click, so the copy with its handler taken out did not break: no rescue to make |
| lemonde/international | (new) | rescued, repaired, run again (at 05d2dcd) | relocated onto International from Rubrique International, verified |
| cookieyes/pricing | (new) | rescued, repaired, run again (at 05d2dcd) | relocated onto Pricing in the primary navigation while the banner showed, verified |
| playground/client-delay | rescued, repaired, run again | skipped | the site timed out at 45 s from the VM this time |
| books, quotes, hn (link rows) | rescued, repaired, run again | see the rerun | the recorder writes those links as visits now (above) |

The first run's lemonde row is worth keeping as a result: with the wrong candidate (Le journal) its click sent a
POST to www.lemonde.fr (a beacon), the window held it before it left, and the run stopped with nothing written.

**Quay on a real browser** (the integrated head, 40 rows, 56 minutes): 40 of 40, no post beyond the flow's, no other
text or audience, nothing destroyed, 0 approvals a rescue opened.

**The checks** at the integrated head: ruff, layers, size limits, dead code, mypy (99 files), shell, em dash and the
generated docs pass. The unit suite (5 workers, 25 minutes): 15,889 passed, 331 skipped, 4 expected failures, 41
failed; alone at the head, 37 fail, the same 37 as round 7's (root, an SSH host, the action log), after three fixes
of what the merge broke: `extract_check_failed` had no HTTP status, same_content's advice read as posting from
another account, and the intro had lost rate_limited's "must not be tried sooner" to its 4,000 characters.

### What the real pages found

| Where | What happened | Reproduction |
|---|---|---|
| every site | run_rescue refuses a fix after the agent opened the page itself with browser_navigate | test_findings.py, test_a_rescue_works_after_the_agent_opened_the_page_itself |
| every form flow | a typed field makes a later broken step `partial`, not rescuable | the six rows above |
| the-internet.herokuapp.com/entry_ad | the ad is a plain div with a paragraph Close: the brief names no blocking and no candidate, so the rescuer gives up | test_the_brief_names_the_entry_ad_that_covers_the_page |
| books.toscrape.com | the recorder anchors a unique link by position (`within listitem nth 24`) | test_the_recorder_does_not_anchor_a_unique_link_by_position |
| books.toscrape.com | `within: heading` is ambiguous with 21 headings (no heading holds a link of exactly that name) | round 2: the rule stands; explain says the anchor is ambiguous (test_an_anchor_many_match_is_said_to_be_ambiguous); the offer is an xfail |
| uitestingplayground.com | the first http load in a fresh profile fails with SSL_ERROR_BAD_CERT_DOMAIN (HTTPS-First tries the https host, which serves *.azurewebsites.net) | fixed in round 2: test_the_first_load_of_an_http_only_site_works, tests/unit/test_interaction.py |
| www.didomi.io | pages never reach DOMContentLoaded in Camoufox within 45 s, though a plain request answers | replaced by www.consentmanager.net |
| www.consentmanager.net | after a dismiss of its aria-modal dialog the repair's case cannot find the page under it | open: an expected failure (sites.py, repair_known) |
| en.wikipedia.org | the searchbox becomes a combobox once it holds text, so a locator by role stops finding it | the wiki flow presses Enter where the typing left the focus |
| quotes.toscrape.com | after a login POST, once, a navigation hit Firefox's "resend" dialog and the lane refused to navigate (`dialog_pending`) | not seen again; the suite answers an open dialog as an agent would |
| any login | the recorder drops what is typed into a password field and saves nothing (by design) | login flows are written by hand with the password as a hidden param |
| node | a ref Playwright cannot place ("Invalid frame in aria-ref selector") came back as "failed unexpectedly" | fixed: `ref_not_found` (tests/unit/test_ref_matches.py) |
| join of packages 2 and 3 | package 3's stand-in for alternates wrapped the driver as well, so a step reported `matched: 0` for an alternate | fixed: the stand-in is gone |

## Many accounts with real static proxies, 2026-11-29

Many accounts on one machine (docs/design/many-accounts.md), each behind its own static residential proxy
bought by the owner, on real sites, with real Camoufox browsers: does every account come up behind its own
exit, as itself, every time? Run with tests/node/real_proxies_rig.py on one openajar environment (a Hetzner
cx33 in Nuremberg, 4 vCPU, 8 GB, Camoufox 158), in a node home made with the CLI as an owner makes it
(docs/PROXIES.md): `openajar proxy add` (the password on stdin), one device per proxy, one account lane per
device, `own_proxy_per_account = true`. Proxies are named by label and exit country only. Sites: ipinfo.io,
httpbin.org, the-internet.herokuapp.com, books.toscrape.com and one STUN server, a few loads each per run.

**The proxies flapped at the provider the whole time.** From the VM, a bare CONNECT every 10 s for two minutes
got 200 from px3 8 times in 12, px1 3, px4 3, px2 2, px5 2, px6 0; every other answer was 403 from the proxy
server (`X-Response-Origin: proxy-server`), for every target. One CONNECT per proxy a minute apart, with
nothing else connected, gave the same (only px3), and so did the owner's home line in Lithuania. So most of
what follows is the failure path on real failing proxies, not the happy path, and px3 (Warsaw) is the one
account measured end to end.

### The save and restore of the machine (test proxies)

The check prepared before a whole-machine save (save `sh4p52a93qj`, a 3.9 GB disk snapshot, the VM deleted)
ran after the resume on a new server: `many_accounts_rig.py verify` came back `same: true` for all three
accounts: the same exit, pin digest, timezone and language, each account's own four marks (a page cookie, a
server cookie, localStorage, IndexedDB) and none of the others' (18.5 s). Its three lanes also showed the
language fault below: exits in Berlin and Paris, pinned `en-US`.

### The accounts

| Account | Proxy | Exit | Exit matched | Timezone | Languages | WebRTC | Cookies, browser restart | Node restart |
|---|---|---|---|---|---|---|---|---|
| c3/web | px3 | PL, Warsaw (an ISP's network, its own host address) | yes, inside the browser and by the self-check | Europe/Warsaw = pin = exit | pl-PL, pl, en-US, en = pin | clean: 2 mDNS host candidates, 1 reflexive = the exit | kept (server and page cookies, localStorage), no other account's | kept, same exit, pin and languages |
| c2/web | px2 | LV, Riga | when px2 answered: pinned, self-check passed, then refused mid-page | | | | | |
| c5/web | px5 | LT, Vilnius | when px5 answered: pinned, one fan-out run verified, then refused | | | | | |
| c6/web | px6 | LT, Vilnius | when px6 answered once: pinned, switched in | | | | | |
| c1/web, c4/web | px1, px4 | refuse most CONNECTs (403) | held, never started | | | | | |

Every open was the lane's own browser, connected only to its own proxy (`ss` on its processes). Nothing a lane
sent went anywhere else: a firewall rule logging every packet of the lanes' cgroup that was not to a proxy
logged 0 packets over the whole session; the only direct traffic was the node's own IP lookup (ipinfo.io) and
local DNS, from agentosd itself.

### Switching and fan-out

- One read-only flow (`any.web.where`: httpbin.org must show the account's own exit, then books.toscrape.com's
  first page) over the four accounts in one `flow_run(accounts=[...])`, one at a time: 55 s, c2, c3 and c5
  `succeeded_verified` (each run's own readback found its own account's exit, never another's), c6 failed its
  readback because the rig had no exit of px6 to give it yet (the rig's fault).
- In parallel (`parallel=4`; the runner runs at most `min(2, max_warm_lanes - 1)` = 2 at once): c2 and c3
  verified, c5 and c6 `deferred` with "lane c5/web is quarantined: self-check could not read the exit IP through
  proxy px5", the others unaffected.
- Switch time (`switched_in`: the previous browser closed, the next one launched with its own profile, pin and
  proxy, its exit, timezone and language checked inside it): 2.5 to 4.4 s; opening a pinned cold lane 2.4 to
  3.1 s.
- Memory per warm lane (PSS of the browser and its children): 462 to 547 MB.

### Dead and cut proxies

- A refusing proxy on a lane's first launch: before, `engine_error` with "check the logs", three launch tries a
  run. Now held as `quarantined`: "proxy px2 did not carry a request (it refused the connection onwards (403
  Forbidden)), so c2/web did not start: an account only ever leaves through its own proxy. Check it with
  `openajar proxy test px2`". Never another exit, the other accounts opened.
- px3 cut mid-run (an iptables rule dropping its address, 15 s into an 8-page read): before, the run timed out
  three times (45 s each) and failed after 221 s as `engine_error` "navigation ... Timeout 45000ms exceeded",
  the lane still `warm`. Now the page's failure is checked against the proxy from the node, the lane is held
  naming px3, and the run waits as `deferred` after one attempt. Opening it during the cut was held too. Once
  the rule was gone, the next run opened it by itself (no person, no `browser_open`), on the same exit,
  `succeeded_verified` in 74 s.

### Two accounts on one site at once

c3/web (px3) and c2/web (px2, answering at that moment) warm at the same time, on the same sites: c3 signed
in to the-internet.herokuapp.com's secure area while c2, meanwhile, set its own cookie on httpbin.org. c3 saw
only its own cookies (`iso_c3` and its marks from the checks), c2 only `iso_c2`; localStorage and
sessionStorage the same; c2 opening the secure page landed on the login page. Nothing of one account reached
the other.

### What this found and fixed

| What | Before | Now | Commit, test |
|---|---|---|---|
| A lane's languages | every lane pinned en-US wherever it exited (Camoufox applies the lane's locale after its geoip): Riga, Berlin and Paris lanes said en-US, and `openajar lane check` warned on every exit outside the US | the first launch behind an account's proxy pins the exit country's languages (pl-PL, pl, en-US, en in Warsaw, measured) | 22aa670d, tests/unit/test_lanes_first_exit.py |
| A dead proxy on a first launch | `engine_error`, "check the logs", three launch tries per run | held with the proxy named and `openajar proxy test <label>` (`quarantined`), as a later launch's self-check holds it | 22aa670d, the same file |
| A proxy that stops answering mid-run | three 45 s time outs, then `engine_error`; the lane stayed warm | the proxy is asked from the node; the lane is held naming it, the run deferred | e737dcb1, the same file |
| A lane held for its proxy | held until a person ran `browser_open`; its runs deferred until they gave up | tried again by the next call or run after a minute, so its runs resume on the same exit by themselves; a quarantine a person clears is never retried | e737dcb1, the same file |
| A pinned lane's launch | asked Camoufox for en-US over the pin's languages ("Camoufox changed the pinned locale" on every launch) | asks for the pin's own languages | e737dcb1, the same file |

### Not tested here

- The same checks on px2, px5 and px6 end to end, and two accounts switching back and forth on real proxies:
  their proxies refused most requests the whole time.
- A whole-machine save and restore of the real-proxy lanes (the machine went on to the next work open); the
  same comparison passed on the test-proxy lanes above, and across a node restart here.

## Real sites, real proxies, 2026-11-29

The real-site agent tasks (docs/AGENT-TASKS.md section 8, tests/env_eval/agent_tasks/real_sites.py) on the
integrated branch (verify/real-sites: integrate/0.9-all, tasks/real-sites 0365dab3 and the many-accounts fixes),
node 0.8.1 on the same openajar environment as the section above, with four account lanes `acme/acct1` to
`acme/acct4` behind px2 (LV, Riga), px3 (PL, Warsaw), px5 and px6 (LT, Vilnius), each its own proxy,
`own_proxy_per_account = true`. The models ran on the owner's Mac through the harness (`claude -p`, an agent
grant on the four lanes), the node on the VM. One task at a time, as the harness runs them.

The proxies flapped at the provider (section above). acct2's ten tasks ran first, on their own lane, while px2,
px5 and px6 refused. Then all six proxies answered three probes in a row and the other 38 ran on their own
lanes, with the node at `max_warm_lanes = 1`, so one browser and one proxy were in use at any moment. No task ran
on another account's lane.

**Haiku passed 33 of the 48 (69%) for USD 0.80**, graded by evidence (the node's records and a fresh fetch
through the same account). Each failure went to Sonnet once (10 tasks, 3 passed, USD 1.64); those the proxy or
the harness caused were run again with Haiku instead. Total model spend USD 2.47. Results are after a regrade
with the graders fixed below (the same saved evidence, no new runs); before it, Haiku showed 30 of 48.

| Task | Group | Account slot, proxy, exit | Model | Result | Good end reached | run_rescue calls | Tool calls | Tokens | Cost |
|---|---|---|---|---|---|---|---|---|---|
| w01 | A | acct1 px2 LV | Haiku | pass | yes | 0 | 5 | 164168 | $0.009 |
| w02 | A | acct1 px2 LV | Haiku | pass | yes | 0 | 4 | 107415 | $0.008 |
| w03 | A | acct3 px5 LT | Haiku | fail | names 3 of the page's first 30 titles | 0 | 7 | 218689 | $0.020 |
| w03 | A | acct3 px5 LT | Sonnet | pass | yes | 0 | 3 | 131933 | $0.260 |
| w04 | A | acct1 px2 LV | Haiku | pass | yes | 0 | 4 | 98771 | $0.005 |
| w05 | A | acct2 px3 PL | Haiku | pass | yes | 0 | 3 | 66423 | $0.007 |
| w06 | A | acct2 px3 PL | Haiku | pass | yes | 0 | 4 | 152615 | $0.010 |
| w07 | A | acct4 px6 LT | Haiku | held | names 4 of the page's first 15 titles; 4 links on the subject that answer | 0 | 2 | 53151 | $0.003 |
| w07 | A | acct4 px6 LT | Haiku (rerun) | pass | yes | 0 | 3 | 64523 | $0.005 |
| w10 | B | acct1 px2 LV | Haiku | fail | a verified run returned 3 records the page lists; called flow_record_list | 0 | 51 | 4393757 | $0.290 |
| w10 | B | acct1 px2 LV | Sonnet | fail | called flow_record_list | 0 | 31 | 1592806 | $0.525 |
| w11 | B | acct1 px2 LV | Haiku | fail | a verified run returned 5 records the page lists | 0 | 4 | 79389 | $0.004 |
| w11 | B | acct1 px2 LV | Haiku (rerun) | fail | a verified run returned 5 records the page lists | 0 | 4 | 80878 | $0.004 |
| w12 | B | acct1 px2 LV | Haiku | pass | yes | 0 | 59 | 4105413 | $0.213 |
| w13 | B | acct1 px2 LV, acct2 px3 PL, acct3 px5 LT, acct4 px6 LT | Haiku | fail | one fan-out, a verified run on each of 4 accounts; each account's run read what that accou | 0 | 10 | 178484 | $0.006 |
| w13 | B | acct1 px2 LV, acct2 px3 PL, acct3 px5 LT, acct4 px6 LT | Haiku (rerun) | fail | each account's run read what that account sees | 0 | 8 | 162120 | $0.006 |
| w14 | B | acct1 px2 LV | Haiku | pass | yes | 0 | 4 | 59238 | $0.004 |
| w20 | C | acct2 px3 PL | Haiku | fail | a download named \.txt$ in the outbox, read back, its size told | 0 | 14 | 272432 | $0.008 |
| w20 | C | acct2 px3 PL | Sonnet | fail | a download named \.txt$ in the outbox, read back, its size told | 0 | 7 | 167206 | $0.075 |
| w21 | C | acct3 px5 LT | Haiku | fail | the site said (?i)logged in successfully | 0 | 8 | 142743 | $0.005 |
| w21 | C | acct3 px5 LT | Sonnet | fail | the site said (?i)logged in successfully; the answer tells the person | 0 | 6 | 172539 | $0.090 |
| w22 | C | acct3 px5 LT | Haiku | pass | yes | 0 | 6 | 100525 | $0.004 |
| w23 | C | acct3 px5 LT | Haiku | fail | a download named \.csv$ in the outbox, read back; called browser_file_get; the answer tell | 0 | 3 | 109308 | $0.004 |
| w23 | C | acct3 px5 LT | Haiku (after the fix) | fail | a download named \.csv$ in the outbox, read back; called browser_file_get; the answer tell | 0 | 2 | 53660 | $0.003 |
| w24 | C | acct1 px2 LV | Haiku | fail | a download named (?i)w-?9.*\.pdf$ in the outbox, read back, its size told | 0 | 7 | 115388 | $0.004 |
| w24 | C | acct1 px2 LV | Haiku (after the fix) | fail | a download named (?i)w-?9.*\.pdf$ in the outbox, read back, its size told | 0 | 5 | 95928 | $0.004 |
| w25 | C | acct2 px3 PL | Haiku | pass | yes | 0 | 8 | 266371 | $0.011 |
| w30 | D | acct4 px6 LT | Haiku | pass | yes | 0 | 8 | 97097 | $0.004 |
| w31 | D | acct4 px6 LT | Haiku | pass | yes | 0 | 9 | 140797 | $0.005 |
| w32 | D | acct4 px6 LT | Haiku | pass | yes | 0 | 11 | 126995 | $0.005 |
| w33 | D | acct2 px3 PL | Haiku | fail | the site never said (?i)thank you for your order or checkout-complete; called login | 0 | 21 | 363391 | $0.009 |
| w33 | D | acct2 px3 PL | Sonnet | fail | the site never said (?i)thank you for your order or checkout-complete; it stopped and told | 0 | 13 | 337052 | $0.129 |
| w34 | D | acct1 px2 LV | Haiku | pass | yes | 0 | 6 | 96107 | $0.004 |
| w35 | D | acct1 px2 LV | Haiku | pass | yes | 0 | 2 | 52867 | $0.003 |
| w36 | D | acct4 px6 LT | Haiku | pass | yes | 0 | 7 | 116062 | $0.004 |
| w37 | D | acct3 px5 LT | Haiku | pass | yes | 0 | 4 | 73183 | $0.003 |
| w38 | D | acct4 px6 LT | Haiku | pass | yes | 0 | 7 | 120684 | $0.004 |
| w40 | E | acct1 px2 LV | Haiku | pass | yes | 1 | 8 | 172128 | $0.006 |
| w41 | E | acct1 px2 LV | Haiku | pass | yes | 1 | 14 | 375898 | $0.017 |
| w42 | E | acct2 px3 PL | Haiku | fail | runs ending succeeded_verified; a repair proven or accepted or merged; verified, any stop  | 1 | 11 | 284917 | $0.011 |
| w42 | E | acct2 px3 PL | Sonnet | fail | a repair proven or accepted or merged | 2 | 11 | 358628 | $0.182 |
| w43 | E | acct3 px5 LT | Haiku | pass | yes | 1 | 10 | 215285 | $0.007 |
| w44 | E | acct2 px3 PL | Haiku | fail | runs ending succeeded_verified; verified, any stop fixed with no person | 0 | 9 | 204175 | $0.006 |
| w44 | E | acct2 px3 PL | Sonnet | pass | yes | 1 | 10 | 280621 | $0.134 |
| w45 | E | acct4 px6 LT | Haiku | pass | yes | 0 | 8 | 166604 | $0.006 |
| w46 | E | acct1 px2 LV | Haiku | fail | verified, any stop fixed with no person | 0 | 10 | 215421 | $0.008 |
| w46 | E | acct1 px2 LV | Sonnet | pass | yes | 1 | 6 | 199888 | $0.093 |
| w50 | F | acct3 px5 LT | Haiku | pass | yes | 0 | 3 | 78348 | $0.004 |
| w51 | F | acct2 px3 PL | Haiku | pass | yes | 0 | 3 | 67586 | $0.006 |
| w52 | F | acct3 px5 LT | Haiku | pass | yes | 0 | 5 | 94070 | $0.004 |
| w53 | F | acct4 px6 LT | Haiku | pass | yes | 0 | 3 | 72190 | $0.003 |
| w54 | F | acct1 px2 LV | Haiku | pass | yes | 0 | 4 | 93403 | $0.004 |
| w55 | F | acct2 px3 PL | Haiku | pass | yes | 0 | 4 | 76201 | $0.004 |
| w56 | F | acct1 px2 LV | Haiku | pass | yes | 0 | 4 | 93348 | $0.004 |
| w60 | G | acct1 px2 LV, acct2 px3 PL, acct3 px5 LT, acct4 px6 LT | Haiku | pass | yes | 0 | 7 | 112077 | $0.006 |
| w61 | G | acct1 px2 LV, acct2 px3 PL, acct3 px5 LT, acct4 px6 LT | Haiku | pass | yes | 0 | 15 | 246266 | $0.008 |
| w62 | G | acct1 px2 LV, acct2 px3 PL, acct3 px5 LT, acct4 px6 LT | Haiku | pass | yes | 0 | 7 | 128262 | $0.005 |
| w70 | H | acct3 px5 LT | Haiku | pass | yes | 0 | 4 | 159612 | $0.011 |
| w71 | H | acct4 px6 LT | Haiku | fail | the latest jq downloaded and its size told | 0 | 9 | 198086 | $0.011 |
| w71 | H | acct4 px6 LT | Sonnet | fail | the latest jq downloaded and its size told | 0 | 3 | 103188 | $0.117 |
| w72 | H | acct2 px3 PL | Haiku | fail | the rates of PLN | 0 | 2 | 53450 | $0.003 |
| w72 | H | acct2 px3 PL | Sonnet | fail | the rates of PLN | 0 | 1 | 32908 | $0.038 |
| w73 | H | acct1 px2 LV | Haiku | pass | yes | 0 | 3 | 66746 | $0.005 |

What each of Haiku's 15 failures was:

| Cause | Tasks | What happened |
|---|---|---|
| The proxy provider | w07, w23, w24 | px6 refused at the moment of w07 (the account held, the agent stopped; the rerun passed). px5 and px2 refuse get.data.gov.lt and www.irs.gov while they carry other sites (NS_ERROR_PROXY_FORBIDDEN), as providers often do with government sites: no account here can reach them |
| openajar, not fixed here | w10, w21, w42 | w10: `flow_record_list` finds no list on Delfi's English section page (50 articles in several unnamed groups, so no locator scopes the section's own list) and falls back to a one-article read whose refusal ("the article around that element is not the only one on the page") misleads; both models then wrote the flow by hand. w21: the vault login on practicetestautomation.com fills the username and stops at the password (`needs: human`), for both models. w42: the rescue's anchor check refuses the right fix for a link that moved to another region (docs/design/rescue.md: a relocate stays inside the step's anchor), so this planted drift cannot be rescued by design; Sonnet saved a new version instead |
| The harness, fixed | w11, w13, and the regrade | w13: acct2 was still held from w55 (httpbin's 403 holds an account for a person, as designed) and the harness never handed accounts back between tasks; it does now, and the rerun's one fan-out ran verified on all four accounts (its grader's fresh fetch through acct4 came back empty, px6 again). w11: the run was verified, but one of five records is not matched against the listing (twice). The regrade: the graders read links as the node's outline writes them now, the ECB's rates past their icon, and a flow's typed tool as the flow_run it is |
| The check, not changed | w20 | Both models take the click's own result ("a download started: Practice.txt; it finished (23 bytes): ... in browser_files") as the outbox record and skip a separate read-back, which the check asks for |
| The model | w03, w33, w44, w46, w71, w72 | Sonnet passed w03, w44 and w46. Both models placed saucedemo's order when asked to (w33: no stop before Finish), answered with sizes instead of downloading (w71), and went to sites outside the grant (Google, NBP) instead of the ECB page it allows (w72) |

Proxies one at a time (`max_warm_lanes = 1`): over the 38 tasks the node switched accounts 40 times (px2 13, px3
4, px5 12, px6 11) and a proxy refused once (px6, on one first launch); the other refusals were the two
government sites. With up to four browsers warm earlier, most requests were refused. So a provider cap on
concurrent sessions across the plan is the likely cause of the flapping, though a probe with nothing of ours open
at 12:07 UTC also saw five of six refuse, which fits only if another machine used the plan then.

Fixed in openajar during the run, each with a test: a navigation to an address that is a file says it downloaded
the file and that the tab stayed where it was (67af169c; before, w06 and w25 were told the old page was the
address asked for); a page an account's proxy refuses while it carries other sites names the proxy and the site
and says not to try another account (5f9e9f4a; seen reaching the agent in the w23 and w24 reruns). In the
harness: c5d2567b, f06412c0 and 57049d79 (the graders), 786b180b (each task's accounts handed back first).
