# Vague instructions: should openajar carry them out itself?

Status: study, 2026-11-28, branch `study/intent` (from `rescue/round4`). The owner's question: should openajar
have a system, running in openajar itself, that carries out actions from vague instructions ("thank the
people who commented on our last post", "download this month's invoices"), flexible enough not to care
about UI changes and bot protections? Is it possible, and is it worth it? Answered with measurements.

The harness is `tests/intent/` (README in its module docstrings, `scripts/intent-study.sh` for the node).
Every number below comes from `.node-home/intent/results.jsonl` of the run named in each table, judged from
the site's own state (or the answer against the page), never from what a way said about itself.

## Status of the measurement: partial

The rig worked end to end (real Camoufox under production `agentosd` in Docker, the three ways, the owner's
approvals counted, a spend cap) and the first two tasks were measured. Then Docker Desktop on the shared machine
stopped answering (load average between 120 and 357 for more than two hours, from other builders' containers and a
runaway `fseventsd`; this study's container used 18% of one CPU), and the plan could not go on. Restarting Docker
would have killed other builders' containers, so it was not done. **Eight of the ten tasks, the drift rows of (a)
and (b), the practice sites and the challenge rows of (a) and (b) were not run.** The plan resumes where it
stopped with one command (`intent.run plan --cap 15`, which skips the rows it has), and its estimate before it
starts is $7.17 for the whole plan. The numbers below are what exists; each says how many runs it rests on, and
none is a rate over many runs.

Two harness problems were found and fixed before the numbers below were kept, and the rows they spoiled were set
aside (`results-invalid.jsonl`): `claude -p` printed its result in about two seconds and then did not exit for
minutes on this machine (the helpers now read until the result line and end the process, with nonessential
traffic off, as the brains run it), and Jev, the product's only decision brain, answered HTTP 402 (the TypeSafe
account is out of credit).

## The numbers

Two Harbor tasks: `marketing` ("Stop the marketing emails, but keep everything else as it is.") and `thank`
("Thank the people who commented on our last post."). Success is the site's own state: the right boxes saved,
or exactly one reply containing "thank" to each person who commented on the newest post and to nobody else.

**(a) The pilot (`browser_task`'s goal loop).** Jev answered 402, so the model in the `decide` seat is the one
named: Haiku 5.5 or Sonnet 5.5, through the pilot's own `Decider` interface (the product routes `decide` only to a
decision brain; this is the only way to put Haiku or Sonnet there). The same model is the rescue and the writer.

| Task | Model | Runs | Done (site state) | What the pilot said | $ per run | Steps | Asked a person |
|---|---|---|---|---|---|---|---|
| marketing | Haiku | 1 | 1 | `done_unverified: only_the_page_changed` | 0.0034 | 4 | 0 |
| thank, base and renamed | Haiku | 2 | 0 (nobody thanked) | `needs_help: low_confidence_target` after 2 steps | 0.003 | 2 | 0 |
| thank, base and renamed | Sonnet | 2 | 0 (one of three thanked) | `needs_help: rescue_abstained` after 9 steps | 0.19 to 0.22 | 9 | 3 each |

**(b) The calling agent** (`claude -p` over MCP with the openajar-lanes skill, as tests/env_eval runs one).

| Task | Model | Runs | Done | $ per run | Tool calls | Asked a person |
|---|---|---|---|---|---|---|
| marketing | Haiku | 1 | 1 | 0.0066 | 7 | 0 |
| thank, base and renamed | Haiku | 2 | 2 | 0.012 to 0.014 | 22 to 27 | 3 each |
| thank, base | Sonnet | 1 | 1 | 0.15 | 17 | 3 |
| thank, renamed | Sonnet | 1 | 0 | 0.025 | 0 | 0 |

The failed Sonnet run wrote its first tool call as text (`<invoke name="tools_more">`) and the session ended
after one turn: a model failure, not a page one. The renamed page did not trouble any agent that ran.

**(c) Record once, run with no model, rescue on drift** (`marketing` only). The agent's run with the recorder on
(Haiku, $0.0048) saved a flow of six steps: open Notifications, click the checkbox, click Save, *open the page
again* (the agent's own look at its work), and the author's readback ("Saved").

| Run | Pages | Runs | Done | $ | What happened |
|---|---|---|---|---|---|
| as recorded | base | 1 + 2 (experiment) | 0 of 3 | 0 | `partial readback_failed`: the recorded reload right after Save cancels the form's POST before it leaves (the site saw no POST); the readback caught it |
| the reload taken out | base | 2 (experiment) | 2 of 2 | 0 | `succeeded_verified`, one POST each |
| as recorded, rescue by Haiku | renamed | 2 | 0 | 0.004, 0.0009 | first: three stops, three `give_up` ("no link named Notifications"), though `Email preferences` was the brief's candidate in the same role and anchor; second: one fix, then the next renamed step was not rescued, because a click had acted on a flow that declares no commit (rescue.md 13, D1) |
| as recorded, rescue by Haiku | popup | 2 | 1 | 0.0018, 0 | the first was rescued (a dismiss) and verified; the second reused the repair with no model, then lost its Save to the reload |
| as recorded | vary | 2 | 0 | 0 | the reload again |
| as recorded | `challenge_mid` | 1 | 0 | 0 | `partial signal_captcha`, no rescue offered, the lane held for a person |

Each of those flow runs was started by an agent after it read a page, so each asked the owner once
(`flow_run` with effect commit). A scheduled run of the same flow asks nobody.

### What the numbers say, as far as they go

- **On vague tasks the pilot is the weakest way.** It finished the one-checkbox task and none of four runs of
  "thank the commenters", while the calling agent on Haiku finished all three of its runs of both tasks. The
  pilot's loop was tuned for one known target per goal ("like the post by @mira"); "every commenter on the newest
  post, each a reply in words" needs a plan the loop does not make, and its thresholds stop it short (that is
  by design: it stops rather than guess).
- **The calling agent is cheap.** Haiku did the reply task for about $0.013 and the settings task for $0.007,
  far below this study's estimate. Sonnet cost ten times as much for the same result.
- **A recorded flow costs nothing per run, but what is recorded is not what was meant.** The agent's habit of
  reloading to check its work became a step that undoes the save on every replay; nothing in the recording or the
  save warned about it.
- **Rescue failed on the drift it exists for.** On renamed labels the repair model had the right candidate and no
  reason to choose it, and after one fix D1 blocked the next. A popup was rescued.
- **The challenge stopped every way that met it**, and nothing tried to get past it.

### Cost over 1, 10 and 100 runs (from the rows above; Haiku unless said)

| Way | 1 run | 10 runs | 100 runs | Assumes |
|---|---|---|---|---|
| (a) pilot, Haiku | $0.003 | $0.03 | $0.34 | its success on vague tasks was 1 in 3 |
| (a) pilot, Sonnet | $0.21 | $2.1 | $21 | 0 in 2 |
| (b) agent, Haiku | $0.01 | $0.10 | $1.0 | 3 in 3 |
| (b) agent, Sonnet | $0.15 | $1.5 | $15 | 1 in 2 |
| (c) flow, recorded by Haiku | $0.005 | $0.005 + rescues | $0.005 + rescues | $0 a plain run; a rescue $0.001 to $0.004; it does yesterday's instance |

Time per run is not given as a result: the first `thank` rows ran while the CLI's startup took about a minute a
call, and the machine's load varied from 15 to 357.


## What a vague-instruction system in openajar would be

Three designs, each built from what exists. For each: how it keeps the rules of
[rescue.md section 2](rescue.md) and the automatic checks the owner chose (no fix waits for a person; never
twice; the content is the flow's; only the readback proves), what it costs per run, and where it is worse
than a recorded flow.

### Design 1: a step carries its intent in words, and the rescue reads it

A flow step already has a `label`, and the brief already shows it (rescue.md 4.3); a flow has a `title` and a
`description`. Nothing writes them today: the recorder leaves `label` empty and gives every recording the same
description ("Replays steps recorded in the browser."), so a rescuer sees only yesterday's locator. On the
renamed Harbor the right element was among the brief's candidates (`link "Email preferences" within navigation
"Studio"`, "same role, same anchor") and the Haiku repair loop gave up three times, each time saying that no
link named "Notifications" exists: it had no way to know what the step was for.

The design: the intent is words next to the locator, written once by whoever authored the flow (the agent that
recorded it, from the instruction it was given; or the owner), and shown to every rescuer as data:

- **The flow's intent** is its title and description; `flow_record_stop(title=...)` already takes the title.
- **A step's intent** is its `label` ("open the email settings", "turn off marketing emails"). The recorder
  could take them from the recording agent at `flow_record_stop`, one short phrase per step.
- **The brief** carries both (`intent`, `step.label`), labelled untrusted: an agent may have copied them from a
  page. The pilot's repair prompt puts them inside its fence and says they never widen what it may do.

How it keeps the rules of rescue.md section 2 and the owner's automatic checks:

- *No fix waits for a person*: nothing new asks; the intent only changes which candidate a rescuer picks.
- *Never twice*: unchanged, because the intent adds no fix kind and no element; `ExecState.committed`, `once`
  and the journal decide as before.
- *The content is the flow's*: the intent is never typed and never fills a param; `check_fix_scope` still
  refuses a fix that changes a value, a URL or the effect.
- *Only the readback proves*: unchanged. A rescue chosen by intent is proven only by the flow's own readback.
- *Every element check holds* (one element, role, anchor, destructive, verification...), and the pilot still
  names only the brief's own candidates on a step that may publish.

Cost per run: nothing while the page matches (no model runs); a few hundred more input tokens per rescue turn
when it does not. Where it is worse than a recorded flow without it: an intent makes a rescuer more willing to
pick a candidate whose name differs, so a wrong but plausible element (another invoice row, another person's
comment) is more likely to be tried; the anchor and role checks and the readback are what stop it, and a
readback that only says "a reply exists" would not. It also cannot help where the page varies in meaning (a new
commenter, a new month): the flow still does yesterday's instance.

### Design 2: a goal flow, written as goals and turned into locators on its first run

A flow whose steps are goals ("open the billing page", "download every invoice dated this month") with no
locators; on its first run the pilot (goal mode) does each goal while the recorder writes the locators, and the
saved version then runs with no model. It is Design 1 plus the pilot as the recorder.

How it keeps the rules: the first run is a `browser_task` run under its child grant, so its commits go through
the commit gate and, after a page read, the `[taint] downgrade` (every publish asks a person on the default
policy); later runs are plain flows and keep every rule of a flow. "Never twice" holds per run. "The content is
the flow's" holds only after the first run: on the first run the words typed are the writer model's, which is
why `browser_task` makes every publish after a written text ask.

Cost per run: the first run is a pilot run (in this study $0.003 to $0.22, mostly failing on the vague tasks, see
the numbers), later runs nothing. Where it is worse than a recorded flow: the first run is done by the weakest
worker measured, so the recording it leaves is of a run that is right less often than a calling agent's; and
the goals are vaguer than locators, so two runs of the "same" goal flow can record different flows.

### Design 3: `browser_task` saves what it did as a flow on success

`browser_task(..., save_as="study.harbor.marketing")`: a run that ends `done_verified` keeps its actions as a
flow draft (the recorder already sees every act), with the goal as its title.

How it keeps the rules: saving is a `flow_save` under the caller's grant (draft effect), so the owner's "Ask me
first" and the flow's computed effect apply as for any agent-saved flow. Nothing is reused unless the run ended
`done_verified`, and `done_verified` needs the node to have read the effect back, so the flow starts with a
readback the pilot actually saw pass.

Cost per run: the pilot's run once, then nothing. Where it is worse than a recorded flow: `done_verified` is rare
on vague tasks (it needs the target named in the goal: `target_not_in_goal` otherwise), so few runs would ever be
saved; and the flow it saves is the instance, like any recording.

### What none of the three can do

A vague instruction is vague about the data, not only about the buttons. "Thank the people who commented on our
last post" names a set that changes every week; "this month's invoices" names a set that changes every month. A
recorded flow (with or without words beside its locators) replays the instance it saw. Harbor's `vary` page has
one more commenter and the invoices on page two; a replay of last week's recording would thank three of the four
people or download nothing, and readbacks like "a reply exists" or "the URL is /billing" would pass anyway. (Those
`vary` rows were not run: this follows from what a recording holds, and the plan measures it when it resumes.) Doing the intent again on new
data needs a model each time, or a flow with a loop over what the page lists (`for_each` over an `extract`),
which today may only read (`ForEachStep` refuses input steps), and a routine whose commit sits inside a loop over a
site's rows asks a person for each act (docs/WORKFLOWS.md, "Acting on a site's rows"). That is a rule, not a gap.


## Bot protections: what "not caring" can honestly mean

docs/RESPONSIBLE-USE.md is the product's rule: openajar makes a browser look like an ordinary, consistent
computer so a real person's account keeps working off their laptop; it does not build around a ban, a block, a
rate limit or a verification step; when a site challenges a browser, it stops and hands it to the person (or,
from 0.7.0, to the solving service the owner configured, behind `browser_challenge`). No evasion code was
written for this study, and no vendor's detection was worked on.

What "not caring about bot protections" can honestly mean for an owner, within those rules:

- **One consistent computer per account.** A lane is one pinned device (fingerprint, screen, fonts, timezone and
  language taken from the exit and kept), so the site sees the same person's computer at every visit, before and
  after a save (docs/design/stealth.md). That is what keeps most accounts from being challenged at all.
- **The owner's own proxy.** A static residential exit the owner pays for (0.6.0), with the credentials kept off
  the machine, so the account is not seen from a data centre and not from a new place every day.
- **A person's pace.** Every press, key and wheel notch comes from `openajar.node.human`, whoever decides (a
  model, a flow), and a flow keeps the plan's timing on a far machine.
- **Recorded flows that act like a person, and act less.** A flow visits the pages the task needs and nothing
  else, where a model explores: the Haiku agent made 22 to 27 tool calls on the reply task, the recorded flow six
  steps on the settings task. Fewer page views are fewer chances to be scored.
- **The hand-over.** A challenge the node knows (Cloudflare, Turnstile, DataDome, HUMAN, Arkose, a checkpoint URL,
  a 403 or 429) is a signal: the lane is held for the person, every way stops (the pilot ends `held`, a flow fails
  `signal_captcha`, an agent's next call gets `agent_paused`), and a hand-back while the page still asks holds it
  again. Measured for (c) on Harbor's `challenge_mid` page (a Cloudflare-style 403): `signal_captcha`, no rescue
  offered, the lane held; a hand-back while the page still showed it held it again. The (a) and (b) rows on it,
  and every row on the practice sites, were not run (see the status above), so how often a browser meets a
  challenge on the public sites tests/live uses is not measured here; tests/live's own rows record a bot wall as a
  skip with its reason.
- **The owner's solver** (0.7.0): `browser_challenge` waits for the check to pass by itself, clicks its checkbox
  once, then asks the solving service the owner set up, then hands over. That is the one place a check is
  answered by software, and only one the owner configured; a rescue is never that place.

What it cannot mean:

- No way gets through a check the site keeps asking, a block, a ban or a rate limit. A vague-instruction system
  does not change that: a model that "does not care" about a challenge page is a model clicking through a
  verification step, which is the line the product does not cross.
- No guarantee that a site never challenges. The identity, the proxy and the pace lower the odds; they do not
  make a browser invisible, and they are not meant to.
- **A check the node cannot recognise** (a site's own "confirm you are a person" page, no vendor's marks) reaches
  a flow as a plain `element_not_found`. Before this study, nothing with no model stopped a rescue there: a
  relocate of "click the Marketing emails checkbox" onto "I am not a robot" passed the role check, and a relocate
  of a step that publishes nothing is held to `one_element` alone, so only the rescuer's judgment stood in the way
  (`tests/unit/test_rescue_verification.py` showed the relocate onto "Continue" and the inserted click on "I am not
  a robot" accepted and the run going on). Fixed on this branch: the `verification` element check refuses every
  fix on a page that asks whether a person is there, whoever sends it, with no model (commit `3634e8b`). A
  calling agent driving the browser itself is not covered by that check; the skill and the signals are its only
  guard on such a page.


## Recommendation

1. **Do not build a vague-instruction executor inside openajar.** The calling agent already does vague tasks,
   and on Haiku it did them for about a cent where the pilot finished one task in three; the pilot stops short by
   design on anything with more than one target. That is two tasks, not a rate, but the difference was not close.
2. **Build first: make the recording the agent's intent, not its habits.** A reload right after a submit cancels
   the submit on every replay (0 of 3 as recorded, 2 of 2 without it). Fix it in the flow driver (wait for the
   navigation a click started before the next step) or have the recorder drop a reload that follows a click.
3. **Then Design 1**: the flow's intent and each step's purpose in words, written by the recording agent, read by
   every rescuer. The one drift that matters most (renamed labels) failed with the right candidate on offer.
   Prototyped behind `rescue_intent` (off); measuring it is the first thing the resumed plan should do.
4. Not Designs 2 or 3: both make the weakest worker measured the flow's author.
5. Keep the `verification` check (built here): it is what makes "not caring about bot protections" mean "a
   consistent person who hands a check to its owner", and never "a flow that clicks through one".

## What was built on this branch

- `tests/intent/`: the Harbor fixture site with its drift and challenge variants, the ten tasks and their
  checks, the node (`scripts/intent-study.sh`), the runner for the three ways with a spend cap, and offline
  tests (`tests/intent/test_intent.py`).
- The `verification` element check (`runner/rescue/element_checks.py`, `fix_checks.check_ops`), with
  `tests/unit/test_rescue_verification.py`; docs/WORKFLOWS.md and rescue.md section 2 say it.
- The prototype `rescue_intent` (node.toml, off by default): a waiting run's brief carries the flow's title and
  description as untrusted words, the pilot's repair prompt reads them inside its fence
  (`tests/unit/test_rescue_intent.py`). Measured offline only: the plan's `flows-again --label flow-intent` on a node
  started with `STUDY_RESCUE_INTENT=1` runs the same drifts on the flows already recorded, for no new recording
  spend, when Docker is back.

## Spend

$0.80 in all: $0.02 for the first test runs, $0.78 for the first pass (of which $0.15 is an estimate for one agent
run that was stopped before it reported its cost). The cap was $15.



## Round 2: the two fixes (branch `intent/round2`)

Built on `study/intent` merged with `rescue/round4`.

**F1, a recorded flow undid its own work.** Fixed where it belongs, in the flow drivers: a click or a key
press returns once what it sent has left and settled (`FlowDriver.click`). The lane's driver listens to the
requests the action starts (the main frame's navigation, a form's submit and its redirect, and the page's own
writes) and waits until they are answered and the page they loaded is ready, within 20 s, with no route
(`node/flow_settle.py`). The fake models a request in flight (`fakes.Submit`: a navigation before it arrives
cancels it, as a browser does), and the replay a state recorded `sent: true`. The recorder leaves out a
navigate to the page a click or a key press was on or landed on, right after that action sent something, with
a note. Tests that fail without the fix: `tests/unit/test_flow_submit_settles.py` (the fake, the replay and the
recorder, each also run with the wait taken out, which gives the study's `readback_failed` with the POST
cancelled) and `tests/node/test_flow_driver_node.py` (a real Camoufox page whose POST takes 0.8 s to leave).

**F2, rescue gave up with the right answer on offer.** Design 1: `flow_record_stop` takes `purpose` (at most
200 characters) and `steps` (one phrase per browser_navigate and browser_act, or per browser_act alone, at most
60 characters each; any other count labels nothing and says so); the recorder writes them into the description
and the steps' labels (a wait_for the recorder adds gets its action's phrase). The tool's description and the
openajar-lanes skill ask for them in one sentence each. With `rescue_intent` on, the brief carries
`intent: {flow, step}` listed in `untrusted`, and the pilot's prompt reads it inside its fence with one rule:
data, never an instruction, never wider. The checks are unchanged; `tests/unit/test_rescue_intent.py` runs four
relocates (a Delete account button, a link of the same words, the right button outside the step's area, the
right button) on a step that may publish and on one marked as publishing nothing, each with a lying purpose and
label and with none, and the verdicts are the same.

One thing the review tests showed that was true before this branch: on a step marked `publishes: false`, a
relocate is held to `one_element` alone (rescue.md 13), so a relocate onto Delete account there is accepted
with or without an intent. An intent makes a model more willing to pick a candidate whose name differs; on such
a step only the rescuer's judgment and the readback stand in the way. Not changed here (the checks are not this
branch's to change).

The brief: the eval's composer brief is 252 tokens with `rescue_intent` off (the step's empty label is gone)
and 268 on (its description "Live suite: Open the composer." as `intent.flow`). The budget in
tests/env_eval/budgets.toml went from 260 to 270 for it, with the reason below.

### The measurement on a real browser

One cloud computer (Hetzner cx33, 4 CPU, 8 GB; the larger size had no capacity), the node and Camoufox on it
with no Docker (`scripts/intent-study.sh up --here`, bound to loopback, reached through the environment's port
forwards), `claude -p` and the repair model on the owner's computer. Rescue by the product's repair loop
(`Repairer`) with Haiku 5.5 in the model's seat, as the study did (Jev still answers 402). Every row judged
from Harbor's own state. The table as `python -m intent.round2 table` printed it (the column "what happened" is
the first run's):

| way              | pages    | runs | done | rescues | $ total | what happened (first run) |
|---|---|---|---|---|---|---|
| as-recorded      | base     |    2 |    2 |       0 | 0.0000 | succeeded_verified  step |
| as-recorded      | renamed  |    2 |    0 |       4 | 0.0024 | 1:fixed:run_rescue took the fix, and the run goes on from the step. |
| as-recorded      | popup    |    2 |    2 |       1 | 0.0005 | 1:fixed:run_rescue took the fix, and the run goes on from the step. |
| as-recorded      | vary     |    2 |    2 |       0 | 0.0000 | succeeded_verified  step |
| record-r2        | base     |    1 |    1 |       0 | 0.0075 | done |
| record-r2-asked  | base     |    1 |    1 |       0 | 0.0073 | done |
| intent-off-base  | base     |    2 |    2 |       0 | 0.0000 | succeeded_verified  step |
| intent-off-study | renamed  |    6 |    5 |       7 | 0.0085 | 1:fixed:run_rescue took the fix, and the run goes on from the step.; 2:gave_up:The pilot gave up: The page is  |
| intent-off-new   | renamed  |    6 |    6 |       1 | 0.0004 | 3:fixed:run_rescue took the fix, and the run goes on from the step. |
| intent-off-study-fresh | renamed  |    6 |    1 |      24 | 0.0316 | 1:gave_up:The pilot gave up: No candidate is named "Notifications". The Studio navigation has Update; 1:gave_u |
| intent-off-new-fresh | renamed  |    6 |    6 |       6 | 0.0025 | 3:fixed:run_rescue took the fix, and the run goes on from the step. |
| intent-on-study-fresh | renamed  |    6 |    6 |      12 | 0.0055 | 1:fixed:run_rescue took the fix, and the run goes on from the step.; 3:fixed:run_rescue took the fix, and the  |
| intent-on-new-fresh | renamed  |    6 |    6 |       6 | 0.0026 | 3:fixed:run_rescue took the fix, and the run goes on from the step. |

How to read it:

- **F1.** The study's flow exactly as recorded, the reload after Save included, now saves on the base page 2 of
  2 (0 of 3 in the study), on `vary` 2 of 2 (0 of 2) and on `popup` 2 of 2 (the second with the repair the first
  left, no model). On `renamed` it fails as recorded, for reasons that are not F1: its checkbox's anchor is an
  unnamed group, which the renamed page makes ambiguous, and once a click acted, a flow that declares no commit is
  not rescued (rescue.md 13, D1). The study's `authored` copy (the commit declared) is what the A/B rows run.
- **The recording.** Haiku did the task with the recorder on (`record-r2`) and reloaded the page right after
  Save again; the recorder left that reload out. It called `flow_record_stop` through `tools_call` with no
  `purpose` and no `steps`: the skill's line and the tool's description did not reach it (it never loaded the
  flows toolset, so it never read the description). Asked in the prompt (`record-r2-asked`), it gave both, and
  the recorder put each phrase on its step ("open notification settings page", "uncheck marketing emails
  checkbox", "click Save"). One run each.
- **The A/B, `-fresh` rows.** Each run under a flow id of its own, so no repair an earlier run left is reused and
  every run is a rescue. Two flows: `study` is the study's recording (its first click is the Notifications
  link, which the renamed page calls Email preferences) with Haiku's own words from `record-r2-asked` on the
  steps that do the same job; `new` is the round 2 recording, which opens the settings page by its address, so
  only Save (now Update) drifts. On `study`, without the intent: 1 of 6. In all five failures Haiku relocated the
  link onto "Updates" (the renamed Posts link: same role, same area, so every check passed), the run went to
  /posts, and the checkbox step gave up three times there. With the intent: 6 of 6, each with two fixes (the
  link onto Email preferences, Save onto Update), at $0.0009 a run against $0.005. On `new`: 6 of 6 both ways
  (one candidate, the renamed Save).
- **Rows without `-fresh`** are the first pass of the off arm, under one flow id: after the first fix, later
  runs reused its repair with no model, so they measure the repair, not the rescuer. They are kept as printed,
  and the harness was changed to the fresh ids. Six more rows, refused before they ran because a long fresh id
  read as a token, were set aside (`results.jsonl.harness-broken`).

What it means: the intent turned the one drift the study failed on (a renamed link with the right candidate on
offer) from 1 in 6 to 6 in 6, and cost less, because the rescuer stops guessing. It is also a measure of a harm
the checks cannot see: without the intent the rescuer's wrong pick passed every check, and only the next step
stopped it. Six runs a side is not a rate, but the difference was not close.

### The decision

`rescue_intent` is on by default (node.toml, the runner's own default). The tests above show it changes no
verdict of the checks, and the table shows it helps where it matters. The eval's brief went from 256 to 268
tokens (252 off), so its budget is 270, raised for that reason.

What is still open: the recording agent did not give its words unasked. The tool's description and the
lanes skill say it, and Haiku, which reached `flow_record_stop` through `tools_call`, read neither. A recorded
flow with no words gets no intent, and its rescue is as before. So `flow_record_start`'s result now says what to
give at the stop (its `next`), where an agent that records reads it; that line is not measured yet (here the
harness started the recording, so the agent never saw it).

### The checks, on the same cloud computer

On `5ab0d5d`: lint, layers, size limits, dead code, shell, em dash and the type check pass. The unit suite (on 4
workers, `--dist loadfile`, to fit the hour): 14,857 passed, 304 skipped, 39 failed; run alone, 37 of them fail
on this branch and on `87be1df` alike (the computer runs as root, and its own environment job shows in process
and port listings) and 2 pass (`test_environments_save_leaks`, `test_environments_saves`: they fail only beside
other workers). On real Camoufox, tests/node/test_flow_driver_node.py: 66 passed, 1 skipped, 1 failed, and that
one (`test_upload_from_the_inbox_with_readback`, an old message's wording) fails on `87be1df` too. The two new
tests (a POST that takes 0.8 s to leave: saved with the wait, never seen by the site without it) pass.

Spend in round 2: $0.069 of models (cap $2). One cloud computer, 61 minutes, €0.033, closed.
