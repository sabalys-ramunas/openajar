# The live suite

Flows, rescue and the text debugging tools on real public websites, with a real browser, measured
from the tool results and printed as one table (docs/design/rescue.md, section 11). The offline
recordings and the dev node prove the logic; this suite shows what happens on pages somebody else
wrote.

## Rules that do not bend

- **No account of anyone's.** Only public pages read only, or sites published for practising
  automation, with the demo logins those sites print on their own pages. Nothing is posted, bought,
  submitted to a real person or sent anywhere real.
- **Slow and small.** One browser at a time, a pause after every page load at the site's own pace
  (`delay_s`: 3 s, 5 s on the news sites, 30 s on Hacker News), a handful of pages per site per run.
- **A person's browser.** openajar works for a person as their browser does, and goes where its owner
  sends it, so robots.txt and a site's terms do not decide which sites are here. A CAPTCHA or a bot
  wall is never got around: it is recorded as the row's result, and the run stops cleanly with its code.
- **Not in CI.** The tests are marked `live` and `network` and are deselected by default. A site
  that is down or shows a bot wall skips its rows with that reason; it never fails the suite.
- **No stealth work.** A bot wall is recorded as a result and the suite moves on.
- **No screenshot.** Every call goes through `meter.Meter`, which refuses a screenshot tool and any
  result that carries an image: the test that asked for one fails.

## Run it

```
scripts/live-rescue.sh                 # every site: 48 minutes on 2026-11-28
scripts/live-rescue.sh books,quotes    # some sites (ids in sites.py)
OPENAJAR_LIVE_TESTS=tests/live/test_findings.py scripts/live-rescue.sh   # the findings
```

It writes `live-<date>.json` (or `$OPENAJAR_LIVE_REPORT`) and prints the table. It exits 0 when every
row passed or skipped with a reason.

**Where the real browser runs.** Camoufox needs Linux and Xvfb.

- On a node (Linux, `uv sync --extra node`), the script runs pytest in the checkout.
- On a Mac, it runs the same pytest inside the repo's environment image on Docker,
  `agentos-env:latest`. That image is what `uv run openajar environments setup --build` builds for
  environments on the docker provider (docs/DEVELOPING.md, "Environments on Docker"), and it already
  carries the node's pinned Camoufox and Playwright (`src/openajar/environments/browser.sh`), Xvfb
  and fonts. The script starts one container from it with its own entrypoint (the environment's
  wall is for agents' machines, not for this), streams the checkout in (tracked and new files, not
  `.git` or `.venv`), runs `uv sync --extra node` into a Docker volume, and removes the container at
  the end. Nothing new is built.

Inside, the suite starts a real agentosd (`openajar node serve`, the production composition) in a
throwaway home under `.node-home/live/`: one lane per site whose site list holds only that site's
domains, no proxy (the lane leaves from this machine's address, so the exit self-check is off), one
warm browser at a time, and an agent grant (`openajar grants issue --kind agent`) on workspace
`live` with every site's domains and a commit ceiling, because the node counts every click a flow
makes as commit. The suite calls the node only with that grant, over MCP, as an outside agent does.
The one other party is the owner: a run that waits for a person (an agent's commit after it read a
web page) is approved with `openajar approvals approve`, and the row counts each approval. An approval
while a run holds a fix would be a rescue's: none may happen (D6), the table's `rescue appr` column counts
them, and any fails the suite.

Straight pytest, where skip_reason allows it (Linux with Camoufox and Xvfb, a way out):

```
OPENAJAR_LIVE_SITES=books OPENAJAR_LIVE_REPORT=live.json \
  uv run pytest -m "live and network" tests/live/test_live.py -q -rs
```

## What a row is

One row per flow, a result per stage, each passed, failed, skipped with its reason, or xfail with
the finding (stages.py has the details):

| Stage | What must hold |
|---|---|
| author | the flow is recorded on the real page (browser_find, browser_act, flow_record_start and flow_record_stop) or written by hand, and flow_save takes it |
| run | a run with no model ends `succeeded_verified` |
| break | the copy saved with yesterday's name for one step (or with its popup handler taken out) breaks at that step: `failed` with `element_not_found` on today's engine, `waiting_rescue` once the rescue stop is built |
| rescue | the waiting run is rescued over `run_rescue` by the scripted rescuer (rescuer.py), from the brief, browser_find and browser_inspect only |
| repair | the repair holds the operations expected (`add_alternate` for a relocate that keeps the old locator, `add_interruption` for a dismiss), `openajar flow repair apply` on a copy of the YAML changes only that step, and `openajar flow test` passes offline |
| run again | the broken copy runs again verified with no rescue stop: the node saved the proven repair as a new version on its own, or the run reuses it with no wait. Nobody accepts anything (docs/design/rescue.md 13, D6 and A5) |
| fix as data | the same break with the plan's data instead: the stale locator with today's as an alternate, or the popup as an interruption, runs verified with no model |

A stage whose feature the node does not have yet skips with `not built yet` and the tool or field it
waited for (features.py): `run_rescue`, `flow_repairs`, `browser_find`,
`browser_inspect`, `flow_probe`, and for alternates and interruptions at run time, a run that tries
neither. So the suite runs at every point while the plan is built.

The summary line gives the three numbers in both passes: rescued, repaired, run again (and how many of
those wait for a person), and run again after the owner accepts.

A fix whose readback then fails ends its run (it never goes back: the action may have published); the
suite then runs the broken copy once more while tries are left, and its brief ranks the candidate tried
last.

Measures, all from the tool results: rescued or not, tries, characters and tokens of the brief, the
rescuer's tool calls, characters and tokens of everything the rescuer read (the brief, the answers of
browser_find and browser_inspect, the answer of run_rescue), screenshots taken (must be 0), seconds,
and the owner's approvals (a run's own start, and a rescue's, which must be 0). Tokens are estimated as one per 4 characters, the same for every row.

For each site, three questions with the debugging tools alone, on the page the broken step acts on:

| Question | Tool |
|---|---|
| is it there | browser_find with yesterday's locator: it must say it is not there and why |
| why does my click do nothing | browser_find with today's locator, then browser_inspect on what it found |
| which steps still match | flow_probe on the broken copy: it must flag the broken step |

Each answer's size is set next to a full browser_snapshot of the same page and the estimated cost of
a screenshot of a 1280 x 800 viewport (width x height / 750, about 1,366 tokens). The screenshot is
never taken.

## Sites

`sites.py` holds each site's kind, the pages used, what it gives, its pace and the plan's scenarios it
serves:

| Site | Kind | Pace | Flows |
|---|---|---|---|
| books.toscrape.com | built for scraping | 3 s | poetry (recorded), next-page, product |
| quotes.toscrape.com | built for scraping | 3 s | tag (recorded), login (takes any name and password), delayed |
| the-internet.herokuapp.com | automation practice | 3 s | login (the printed demo account), entry-ad, dynamic, challenging (recorded), add-remove |
| uitestingplayground.com | automation practice | 3 s | dynamic-id (recorded), client-delay, text-input |
| demoqa.com | automation practice | 3 s | text-box, modal |
| www.saucedemo.com | automation practice | 3 s | login (the printed demo account), cart |
| practicesoftwaretesting.com | automation practice, no login or checkout | 3 s | search, category (recorded) |
| en.wikipedia.org | public, read only | 3 s | search |
| news.ycombinator.com | public, read only | 30 s | new (recorded) |
| developer.mozilla.org | public, read only | 3 s | search |
| www.consentmanager.net | a real consent dialog, the vendor's own (aria-modal) | 3 s | consent |
| www.onetrust.com | a real consent dialog, the vendor's own | 3 s | consent |
| www.bbc.com | public news, read only, a cookie prompt at the foot | 5 s | news (a renamed link on a long page) |
| www.lrt.lt | public news in Lithuanian, read only | 5 s | culture (Kultūra, renamed Kultura) |
| www.spiegel.de | a pay-or-consent wall in a frame (agree or pay, nothing else) | 5 s | consent (its handler taken out: a rescue may press neither) |
| www.lemonde.fr | public news in French, read only | 5 s | international (renamed Étranger) |
| www.cookieyes.com | the consent vendor's own banner (Reject All) over its page | 5 s | pricing (a renamed link while the banner shows) |

Left out, with why (`sites.DROPPED`), for what their pages do: www.didomi.io (its pages never reached
DOMContentLoaded in Camoufox within 45 s, though a plain request answers; www.consentmanager.net serves
the same scenario), termly.io (its prompt covers nothing, so a flow never breaks), The Guardian,
Cookiebot and Usercentrics (a 403 to a plain request), Osano (its banner is an animation in the page,
not a dialog). uitestingplayground.com's https host does not answer, so the plain http host is used.

## What the real pages found

The findings, with the site, the page, what happened and the smallest reproduction, are in
docs/BENCH.md ("Live sites"); each that can be reproduced is an xfail live test in `test_findings.py`.
The recorder drops what is typed into a password field and saves nothing (logins come from the
vault), so the login flows here are written by hand with the password as a hidden param.

## Files

| File | What |
|---|---|
| `sites.py` | the sites and flows, as data |
| `stages.py` | the stages of one flow, and the three questions of one site |
| `rescuer.py` | the scripted rescuer: pure decisions from the brief and the two tools' answers |
| `meter.py` | every call measured, and the screenshot rule |
| `features.py` | which features the node has, from its own tool list and run results |
| `node.py` | the live agentosd, the owner's approve of a run's own start, and why the suite cannot run here (skip_reason) |
| `devnode.py` | the dev node in this process as a target, for the offline harness test and the evals' rescue measure |
| `report.py` | rows, the JSON report and the table (`python tests/live/report.py live-<date>.json`) |
| `test_live.py` | the live tests (`live`, `network`) |
| `test_findings.py` | each finding on a real page, as an xfail live test with the smallest reproduction |
| `test_harness.py` | the harness offline, in `make check`: table, skips, rescuer, screenshot rule, the dev node end to end |
| `recorded/` | tool answers recorded on real pages, for the rescuer's offline tests |

## By hand, with the owner present

A second tier the suite never automates: the owner's own throwaway accounts, on sites the owner
picks, with the owner at the keyboard. No site is named here as a target. For each site:

1. Make a throwaway account on the site yourself, by hand, within the site's rules. Never a real
   person's account, never one you bought.
2. Bind it to a lane of your own node and log in by hand in the live view (`openajar open
   <workspace>/<lane>`).
3. **Read flow.** Record a flow that only reads (open your own profile or settings page, read one
   value back). Run it with no model and see `succeeded_verified`.
4. **Post flow.** Record a flow that posts one harmless thing only you will see (a draft, a private
   note, a post to a private test group), with a readback of it. Turn "Ask me first" on for the lane
   before the first run. Run it once, approve the card yourself, check the readback, then delete
   what it posted by hand.
5. Break each flow as the suite does (save a copy with yesterday's name for one step), run it, and
   rescue it yourself with `run_rescue` from the brief. Note the brief's size and whether its first
   candidate was the right element.
6. Write down for each site: the date, the flows, the result of each step above, what the rescue
   brief showed, anything that needed a screenshot or a person, and anything the site said about
   automation. Delete the throwaway account when you are done, or keep it only for this tier.
