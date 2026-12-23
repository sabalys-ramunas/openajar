# Changelog

All notable changes to openajar are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/) (before 1.0, a minor version may break things).

## [Unreleased]

## [0.10.1] - 2026-12-23

When an agent needs you, the live view now says why and what to do, asks you to sign in when that is what is
missing, and works on a phone. Also a fix for older accounts whose browser covers only part of the live view.

### Added

- The live view shows a card when the agent waits for you: a robot check, a security check, a sign-in, a block or
  the wrong account, with the site's name and one main button at a time (Sign in to openajar, Take over, then Done,
  hand back). Before, it said only "The agent is stopped by node".
- Not signed in to openajar? The live view has a Sign in button that brings you back to the same browser. Before,
  small text named an address to type.
- Signed in, you can open a browser's live view with an expired link, or with no link at all.
- On a phone, Zoom in shows the screen at its real size: drag to move it, tap to click.
- `openajar lane fill-window LANE` makes an older account's browser window fill its screen. An account or device
  set up before 0.10.0 kept the window size it was first given, which could be a third of the live view with the
  rest black, and nothing inside the browser could change it. The command shows what changes, and `--yes` does it:
  the browser closes and opens again at the new size, still signed in. Only the window changes, not the rest of
  the browser's fingerprint, every account on the same device gets the new window, and the earlier file is kept
  beside it. A site can read the window's size and may ask you to verify, so nothing changes until you ask.
- `openajar lane check` and `browser_check` say when an account's window does not fill its screen, with the command.

### Changed

- On a phone, who has control is on one line and the button under it fills the bar. Recording and full screen are in
  the More menu, and the bar stays above the phone's keyboard. A phone on its side has a side bar that fits.
- The form that logs a browser in to a site opens from the card when a site signed the browser out, and from the More
  menu at other times. Its button no longer sits in the bar all the time, where it looked like the openajar sign-in.
- An agent that hits a hold is told the whole hand-over at once: get the live view link, give it to you with one
  sentence on what waits there, then wait.

### Fixed

- A hand back that openajar refused, because the page still showed the check, said "Handed back. The agent
  continues." It now says what is still there and what to do.
- The login form did not work when you, signed in, opened the link an agent gave you: it kept using the agent's link,
  which may not log a browser in.
- Signing in from a link that said where to go next could lose that place.
- The login form showed the word "null" under its text.
- A live view open on a link of the owner's asked the node about the login hundreds of times a second, for as long as
  it was open.

## [0.10.0] - 2026-12-09

This version is for running openajar on your business through an agent. An account no longer stops for a yes
after every page it reads when you have said it may act on its own, its browser reaches any site unless you
limit it, one yes covers a form whose hidden tokens change, a photo goes into an account with one command, and
signing in to approve is one link. Needs you and What needs a yes are calmer, and Cmd+V pastes into the live
view. A node with no web app fetches its own.

### Added

- The owner can let agents act on what they read. In the panel, What needs a yes: After outside words can now go to
  On its own (or `openajar confirmation set after_untrusted.when auto`). A call that follows a page or an email then
  runs as its rule says, instead of stopping for a tap in openajar every time. Money and things that can't be
  undone still always ask, a business can still ask for more, and the trifecta still stops.
- Each account's site list is now optional ("Only these sites" on the account page, `openajar lane sites LANE
  limit on|off`), and off by default: the account's browser reaches any site, like your own browser. With it on, a
  listed platform's own hosts (Facebook's fbsbx.com, facebook.net, messenger.com) and the common captcha hosts
  load inside its pages, so a checkpoint's captcha frame is no longer stopped.
- Paste with your own keys in the panel's live view: while you have control, Cmd+V (Ctrl+V) types this computer's
  clipboard into the account's browser, and on a Mac Cmd+C, Cmd+X and Cmd+A work as Ctrl there, as the node's
  own /view/ page already did.
- `openajar lane file put LANE PATH` stores a file in an account's inbox for `browser_upload`, on the node or from a
  computer set up with `openajar connect` (streamed over SSH). No more base64 through the chat for a photo.
- `openajar panel login --open --approval ID` signs you in and opens that approval in your browser. It works on the
  node and on a computer set up with `openajar connect` (the code is minted on the node over SSH and goes straight
  to the browser, never into a chat). Every `approval_pending` now carries `review_url` and a `sign_in` line, so an
  agent no longer hands over a link that ends at a sign-in page it cannot explain.

### Changed

- Needs you is a calmer decision screen: the question, one line on why it stopped, what will be sent, a quiet row of
  facts, and the buttons always at the foot. A safety stop links to What needs a yes.
- What needs a yes shows one row per kind of action with a picker of named steps, instead of a grid of dots and
  paragraphs, and works at phone width.
- An account set to run on its own is no longer stopped by a request no rule reads (on a routine run); money and
  things that can't be undone still ask.

### Fixed

- An approved form whose page regenerates its hidden tokens (Facebook's `__req`, `__spin_t`, `__dyn` and the like)
  still matches its approval, so one yes is enough. A changed typed value, operation, endpoint or account still asks
  again, and a request no rule reads now binds its GraphQL operation.
- `browser_file_put` takes base64 with the url-safe alphabet, no padding or a `data:` prefix in any case, and says
  exactly what is wrong when it refuses.
- A GraphQL mutation can no longer be promoted from the gate log as a read, nor let off as one.
- A new account's browser window fills the live view (before, it could take a fraction of the screen, with the rest
  black), and Firefox's Split View is off, so a tab no longer shows a page twice side by side.
- The account page's Settings panel lost its stray divider, misaligned icon and empty gap, and the Ask me first line
  says what it covers and what it does not.
- The SSH sign-in and file scripts run as the owner of the node's home (agentos or openajar), also from root.
- A node with no web app fetches this release's prebuilt copy by itself when it starts, and the installer fetches
  it when Node.js is missing, so the link an agent gives opens the panel and not a page saying to build it.
- `openajar web install` run with no `--home` installs into the home of the node on this machine (the running node's,
  or the service user's own), not into `~/.openajar`, where the node never looks.
- The installer writes `/usr/local/bin/openajar`, as its own closing message (`sudo openajar doctor`) said; before,
  only `/usr/local/bin/agentos` existed.

## [0.9.1] - 2026-12-02

This version makes an environment open faster: the steps of an open that waited one after another run
together, and a warm machine (by default only where machines cost nothing) is ready before the next open, with
its browser running. On a paid provider a warm machine comes only after you say yes, within a daily cap.

### Added

- A warm machine by default where machines cost nothing (Docker, a machine of your own): the next open takes it
  and starts at the tunnels. On Hetzner, DigitalOcean or Morph a warm machine bills while it waits, so it comes
  only after you say yes once: `openajar vm setup`, `openajar environments setup` and `openajar setup` ask, with
  what one costs an hour and a day (`--warm` and `--no-warm` answer without a terminal). Whatever the count, the
  warm pool books at most EUR 0.35 a day (`warm_daily_eur` in environments.toml), every hour a machine waits
  counted as a started hour, inside your limits at once and your month's budget. `openajar environments warm`
  shows what is warm, why that many, and what it booked today.
- `environment_open(size="build")`, for a build or a test suite: the largest size your limits allow (`max_size`,
  and what the month's budget has room for), and `machine.build` says which and its price an hour. Measured on
  Hetzner: CPython's `make -j` took 117 s on 2 CPU, 63 s on 4 and 29.5 s on 8.

### Changed

- Opens are faster where they waited one step after another. The repository's check runs while the machine
  is planned (once the grant may open one), the calls to the provider before a server is made go at once, a
  booting machine is asked every second (a Hetzner action too, at first), the bring-up goes on the moment the
  machine answers, the tunnels connect while the setup check runs, and a public repository's clone and the
  browser do not wait for the VM's git config. A Docker machine is ready as soon as its sshd greets, not after
  three fixed checks. Hetzner, DigitalOcean and Morph keep one connection to their API instead of a new one per
  call, and the reaper reads the provider's server types before they go stale, so no open waits for them.
- An open that takes a warm machine skips what the machine did while it waited (the setup check, apt, swap),
  and the provider's labels follow it in the background. Where the browser runs on the machine, a warm machine
  runs the browser a new environment would start (a fresh device, your default proxy and its exit, its screen
  and desktop), and the open's first browser call takes it: on Docker the first `browser_navigate` after a warm
  open went from 12 s to 3.5 s. An open that would start another browser (a resumed title with its own device,
  another proxy or exit, a setting changed since) starts its own, as before.
- A save and a resume each take one step less in a row: the save's staging folder on the machine is removed
  while this computer unpacks and checks it, and the resume's while your files go back, both still before the
  snapshot and the end.

### Fixed

- A server that vanishes at the provider, or stops, while it boots is noticed within 15 s (the boot asks the
  provider while it probes SSH) instead of after the whole 5-minute boot wait, and is replaced once by a new one
  for the same machine (both started hours are booked). A prepared machine's build whose machine did not come
  up is tried once more on a new machine.
- `openajar dash` could fail while it quit, or draw into a view that was still being built, when an update came
  at that moment. A redraw now draws nothing while the app shuts down, and a view still being built is drawn
  whole when it is ready.

## [0.9.0] - 2026-11-30

This version makes an agent's everyday loop on its computer faster and lighter, lets a saved flow wait for a fix
when a page changes instead of failing, makes a flow that reads a list (a news section, then each story's page) as
easy to record as a click, runs one flow for several accounts, each through its own proxy, and makes an
environment's browser harder to tell from a person's Firefox. It also carries everything prepared as 0.8.2, which
was never published on its own.

Faster and lighter. Tool results are one line of JSON with only the fields that apply, a terminal's output comes
back within 6,000 characters, a read can wait up to 280 s in one call, and the commands of one machine share one
ssh connection. A close of a kept environment answers in seconds while the save goes on, and the next chat takes a
machine its chat let go at once. An environment's browser clicks and types at machine speed on your own app (a fill
of 200 characters went from about 53 s to under a second), while every other site keeps the human hands.

Flows that are fixed, not failed. A run whose step no longer finds its element (a renamed button, a cookie popup over
the page) stops at that step and waits for a fix: an agent answers with one of five fixes, the node checks the
element it names with no model, and a fix the flow's own readbacks prove is kept as a repair and used on the next
run. A flow that reads lists fixes its lists itself. A flow with no alternates, no interruptions and `rescue: off`
runs, hashes and journals exactly as before.

Harder to tell from a person's Firefox. A red team built its own detectors and judged the browser against Mozilla's
Firefox 158.0.1 on the same machine, first with a pretended proxy and then through real residential proxies in Poland
and Lithuania. What it found is under Fixed. Through a real exit the browser passed 33 of 35 public bot panels and
protected sites outright on both paths (an environment's machine and a server node's lane), and the other two let it
in after a challenge; nothing blocked it. What is still open is in [docs/design/redteam.md](docs/design/redteam.md).

What may need a change from you (before 1.0, a minor version may change tools and settings):

- A flow run whose step fails now waits for a fix, up to 15 minutes, instead of failing at once: runs an agent or a
  person starts wait for `run_rescue` (`rescue_default = "caller"`), and runs nobody watches are fixed by the
  browser worker within its budget (`rescue_scheduled = "pilot"`). `rescue_default = "off"` and
  `rescue_scheduled = "off"` in node.toml keep the old behaviour. The new run status is `waiting_rescue`.
- A grant's domains are matched on the host a login is typed on, as a navigation always was: a grant that lists
  only `example.net` no longer covers a login on `www.example.net`. Add `www.example.net` or `*.example.net`.
- Tool results are compact, and `terminal_exec`, `terminal_job_read`, `environment_open` and `environment()` leave
  out what is empty or at its default. Code that reads a result should take a missing field as its default.
- A new flow version whose Post click reads back the text the flow typed on the button itself is refused at save,
  with what to write instead. Versions saved before still run.
- An environment's browser keeps the language of its first launch, and only its timezone follows the exit; with
  `browser_language = "exit"` the languages are now Firefox's own list for the exit's country (`lt, en-US, en, ru, pl`
  in Lithuania), so sites see a new list from the next launch.
- Cron schedules now use croniter 7: a field that starts at its own maximum with a step (`59/15`, `23/6`, `SAT/2`)
  means that one value, as cron does, not the whole field. Write `*/15` for "every 15 minutes".

### Added

- `environment_open` gives the machine's facts in `machine.facts`: its architecture, whether you are root,
  cores, memory and free disk (as a container sees them), and each toolchain with its version (python, pip,
  uv, node, npm, pnpm, go, rust, cargo, docker, make, gcc), with `missing` for the ones it lacks. They are
  read while the machine comes up, beside its other steps, so the open waits no longer.
- `environment_pull_request(commit="<message>", close=true)` commits every change git does not ignore,
  pushes (on a new `openajar/<title>` branch when you are on the branch it opened on), opens the pull
  request with its proofs and closes the environment, in one call; `committed.files` lists what it
  committed. `push=true` pushes without a commit. Every check of a push and a pull request holds as
  before.
- `environment_close(keep_open=true)`: leave the machine as it is (jobs and servers run on) and let it
  go, so the next chat's `environment_open(title)` takes it at once. It closes later by its keep.
- `environment_open(title, read_only=true)`: any chat of the agent reads a held machine's jobs and files
  (`terminal_jobs`, `terminal_job_read`, `file_read`, `environment()`) without taking it. Nothing else
  runs with that `on`, and its calls do not count as the holder's.
- What an agent runs over its own `ssh openajar-<id>` is in the environment's call log: each command's text,
  start, exit status and the chat that held the environment show as `ssh` calls in `environment()` and the web
  app, redacted like every call, and in the live view's terminal as `(ssh) <command>`. openajar reads them from
  the machine every 5 seconds and once more before a close. Login shells, scp, sftp, rsync and exit codes work
  as before; a frozen environment, or one whose agent's grant was revoked, refuses every ssh session with the
  reason. Output is not logged, and any program running as you can use the key, so the one-chat rule does not
  hold over ssh (docs/TOOLS.md and docs/ENVIRONMENTS.md say when to use ssh and when terminal_exec).
- `openajar job wait <job id>` waits for an environment's job from a shell and prints the end of its
  output and its exit code: an agent runs it in its own background shell and waits with no model turns,
  while the job stays an openajar job.
- `openajar send <url> [paths...]` and `openajar fetch <url>`: an environment's upload and download links in
  one plain command each. send packs what the shell line packs (or only the paths given) to a temp file of its
  own, sends it and removes it; fetch takes a download, unpacks it here (or `--to`) and removes it. Both take
  only an openajar link of this computer. environment_upload and environment_download name them first and keep
  the shell lines for a computer without openajar on its PATH.
- `openajar setup agents` offers, once and only on a yes, Claude Code allow rules for `ssh openajar-*`,
  `openajar send` and `openajar fetch` in every Claude Code profile, so an agent with nobody to click allow is
  not stopped on them. rsync and scp keep asking: both can run a command on your computer.
- Machines have `pip`: the image installs python3-pip, and a machine from an older image gets pip through
  uv as it comes up. pip installs as on any dev box (`/etc/pip.conf` allows it outside a venv).
- A flow run whose step no longer finds its element can stop at that step and wait for a fix instead of
  failing (docs/WORKFLOWS.md, "Rescue and repairs"). It takes status `waiting_rescue` and carries a small brief
  under `rescue`: the one step, why it failed, the dialog in the way and a few elements that could be the
  answer, each with a ref, in under about 600 tokens and with no screenshot. `run_rescue` answers with one of
  five fixes (relocate, dismiss, insert, remove, give_up), and the run goes on from that step under the patched
  flow. A fix never changes a param, a typed value, a URL, the effect or a readback, and a run nobody fixes ends
  with exactly the error it would have had. No fix asks a person: the node checks the element a fix names
  itself, with no model (it must show, be enabled, sit outside any other site's frame, keep the step's role and
  stay inside its area, carry no word like delete, discard, log out or pay, and never be the flow's own commit
  pressed early), and a fix that fails a check is refused, naming it. The brief's `checks` says which apply. No
  fix acts on a page that asks whether a person is there. A flow that declares it pays is not rescued unless
  `rescue_pay` is on. Inputs before the flow's commit (typing the text) do not stop a rescue; the commit itself,
  or anything after it, does. While a rescue's own step acts, nothing it sets off is sent: a socket message to
  the flow's site fails the step with `rescue_would_write`. After a rescuer acted on the page during a stop, the
  run goes back to its last navigate and does the steps since then itself, so the commit posts the flow's own
  text.
- With `rescue_intent` (on by default), the brief also carries the flow's purpose and the failing step's label
  in the words of whoever saved it, labelled untrusted, so a rescuer can tell which candidate does what the step
  did. A recording agent gives them to `flow_record_stop` as `purpose` and `steps`. On a renamed page a small
  model rescued a flow 6 times in 6 with them and once in 6 without.
- A step may carry `alternates` (up to 4 more locators, tried only when its locator finds nothing) and a
  flow `interruptions` (a cookie banner, a tour: what to press when it stands in the way). Both run with
  no model, and the run's steps say which locator matched and which interruptions were handled.
- A rescued run's fix is kept as a repair, proven when the flow's own readbacks pass. The next run of
  the same version reuses a proven repair with no wait, and the node saves it as a new version on its own
  (`rescue_accept`, `proven` by default) as the rescuer's version. A repair whose reuse stops proving
  itself is withdrawn, its version rolled back, and the owner gets one notice; so does a proven repair whose
  save is refused (it shows as `not_saved`). `flow_repairs`, `flow_repair_get`, `flow_repair_accept` and
  `flow_repair_reject` over MCP, `openajar flows repairs`, `openajar flows repair accept <id>` and
  `repair reject <id> --reason ...` (Accept and Reject in the panel), `openajar flows repair apply` (it writes the
  change into the flow file in git, with a recording and a test case), `openajar connector repair export`, and
  a `flow.repaired` event carry it back to where the flow came from. `flow_stats` and `openajar flows stats`
  count runs, runs with no model, alternates matched, interruptions handled, rescues and what they cost.
- For a scheduled run nobody watches, the browser worker's `rescue` job can answer the wait itself,
  within a budget per rescue (`repair_usd`, `repair_turns`, `repair_wall_s` in the pilot's settings) that
  also counts toward the worker's day. It looks under a grant held at draft, so a click it makes while
  it looks can never publish. On a step that may publish it picks only one of the brief's own candidates,
  by its index, and a click it adds is only the brief's close. When it cannot fix the run, the owner gets
  one notification per breakage.
- `browser_find`, `browser_inspect`, `flow_probe` and `run_trail` answer "is it there", "why does my
  click do nothing", "which steps still match" and "what did that run do" in a few lines of text, with
  no screenshot. A locator whose `within` matches several elements is called ambiguous, with a locator that
  finds the one. `flow_probe(follow=true)` opens each navigation's address and probes the steps after it.
  `flow_run(trail=true)` keeps what each step changed on the page for `run_trail`.
- Flows that read lists (docs/WORKFLOWS.md, "Lists: playbooks that read"). An `extract` step holds its records
  to checks (`min_items`, a field's `required`, `pattern`, `format` and `capture`), reads again for a list a
  script renders late (`timeout_ms`), reads further pages (`more`: a next link, or a scroll) and other shapes of
  the same list (`alternates`), and fails `extract_check_failed` when its records do not pass, naming records
  and fields, never a value. A plain flow returns what it read in its `output` (`outputs` names the lists),
  labelled untrusted, and ends `succeeded_verified` when every list passed its checks. A `for_each` visits each
  item's page, and `count` takes fewer items in a run.
- Recording a list: `flow_record_list(on, ref)` with any element inside one item finds the repeating items,
  proposes the fields and shows the first item's values; `fields=` renames or drops, `field=` adds one, and
  `each=true` on an item's own page makes the steps that opened it a loop over every item.
  `flow_record_stop(on, purpose, steps, params={...})` turns literals into params (a number becomes the
  count, and with no params the result lists `suggested_params`), and a flow that only reads lists runs once
  before it is saved, and is saved only when its data passes its checks. The recorder writes what it saw as
  checks, a link or a search sent with GET as a visit to its address (a read, so the flow never asks before it
  runs), a menu choice the next address carries as part of that visit, a list with a next link with its further
  pages, and clicks on items' download links as a loop of visits.
- A read flow's list that stopped passing its checks is fixed by the node with no model: it waits longer for
  a slow page, finds the list's new shape, narrows rows of another kind to the element every story holds, tries
  the page's own next link, or scrolls for a list that now loads as you scroll. A field found by its place
  checks what came before it, so text the page moved fails instead of reading its neighbour. Each lesson is a
  shape or a wait, never a check, at most 3 a run, and becomes a repair proven by the list's own checks.
- One flow for several accounts on one machine (docs/design/many-accounts.md). `flow_run` and the typed tool
  of a pattern flow take `accounts` (a list of browsers, or a pattern like `*/linkedin`), `per_account` (each
  company's own params) and `parallel`; a connector tool takes `accounts` as surfaces; the schedules API and
  `openajar flows schedules add --accounts` make one schedule per account. A fan-out is one id (`fan_...`)
  for run_status and run_cancel, with a run per account: its own approval, pace, holds and signals, so a
  captcha on one account stops that account only. At most 10 accounts.
- The same post from several accounts of one site is refused (`same_content`): in one fan-out, or when
  another account posted it there within a day, whoever queues it. Text is compared folded and
  near-identical, media by its bytes and, for images, a difference hash. Reads, drafts and downloads fan
  out freely.
- `own_proxy_per_account` in node.toml (off by default): an account lane with no proxy of its own, or on another
  account's exit, does not start. Every warm-up now also compares the new browser's timezone and language with
  its pin and records a `switched_in` event (proxy, exit IP, timezone, language, pin, seconds).
- deploy/templates/hetzner/sleep.sh and wake.sh: a node sleeps whole (a clean shutdown, a disk snapshot,
  the delete) and wakes from its newest snapshot with every account as it was.
- The dev node's site can be broken on demand (a cookie popup, renamed buttons) at
  `https://social.example/dev/switches`, with a flow to try rescue on.
- `openajar lane redteam --vm` runs the red-team bench on a machine against an environment's browser as it is
  really launched (`browser = "vm"`): the production launch, the control script, the pinned device, the
  keyboard and the hand, on a screen of the bench's own. `--exit-country LT` pretends a proxy there, and
  `--proxy-file F` uses a real one: each launch asks where it exits and goes out through it, as an
  environment with the owner's proxy does. With `--gauntlet` that browser visits the public panels and
  protected sites, which only a server node's lane could do before.
- The browser has a sound device. A page on a machine with no sound server read an audio output of 0 channels
  at 44100 Hz. Now it reads a stereo output at 48 kHz, on an environment's machine (PulseAudio with an output
  that plays to nowhere, which `browser.sh` installs and an older machine gets as it comes up) and on a server
  node (`deploy/install-node.sh` installs it).
- A letter the screen's keyboard layout has no key for (Lithuanian text at a German or an English exit) is a
  real key press now, on a second layout that has it, as a person with two layouts types. It was inserted as
  text with no key at all, which the red team's keyboard check caught on every visit.

### Changed

- `environment_open`'s result keeps what the agent needs next: `next` is about half as long, `machine` is
  its size and facts with the bigger sizes in one line, `ssh` is the command and an `rsync` line, and
  `links` has no note (environment() keeps it). `environment()` leaves out what is empty, what the open
  already gave the chat (facts, ssh, lanes, when it was created and ready, the prepared machine) and the
  bring-up's steps once the machine is ready.
- Tool results are one line of JSON instead of indented by two: the same keys and values in about a fifth
  fewer characters. A terminal, file or browser result names its environment (`environment: {id, title}`)
  once per handle (or session) and machine, on the first call, not on every call.
- `terminal_exec` returns stdout, stderr and exit_code, and any other field only when it applies (duration_s
  from 10 s, the full sizes and a `note` on reading the middle when the output was cut, timed_out, signal,
  oom, a base64 encoding). Its output is at most 6,000 characters of the result by default (a newline counts
  two), its start and its end; `max_bytes` still asks for more. `echo ok` came back as 339 characters for 3
  of output.
- `terminal_job_read` gives the job's state and output, not again what `terminal_job_start` returned
  (`terminal_jobs` still lists every field), within 6,000 characters by default. `terminal_job_start` and
  `terminal_job_cancel` leave out fields at their default and the command they were just given.
- `terminal_job_read(until_exit=true)` and `until_port` wait up to 280 s in one call on Claude Code and Codex
  (they keep a call alive while it sends progress; 120 s on any other client), so a 7-minute build is two
  reads instead of four. A job still running when the wait ends comes back as the last lines of its output,
  with where the skipped part starts.
- `run_status(id, wait_s)` waits, at most 120 s, and answers as soon as the run ends or stops for a fix or a
  person, so an agent no longer polls a run.
- `file_edit` takes several changes to one file in one call: `edits=[{"old": ..., "new": ...}, ...]`, applied in
  order, all or none (an edit that does not apply leaves the file as it was, and says which one). `old` and
  `new` work as before.
- The environment skill and the server instructions no longer forbid a read inside a command: `grep -n`,
  `sed -n` or `| tail` in a command that runs something is the fast way; a whole file still goes through
  `file_read` and `file_edit`. They name `edits`, the one-call pull request, the longer waits and
  `openajar job wait`, and `tools_more("ui_check")` for page checks (it returns only ui_check's arguments).
- An environment's browser works its own app at machine speed. On localhost, a private address or the
  machine's own address, `browser_act` clicks with no look, no overshoot and no held button, types the text in
  at once (a newline or a tab still a real Enter or Tab), takes a select's option at once and scrolls with a
  jump: a fill of 200 characters went from about 53 s to under a second, a click from about 4.5 s to about 1 s
  (measured on localhost, docs/ENVIRONMENTS.md "Fast hands on your own app"). Whether a page is the app is
  decided from its address and the address of the frame the element is in, so a public site named like
  localhost or a payment frame inside the app keeps the human hands, as does every other site.
  `fast_hands = false` in environments.toml keeps the human hands on your app too.
- An act's read-back no longer always waits 2.5 s when the element itself does not change (a Save or Add
  button that stays as it was): it ends once the page has had no request in flight and no change for 300 ms,
  on every site. A click like that on a real site went from about 4.5 s to about 2 s; a page that keeps
  loading or changing still waits the 2.5 s, and an element that changes is read back as before.
- `browser_snapshot` outlines are shorter, so more of a long page fits in one: a link's target is on the
  link's own line (`link "Next" [ref=e3] -> /next`) instead of a `- /url:` line under it, `[cursor=pointer]`
  shows only where it is what makes an element actionable, and a nameless wrapper of a single element is left
  out. Pages that fitted before take 8 to 13% fewer tokens with the same refs; the saved Hacker News front
  page now fits whole (227 refs, was 178), Wikipedia's article shows 238 refs (was 170). Flow tests, site API
  discovery, the pilot and keep-alive visits read both the new form and the old one.
- The agent's ssh entry shares one connection among its commands (`ControlMaster auto`, the socket in
  `~/.openajar/ssh/<id>/`, `ControlPersist 300`), through a hop too: after the first, a command takes about
  15 ms instead of a new login (114 ms). The connection ends before the entry and its key go.
- terminal_exec, file reads and writes, a job's status and the node's own checks on an environment share one
  ssh connection per machine instead of a new login each: a master that hangs or refuses is noticed and left
  alone, and ssh's words about it never reach a result; a timeout still holds and ends what the command
  started; a cancelled call ends its processes on the machine; the connection ends with the machine's lane and
  when the node stops. `OPENAJAR_SSH_MUX=0` turns it off. A job's reader ends as soon as it has sent a finished
  job's end, and `environment()` asks the machine for git and ports at once.
- `environment_close` of a kept environment (keep "save", the default) answers in seconds with
  `state: "closing"`, instead of holding the call while the whole disk is snapshotted (31 to 200 s on
  Hetzner). The snapshot and the delete go on in the background on the node, so the title can always be
  resumed, and nothing is lost on the way: the machine is deleted only once the save reads back whole; a
  node that is killed or restarted during the save finds the close on its record and saves it again on
  start (the services the snapshot had stopped come back on a resume); a save that fails keeps the
  machine, gives it back as ready and tells you. `environment()` shows the save's step and its end.
- `environment_open` of a title whose last chat's close is still saving waits for that save and resumes
  from it, never a second machine from an older save. With `wait_s=0`, or past 150 s, it says
  `environment_not_ready` and opens nothing: call it again in a minute.
- The next chat continues on the same machine as soon as the chat that held it has really ended, instead
  of being refused for 10 minutes after the old chat's last call. The evidence: the agent said
  `environment_close(keep_open=true)` (the person asked to leave it open, or a build runs on for a later
  chat), the chat's MCP session ended, or the stdio bridge that carried its handle exited (`openajar mcp`
  lets go of the machines its chat opened). Two chats that are both live are still refused.
- `environment_in_use` says first how to get that machine (take over now, from when, or at once when
  its chat lets it go), then how to read it, and last that another title starts a new machine without
  the work.
- A grant's domains are matched one way: a `login` or `vault_fill` is now judged by the host the login is typed
  on, as a navigation is, not by the vault entry's registrable domain. `portal.example.net` covers that host
  alone and `*.example.net` the hosts under it, so an owner no longer needs both `example.net` and
  `*.example.net` for one site; a grant that listed only `example.net` no longer covers a login on
  `www.example.net` (a navigation there was already refused). `denied: domain` names the value that covers it.
- `tools_more(toolset)` answers a line a tool (its name, what it does, its arguments, `?` for an optional one);
  `tools_more("<a tool's name>")` gives one tool whole. `tools_more("accounts")` went from about 10,000
  characters to under 3,000.
- The toolset summaries say what each holds in a person's words: a saved routine or playbook is a flow, a
  workflow is an automation on a schedule or a trigger. `tools_more("routines")` (or "playbook", "downloads",
  "passwords") answers which toolset to ask for, and the workflows listing points to `flow_run`. Each caller
  hears which toolsets it can load, and a grant of account browsers alone reads about them first.
- `browsers_list` gives each account browser's `for` (its sites and account, in one line) and the `page` a warm
  one is on. A browser call with no `on` and no environment names the account browsers to pass, with their sites.
- An account lane's first launch behind its own proxy pins the languages of the country the proxy exits in
  (lv-LV, lv, en-US, en for Riga), beside the exit's timezone, as docs/PROXIES.md always said and as an
  environment's browser already does. Before, every lane was pinned en-US wherever it exited, and
  `openajar lane check` warned about it. A pinned lane keeps its pin (and Camoufox is asked for the pin's own
  languages), a locale set on the lane stays, and a lane without a proxy is as before.
- A proxied account lane launches with DNS prefetch, the predictor, link prefetch and HTTP/3 off, and
  with the quiet prefs environments' browsers already had (no failover to direct, no connectivity checks,
  no DoH, no telemetry or Safe Browsing polls), so nothing it sends leaves another way than its proxy.
- Cron schedules use croniter 7.0. A field that starts at its maximum with a step (`59/15 * * * *`) now fires
  at that one value, as cron does; before it fired across the whole field. Write `*/15` for "every 15".
- An environment's browser keeps the language of its first launch. With `browser_language = "exit"` the
  language came from the exit's country on every launch, so an environment whose proxy moved from Warsaw to
  Vilnius came back as a Lithuanian Firefox with the same device: a sign on any site with an account. Now the
  first launch's language is kept with the device (in its pin, so a save carries it) and only the timezone
  follows the exit, as for a person who travels. An environment pinned before this release keeps the language
  of its next launch. Fixed tags in `browser_language` still count on every launch.
- With `browser_language = "exit"` the browser's languages are those of the Firefox a person at the exit
  installs: `lt, en-US, en, ru, pl` in Lithuania, `de, en-US, en` in Germany, `es-ES, es, en-US, en` in Spain,
  with Intl's locale the build's own name (`lt`, not `lt-LT`). The lists are Firefox's own and were checked
  against Mozilla's Firefox 158.0.1. Sites will see the new list from the next launch.

### Fixed

- A close always ends with the machine deleted and the record closed, or says what is left. An environment closed
  with forget and discard lost its ssh entry and its browser lane, then its close stopped before the machine's
  delete and never ended: no error was logged, the record stayed `closing`, the reaper skipped it while that
  close counted as running, and the machine stayed ready and billed. Each step of a close before the delete now
  has a time limit and its own error (logged, and left behind), a background close's failure is logged and
  listed in its calls, and a delete that does not end is the new error `machine_left`, which names the machine
  and `openajar vm destroy <vm id>`, keeps the record `closing` and is tried again on the reaper's next pass.
- `openajar environments close` asks the running node (agentosd, or `openajar local`'s service) to close it at
  once (`POST /api/environments/{id}/close`, the owner in person) and says what became of the machine. With no
  node running it deletes the machine itself, as `openajar vm destroy` does, instead of promising a pass that
  would not come; a keep "save" one without `--discard` says only the node saves it.
- A machine that failed before the provider made a server bills nothing, so failed starts no longer fill the
  monthly budget.
- A save of a repository with a relative link inside it (the openajar repository's own
  tests/fixtures/site/fingerprint.html) saves the link as it is, and the resume brings it back as one. A link is
  judged by where it ends once the archive's own links on its way are followed; one that ends outside /work and
  the kept folders refuses the save naming the link, its target and the fix. A file that goes between the list
  and the pack (a job's log, a test's temp file) no longer fails the save, and a file tar cannot read is named
  with what to do, instead of tar's "Exiting with failure status due to previous errors" on every try.
- A flow's click or Enter that submits a form waits for the page it posts to. Before, the next step's navigate
  could cancel the post in flight, so a post flow (fill, click Post, read the list back) ended partial and the
  site never saw the post.
- `login` on a page whose login fields have no form (a `<div>` of inputs whose Submit button runs a script, as
  practicetestautomation.com's practice login) clicks that button instead of pressing Enter, which sent nothing
  there, so the login ended `needs: "human"`. The button is the one usable submit button after the fields in the
  smallest box around them, with no form of its own and no "continue with" hints, chosen by structure and checked
  again before the click; with none or several, Enter as before. A page with a form is sent as before.
- A click after the browser's process died answered `form_changed` or `ref_not_found`; it now answers
  `browser_restarted`, which names the page the browser was on and the `browser_navigate` that goes back, and the
  first snapshot after a restart says the tab is new. `browsers_list` shows it as `was_on`.
- `file_read` and the other machine tools, on a grant without exec, told the agent to ask for the exec special.
  They now say that a browser's download is in `browser_files`, and `browser_file_get` gives every file with
  `fetch`, the command the person runs to copy it to their computer.
- `browser_navigate` to an address that is a file (an XML feed, a release asset) said nothing of it and answered
  with the page the tab stayed on, as if it were the address asked for. It now says the file was downloaded
  (`download`: its name, size and id in `browser_files`) and that the tab stayed where it was.
- An http address whose https host has another name's certificate (the browser tries https first) loads.
- A proxy that carries nothing on a lane's first launch (refused, 407, silent) holds that account with the
  proxy named and `openajar proxy test <label>` to run, as a later launch's self-check does, so its runs
  wait and an agent gets `quarantined`. Before, it failed as `engine_error` with "check the logs" and each
  run tried the launch three times. Nothing starts without the proxy.
- A page that fails because the account's proxy stopped carrying requests (NS_ERROR_PROXY_*, a time out) is
  checked against the proxy from the node; when it does not answer either, the lane is closed and held with
  the proxy named (`quarantined`) instead of a run timing out three times as `engine_error`. Measured with a
  real proxy cut mid-run: the run waits as deferred after one attempt instead of failing after 221 s. A lane
  held only because its proxy did not answer is tried again by the next call or run once a minute has passed,
  so its runs resume on the same exit by themselves when the proxy is back; a quarantine a person clears is
  never retried.
- A page an account's proxy refuses while it carries other sites (NS_ERROR_PROXY_FORBIDDEN: many providers do
  not carry government sites) names the proxy and the site and says not to try another account, instead of a
  bare `engine_error`; the lane stays open for its other sites.
- The browser's own clock zone no longer shows beside the claimed one. Camoufox's timezone reaches scripts
  only: `document.lastModified`, a page dated by its server and XSLT's date-time were written in the machine's
  zone (UTC), one hour behind the page's own scripts at a Warsaw exit and two at a Vilnius one. No real Firefox
  has two zones. The browser's process now starts in the claimed zone (`TZ`), on an environment's machine and
  on a server node's lane, and all of them agree.
- WebRTC no longer lists candidates that no server gave. The browser was handed the exit's address for WebRTC,
  and Camoufox wrote candidates from it: a public address from a STUN server that does not exist, candidates
  under the relay-only policy, all beside a connection that had failed in 5 ms behind a proxy. No Firefox
  setting gives that mix. The browser gets no such address now. Behind a proxy it lists no candidates and
  sends nothing, as a Firefox does whose WebRTC is kept to its proxy; with no proxy it gathers as stock Firefox
  does. A pinned lane on a server node keeps the address in its pin, as the record of its exit.
- On a plain-http site the browser's forwarder no longer answers a page in openajar's name. A page on an
  `http://` origin could read `openajar egress: ...` and an `X-Agentos-Egress` header as the answer to a
  request of its own (one with a 70 KB header, or any request while the proxy refused). On an open network the
  forwarder now closes such a connection with no answer, which is what a browser with no proxy has when a
  connection fails, and it carries a request head of up to 2 MB (it stopped at 64 KiB).
- A proxy that refuses a connection for a moment no longer costs the page a resource or the agent a
  navigation. Some providers answer a request now and then with 403 or 429 (a connection allowance used up);
  the browser got a 502 for it. The forwarder now asks such an upstream again on a new connection, twice at
  most, after waits that differ each time. A refusal of the credentials (407), and a 502 or 503 (how a proxy
  says that a name does not exist), are final at once.
- The browser's forwarder keeps Firefox's patience. It gave up on a connection after 15 s (Firefox waits 90)
  and cut a connection nobody spoke on at 300 s, so a silent WebSocket or a long poll ended there; both were
  constants a page could time.
- The `Accept-Language` header of a proxied browser had the q values of a Firefox before 2026
  (`lt-LT,lt;q=0.8,en-US;q=0.5,en;q=0.3`). Firefox 158 sends steps of 0.1, and the browser now makes the header
  itself from its languages, in pages and workers alike.
- A restore of sign-ins no longer leaves a key named after openajar in a site's own local storage, where any
  page of that site could read it. Which sites are restored is kept on the node, a saved state never carries
  the old key, and a browser on the node takes it out of each site it visits.
- The browser server on a machine listened on a known port of 127.0.0.1 (47613), which a page in that browser
  could find. It now listens on an address and port of the machine's loopback drawn for each environment.
- A page can no longer open openajar's own ports on the machine's 127.0.0.1 (the git gateway's 3129, the
  network's proxies): the browser refuses them as it refuses its own banned ports, with the errors of a closed
  port. Every other port of the machine stays open to your own app.
- About one first launch in sixty claimed a 2048 pixel wide screen on the machine's 1920 one, and kept it as
  the environment's device. The screen a page reads is now always the one the browser runs on.
- A browser in a docker machine on this computer, with no proxy, said UTC while it went out from this
  computer's own address. It now claims this computer's timezone and address, looked up as `this-computer`
  looks them up.
- A plain `http://` request through the browser's proxy reached the site with `Connection: close` at the end
  of its headers, and every request on a connection of its own, which no Firefox does. Requests now arrive line
  for line as the browser wrote them, on connections that are kept as the browser keeps them.
- One wheel notch read as 8.25 lines (181.5 px) on every lane and environment: a multiplier set for an older
  build. Nothing is set now, and a notch reads as a real wheel's in Firefox on Linux: 6 lines, 132 px (measured
  on Mozilla's Firefox 158.0.1 with an X wheel click).
- Every press landed in the middle 40% of its target, drawn flat with hard edges. Presses now fall around a
  point near the middle with a hand's spread and tails, a little differently on each lane.
- Letters typed at a dropdown to pick an option were down for 0 to 2 ms. They are held as every other key.
- A dialog nobody answered was dismissed at exactly 60 s. Each one now waits its own time, about a minute.
- A restart of an environment's browser brought back a site's cookies and local storage but not its IndexedDB.
  Its databases are now kept with the sign-ins, across a restart and a save (up to 3 MB; the sign-ins go first).
- A page's request to an address no site can be at (a private one) was answered in milliseconds by the
  browser's proxy. On an open network it now waits, as in a browser with no proxy.
- Shift and AltGr pressed for a letter on the machine's keyboard went down in the same instant as the letter.
  They go down before it and come up after it now.
- A chord (Control+v) went down as one: both keys in the same millisecond. The modifier goes down first now.
  The same for a capital with a diacritic on a server node's lane.
- A server node's Linux lanes read every canvas and WebGL picture back as random data, new on each read (a
  flat fill was not flat), since their GPU got a name. They read what the node draws now, for new lanes and
  pinned ones alike; the old pin is kept beside the new one.
- A file was in an upload field with no press on it, or 30 ms after one. The field is pressed now and the
  file picked after the time a person takes.
- A dropdown in an environment's browser sent the page an arrow key and a change for every step. It is opened
  with a real press and its open list moved with real keys now, so the page sees one change, as from a person.

## [0.8.1] - 2026-11-27

This version stops openajar from losing your work, and makes downloads work in an environment's browser.

What was lost before, and is not now. An environment's machine could be deleted before its work was saved:
when your computer was off or asleep through the environment's time limit (the usual overnight case), when a
reboot or a Docker Desktop restart left the machine stopped, when `vms.toml` or `environments.toml` did not read
at a start, and when one server list missed a machine. Staged work was missing from a save of the files. The
rule now: a delete needs positive evidence, and silence (not listed, not readable, not answering, past its
time) is never permission. The list is under Fixed.

Saves you may have lost track of. Up to 0.8.0, a new local agent grant (after its 90 days, a freeze, a revoke,
or new default terms) could not see the saves, open environments and title-bound logins of the one before: the
agent got `saved: []`, and its title opened a new, empty machine while the old one kept billing. The grant is
now renewed before it ends, and a replacement keeps the computers. If it already happened to you, run
`openajar environments adopt` once after updating: it lists what earlier grants of this computer left behind,
and `openajar environments adopt --yes` gives it to the agent you use now. Nothing is deleted.

Deletes by id read the object back first. 0.8.0, its new providers for your own machine and DigitalOcean
included, deleted a server, a container, a snapshot or an image by its bare id. 0.8.1 reads each one back first
and deletes only what carries this home's label, on Hetzner, Morph, DigitalOcean, Docker and your own machine:
a Hetzner project can hold your production servers too.

Downloads work now in an environment's browser that runs on its machine: a file lands in the browser's outbox
and in `/work/downloads` there, where every download failed before.

Nothing you set up needs to change.

### Added

- `openajar environments adopt` lists the saves, open environments and title-bound logins that earlier agent
  grants of this computer left behind (revoked or expired, same agent), and `--yes` gives them to the current
  grant, once. Nothing is deleted; an open machine it moves is let go, so its title takes it back at once; a
  title the current grant also has stays the current one's, and the moved one is named "<title> (earlier)";
  another agent's computers are listed as left alone. The move is an `environments_adopted` row in the action
  log. `openajar local start` and `setup agents` say when there is something to adopt, and `openajar
  environments saves` marks those saves "(earlier grant)".
- The error `saved_by_earlier_grant`: `environment_open` with a title the agent had under an earlier grant of
  this computer is named, and opens no empty machine beside it; `environment()` lists such titles as `earlier`.
  Both tell the agent to ask you to run `openajar environments adopt`.
- The service renews this computer's agent grant before it ends (after 72 of its 90 days, checked at its start
  and every 6 hours) and stores the new token where Claude Code and Codex read it. The old grant is not revoked,
  so chats open at the time keep working until it ends. `openajar local start` and `setup agents` renew it too,
  one at a time with the service, so one grant is issued and the token and the connection name the same one.

### Fixed

- A computer that was off or asleep through an environment's time limit plus 15 minutes (the usual overnight
  case) no longer loses the work. After the start or the wake the VM reaper could delete the machine before
  the environments' reaper had saved it: 10 of 12 restarts on Docker and 2 of 2 on Hetzner. The VM reaper now
  keeps an environment's machine while a save or close of it runs, until the environments' reaper has
  finished a whole pass since the start or the wake, and for 15 minutes of awake time from when it first saw
  the machine past its limit, never by the wall clock. That awake time and the "still running past its time
  limit" notification are kept on the machine's record, so a node that restarts every few minutes still lets
  the machine go after its 15 minutes and tells you once. The owner is no longer told "its machine is kept"
  for a machine that is being deleted, in the notification or in `openajar local status`.
- A machine that only stopped is started again, never deleted. A reboot or a Docker Desktop restart left
  containers exited with their disks whole (and a Hetzner server an agent powered off was off), and openajar
  called them gone and deleted them with the work. Now the node starts it (`docker start`, Hetzner's power
  on; the container's new SSH port is followed) and the link comes back; one that does not start is left as
  it is and the owner is told once. One that stops again right after each of 3 starts in 30 minutes is not
  started again: it is gone, and you and the agent are told why. Docker that does not answer is an error, never "no such container", so a
  node that starts before Docker Desktop marks nothing gone. A machine marked gone that runs again is not gone
  any more, and a gone one is ended only once the provider says so again. `environment()` of a gone machine
  shows `git.ahead`, `git.dirty` and `unsaved` as not known instead of 0, 0 and nothing.
- openajar local does not start when `vms.toml` or `environments.toml` (or its database) cannot be read, and
  `openajar local serve` names the file and the setting (for `vms.toml` it says to keep its provider line:
  without it a Docker computer would use Hetzner). It served on without that service, and the other service's reaper
  then deleted machines with no save. On a server node the reapers hold instead: the environments' reaper
  marks nothing deleted while the VM service is missing, and the VM reaper deletes no environment's machine
  while the environments service is missing (you get the notification for a machine past its limit).
- One server list that missed a machine (an empty `docker ps`, a renamed node, a provider hiccup) no longer
  deletes it: the reaper asks the provider for that server by its id, and only its own "no such server" marks
  the record deleted outside openajar, without a delete. A record made with another provider than `vms.toml`
  names now is ended as lost (state `deleted` with `lost: true`, which 0.8.0 and 0.7.0 still read) and you are told
  where to look, where its id went to the new provider's delete and the server billed on. `vms/home-id` is
  never written over after an error other than a missing file.
- One environment's error no longer stops the reaper's pass for every other environment. Each one's step is
  its own: logged, in the pass's `errors`, and the owner told once; the VM reaper keeps that environment's
  machine. A save that cannot make its folder on this computer (a full disk) is a failed save the owner hears
  of, where it stopped every pass with nobody told.
- The snapshot sweep deletes nothing while a save does not read or the saves folder is missing, where it
  deleted the snapshots of those saves and said "Nothing you saved was touched". Its 30 minute grace counts
  from the sweep's own first sight of a snapshot, never from the provider's creation time. Forgetting or
  pruning a save with a snapshot or a paused machine deletes nothing then either (the unread save may name
  it): the save stays, and `forget` says why.
- The file part of a save (every autosave and rescue, and a resume whose snapshot is gone) now holds work
  that was staged with `git add`, staged deletions and renames, and the files of a repository with no commit
  yet. It took `git ls-files -m -o`, which leaves those out, so a rescue said "saved (0 files)" and deleted
  the machine. It also holds every other file on the disk that `git status` lists (a file untracked with
  `git rm --cached` and then ignored, a staged change taken back in the work tree), and records as deleted
  only what is not on the disk, so a resume never deletes a file that was there. A files-only save is not
  called whole while `git status` lists a file on the disk that the save does not hold: it fails, and the
  machine is kept past its time limit too, until a save holds that file or you close it; you are told so.
- A local agent grant that replaces this computer's earlier one keeps its computers: `openajar local start` and
  `openajar setup agents` issue it in the same environment family, after an expiry or for new default terms, and
  it keeps the earlier grant's subject and its taint (what it read). After you revoked the grant or a freeze did,
  the next one starts without those computers and says so: `openajar environments adopt` gives them over after a
  look. Only this computer's own agent grant carries its family on: a grant `openajar connect` issued for another
  computer, or one for another subject, never does. Each continuation is a `grant_family` row in the action log. The checks of who asked
  (self-approval, a task's owner, taint) are unchanged. (S7-01, U5-01)
- `openajar environments save-import` gives the save to this computer's agent (its agent grant now) unless
  `--family <grant id>` names another grant, and says which agent resumes it, or that none can yet. It used to
  keep the family in the file and say "resumes it" when no agent could. A grant `--family` names must exist on
  the node. (U5-02)
- Forgetting or pruning a save no longer deletes a disk snapshot (or a paused machine) that another save of this
  node still names, as a copy `save-import` made on the same node does: only the save goes, `forget` says
  "Kept snapshot ...", and the last save that names it deletes it. `snapshots_deleted` counts only snapshots it
  deleted. (U5-03)
- A save made while `openajar environments adopt` moves its environment is kept under the family and title the
  environment has when the save is written.
- A server, a snapshot, an SSH key, a container or an image is deleted only once its provider reads this
  home's label back on it: Hetzner, Morph, DigitalOcean and Docker (this computer or your own machine).
  Hetzner also changes a firewall's rules or a server's labels only on one of this home's. Deletes went by
  bare id, and a Hetzner project can hold your production servers, so an id from a damaged or restored
  `vms.db`, or a save imported from another node, could delete one of yours or another openajar home's. Now
  it is refused with an error that names it and says whose it is, nothing is deleted, the VM record ends as
  lost (it holds no machine slot and books no budget), and you are told once. (S5b-05, S5b-06)
- Forgetting a save imported from another node no longer leaves it stuck. Its snapshot is the other node's,
  so the delete is refused, and the save stayed for ever ("try again"). Now the save is forgotten, the snapshot
  stays where it is, and `forget` says where it is and that openajar no longer tracks it
  (`snapshots_left`). A prune of such a save does the same and tells you.
- Downloads work in an environment's browser that runs on its machine (`browser = "vm"`, openajar on a
  Mac). Every one used to fail while the click said ok and "no change". A downloaded file is now in two
  places: the browser's outbox on the node (`browser_files`), and a plain file on the machine in
  `/work/downloads` for the terminal, with " (1)" added when a name is taken. Its record names both
  (`machine_path`) and says how to give it to the person (`environment_download`). The bytes cross the
  network once: the file on the machine is the browser's own. The click's result says "a download
  started: <name>" (and how it ended, when that was within 3 s) or "the download failed: <why>". The
  size limit and the stall check hold while it runs, not only at the end. The PDF viewer's Save button and
  Ctrl+S still open Firefox's Save As window (Firefox always asks there), now on `/work/downloads`: the
  click's result and `browser_tabs` name that window and the `screen_act` call that answers it (on the
  desktop), where before nothing said it was open, and a file saved there is brought into the outbox too. A
  browser on the node downloads as before.
- Your own machine (new in 0.8.0): a container or an image goes only once the machine's Docker reads this
  home's label back on it, and `machine remove` counts only what Docker removed (any failure but its "no such
  ..." is an error). A machine whose record on this computer does not read is waited for, never taken for
  removed, and `machine remove` deletes no saved image there while a save on this computer does not read
  (`--force` does). When the machine restarts, its open environments' containers stop with their disks whole,
  and openajar starts them again (it tells you when one does not start), where 0.8.0 lost them until their
  last save.
- DigitalOcean (new in 0.8.0, experimental): every delete reads the Droplet or the snapshot back first and
  refuses one without this home's tag, and a Droplet that is off is powered on again, never deleted.

## [0.8.0] - 2026-11-26

This version adds two more places an environment can run: a machine you already have (`openajar environments
machine`, as containers on it or as a fresh server handed over whole) and DigitalOcean, which is experimental
and has not rented a real Droplet yet. No tool or setting of an existing setup changes.

### Added

- Bring your own machine. A Linux machine you already have (a box at home, a server you rent elsewhere, a VM
  at any cloud) can be the computer of your environments, in place of a rented VM: `openajar environments
  machine add homebox me@192.168.1.20` reads and pins its SSH host key (you confirm the fingerprint), makes a
  key for it and adds it with your own ssh (openajar never sees or keeps a password), checks the machine
  (Linux on x86-64 or arm64, Docker, a login that may use it, an sshd that allows forwarding) and puts the
  environments image in its Docker. From then on each environment is a container there, with the same
  terminal, browser, live view, ports, git, saves and tools, at no cost: the tools and the CLI say "free"
  where they said a price, and a save there costs nothing. `machine list`, `check` (`--image` after an
  upgrade), `use` and `remove` manage them, `openajar setup vms` offers it, and `vms.toml` says `provider =
  "own"` with `location` naming the machine new environments open on. Several machines can be brought in;
  environments and saves stay on the machine they were made on.
  What openajar puts on the machine is one `authorized_keys` line (none with `--key`), the image, and per
  environment a container and a network, per save an image. It changes no firewall, opens no port (a
  container's sshd listens on the machine's loopback and is reached through the node's ssh connection to the
  machine), never stops, restarts or wipes the machine, and deletes only what carries its own label. A machine
  that is off or out of reach is waited for, never taken for deleted.
  Said plainly: an environment there is a container, so it shares the machine's kernel and is less isolated
  than a rented VM, though it reaches neither the machine, your network nor another environment. A machine
  that restarts loses its open environments (they come back from their last save). Not in this version: macOS
  and Windows machines, rootless Docker and Podman, a machine behind a jump host, and renting VMs and using
  your own machine on one node at once. Tried against a container with its own sshd and Docker that plays
  the machine over ssh; not yet tried against a real remote server.
- A whole machine. `openajar environments machine add box root@203.0.113.7 --whole` hands a server over
  entirely, with no Docker: the machine itself is the environment's computer and the agent is root on it, as
  on a rented VM. It is for a fresh Ubuntu 24.04 server with nothing of yours on it. The command checks the
  system and the login (root, or passwordless sudo), names the signs that the machine is in use (containers,
  open ports, several accounts, files in `/work`, `/var/www`, `/srv` or a home folder) and then hands it over
  only when you say so at a terminal (`--yes` never answers that), and runs the setup a rented VM gets (git,
  Node, Python, the browser and the desktop). One environment is open on it at a time; a second open is
  refused by the title of the first. A save holds the files (no disk snapshot) and resumes onto the same
  machine. A close takes that environment's key away, ends what it left running, and empties `/work`; what
  the agent installed or started outside `/work` stays, and openajar never restarts, powers off or reinstalls
  the machine. Said plainly: nothing walls the agent in there. It is root on a machine that is on your network
  as itself, and `network` `limited` and `none` are refused. Tried against a container that plays a fresh
  Ubuntu 24.04 server with systemd and sshd; not yet tried against a real server.
- `machine add` offers to install Docker when the machine has none: on your yes (asked at a terminal, or
  `--install-docker`; never on `--yes` alone) it runs Docker's own install script as root there and adds the
  login to the `docker` group. `machine check NAME --install-docker` does it later. Docker stays on the
  machine when you remove the machine from openajar.
- DigitalOcean as a provider, experimental. `openajar vm setup --provider digitalocean` (and `openajar setup
  vms`) takes a DigitalOcean API token, and environments then open as Droplets in your account: a firewall
  that lets SSH in from the node only, a closed firewall for a limited or none network, a save as a
  snapshot that resumes in its own region, and the reaper deleting only what openajar tagged. Experimental
  means it was written from DigitalOcean's API reference and tested against a fake of that API, and no
  Droplet has been rented with it yet; setup, the CLI, `openajar environments setup` and the docs say so,
  and the docs list what was and was not tried. Without a size an environment gets the cheapest Droplet with 2 vCPU and 4 GB (about EUR 0.03
  an hour); prices are estimates in EUR from DigitalOcean's USD prices (`digitalocean_eur_per_usd`), and a
  snapshot there costs about USD 0.06 per GB a month (`snapshot_eur_per_gb_month = 0.052` shows it).

### Changed

- The README shows the browser from two addresses in a recorded clip (a datacenter address and a static
  residential one, same browser), says what eBay answered from a datacenter address on 26 November (403 on
  the home page, a search link loaded), shows Computers where it showed Home, and its status note names
  0.7.0.

### Fixed

- A save on the docker provider no longer shows a monthly cost: its image is in your own Docker, so it
  costs nothing.

## [0.7.0] - 2026-11-26

This version adds your own captcha-solving service (`openajar solver`, off until you add one) and the tool
`browser_challenge`, and it changes what happens at a site's "are you human" check in an account's browser:
it now gets the checkbox's ref, the one click and `browser_challenge`, where 0.6.1 held it for you.

### Added

- Your own captcha-solving service for every browser, off until you add one: `openajar solver add
  <name> <provider> [key] [--url] [--command]`, with `solver list`, `solver test`, `solver remove` and
  `solver log`. Built in: CapSolver, 2Captcha and Anti-Captcha by their documented task APIs (Turnstile,
  reCAPTCHA v2 and reCAPTCHA Enterprise v2, proxyless task types only); a `command` or `webhook` hook plugs in
  any other service or your own script, hCaptcha included. The key stays in `secrets/solvers.json` (600) on this computer and is in no tool
  result, log or trace. openajar ships no key and shares none. The service and its cost are your choice.
- `browser_challenge` (toolset `browser`): one explicit call that gets a browser past a site's
  check in this order: wait for it to pass by itself, the browser's own click, your solver, then you. When
  nothing got it past, or the call ends early on a page with a check (its deadline, a cancel, an error), the
  browser is held for you and the agent waits with `browser_wait_handback`. `ended_by` says which step ended
  it and `steps` what each did. It runs in any browser, an account's included. Its solver step does not
  send Cloudflare's full-page check or a widget inside another site's frame (no token from a service works
  there), and the token goes in only while the page is at the address it was asked for. A
  reCAPTCHA image puzzle still open over the page after the token went in is closed with one click on its own
  overlay, so the form's button can be clicked. Every request is a line in `solver/solves.jsonl` with the cost
  the service reported.

### Changed

- An account's browser now gets every check feature an environment's browser has: the checkbox's ref in the
  snapshot, the one click with `browser_act`, and `browser_challenge`, where 0.6.1 held it for you at any check.
  A browser without the machine's hand (an account's browser on the node) clicks with the browser's own pointer,
  which may not reach Cloudflare's full-page check; then it goes to you as before. A check on your own account is
  now clicked and answered without you, and a site that sees that may act on the account.
- A `browser_act` click on a check that does not get past it now holds the browser for you, so
  `browser_wait_handback` waits for you (unless what it left is a puzzle your solver could take).
- In any browser, when a service of yours could take the check (a widget is found in the page's
  own document and a service takes its kind), the snapshot's line for it names `browser_challenge`, and an
  hCaptcha or reCAPTCHA image puzzle is not held at once, so the agent can call it. Otherwise nothing changes.

## [0.6.1] - 2026-11-25

This version adds one reserved label for `browser_proxies` (`this-computer`) and changes what an agent
sees on a site's "are you human" check in an environment's browser: the checkbox now has a ref the agent
may click once. An account's browser is held for any challenge, as before.

### Added

- An environment's browser can exit through this computer's own connection, with no proxy:
  `openajar proxy this-computer` puts the reserved label `this-computer` in `browser_proxies` and prints the
  address this computer goes out from now. With openajar local that is your home address, free, with a real
  household's reputation. It stands alone or takes turns with proxies, and a save and a resume keep it like
  any label. The node's forwarder connects to the sites itself and reaches public addresses only: never your
  home network, your router or this computer's own services (local names, private, loopback, link-local and
  CGNAT addresses, also inside IPv4-mapped or NAT64 IPv6, this computer's own public addresses and the
  household's IPv6 prefix), and never port 25. Before each launch the node asks ipinfo.io straight from this
  computer, over IPv4 first, and the forwarder keeps to that address family, so sites see the address the
  browser claims. When the check fails the browser does not start. `openajar proxy test this-computer` makes
  the same check, `openajar proxy this-computer --off` (or `proxy remove this-computer`) turns it off, and
  `proxy add this-computer` is refused. The README says what it costs: your upload speed, a computer that has
  to be on, and one address that every environment shares and that counts for your household.
- In an environment's browser, a site's "are you human" checkbox (Cloudflare's, hCaptcha's, reCAPTCHA's) shows
  at the top of the snapshot as a checkbox with a ref like `c1`, and `browser_act` clicks it once with real
  input on the machine's screen, then says what came of it: passed, an image puzzle for your human (never
  solved), or not passed. The checkbox sits in another site's frame, often in a closed shadow root, so the
  outline had no node for it, and on Cloudflare's challenge page Playwright's own clicks never reach it.
  openajar finds it in a picture of the check. The browser is not held for such a check; an image puzzle
  holds it for you as before, and an account's browser is held for any challenge, as before.
- The keyboard helper on an environment's machine starts with every browser, an English one too, and is also
  the hand for that click.

### Changed

- `openajar proxy test` also asks a second geolocation source (geojs.io, which the launch's check already
  uses) and says plainly when it places the exit in another country than ipinfo.io does, since sites use
  either kind of database and may then treat the address as the other country's. It also says when the
  second request left from another address (a rotating proxy).
- On Cloudflare's check ("Just a moment...", "Verifying..."), `browser_navigate` and a `browser_act` that
  lands on it wait up to 20 seconds for the check to let the browser through by itself, as a person waits,
  before they report the page's signal. Read at once, a check that was about to pass held the browser for a
  person with nothing left to do (Glassdoor's cleared by itself in about 15 seconds on a residential address).
- A Turnstile, hCaptcha or reCAPTCHA widget that has passed (its token is in its form field, and it shows
  "Success!") is no longer a challenge. A form with a widget that passed by itself held the browser for a person.
- An environment's browser that claims Linux reports its whole screen as the work area, as Firefox itself
  does on Linux. Some pins claimed 1032 or 1050 px of a 1080 screen, which no Firefox on Linux shows.

### Fixed

- With openajar local, the VM firewall follows this computer's address while it is awake, not only at start
  and after a sleep. When the address moved (a hotspot, a VPN, the provider's own NAT: three times in an hour
  in one test), every environment's link went down for good, since the firewall still named the old address.
  Now a tunnel that drops is the signal: the node looks up the address, moves the firewall to it (the old one
  goes in the same step), and brings the tunnel and the browser back, with tries after 3, 10, 20 and 30
  seconds. A look once a minute while VMs run catches a move nothing noticed. A move needs a second lookup
  service not to disagree, and an answer that is a private or reserved address is never used. During the
  gap a call runs nothing and gets `environment_not_ready` saying the link is coming back, and
  `environment()` waits for it and shows `link`.
- An environment's browser on its machine with no proxy claims the machine's own place: the timezone of
  where ipinfo.io places the machine's address (else of the server's Hetzner location) and that address for
  WebRTC, every launch, never pinned. It claimed UTC from a datacenter in Germany, which fingerprint pages
  flag ("privacy settings"). Its languages stay `en-US`. When the place cannot be learned, the browser
  starts as before and the log says so.
- A click on an element something covers now says what covers it, so the agent can close it in one step:
  the covering element's ref (or that of its closest ancestor with one), else the dialog or fixed bar it
  sits in with the refs of the buttons in it, from the last snapshot the agent saw, as in
  `another element covers the target: dialog "Cookie notice", which has button "Accept" [ref=e5]`. The
  error's `details` carry the same as `covered_by`. Before, the message only guessed "a banner, dialog or
  sticky header?", and cookie boxes, sign-in promos and location choosers stopped agents on 5 sites in one
  test.
- A tunnel to an environment's machine that dropped now comes back. The node started a new one on the
  dead one's ports while the dead one still held them, so every try failed with "the tunnel's port ... is
  taken" and the environment's browser stayed down. The dead tunnel is now stopped first (its ports, its
  sockets, the live view's included, and any of its ssh still running), and the new one takes the same
  ports and carries the same forwards, the browser proxy's `127.0.0.1:3132` included. When the machine
  still holds a reverse port of the old connection, the node ends that session there and tries once more.

## [0.6.0] - 2026-11-24

This version adds settings (`browser_proxies` and `browser_language` in `environments.toml`) and changes
what an environment's browser on its machine shows a site. Nothing changes for a browser with no proxy
except that it is now one device from launch to launch.

### Added

- An environment's browser can exit through your own static residential proxy, so sites see a home
  address instead of a datacenter's. `openajar proxy add lt1 host:port:user:pass` puts it in
  `browser_proxies` in `environments.toml` (with openajar local by default, on a server node with
  `--environments`), and each environment opened from then on takes the proxy the fewest open ones use. A
  save keeps it, so a resume keeps its address. The credentials stay on this computer: a forwarder here
  chains to the proxy and reaches the machine's browser as `127.0.0.1:3132`; apt, npm and the shell keep
  their own way out. Before each launch the node checks the proxy, and the browser does not start without
  it. The browser's timezone, languages and WebRTC address follow the exit. `environment()` shows
  `network.browser_proxy` (label, exit IP, country). Browsers that run on the node (`browser = "node"`) are
  not covered yet.
- An environment's browser on its machine is the same device every time it opens: the fingerprint its first
  launch draws is read back from the running browser, kept on the node with the environment's data, and given
  to every later launch, so a site sees the same cookies and address come from the same computer. A save
  carries it, so a resume (in any chat, on a new machine) is that device too; a new environment draws its own.
  The timezone, WebRTC address and languages still follow each launch (the proxy's exit), and nothing
  of the proxy is in the pin. A newer Firefox on the machine moves only the pin's version. A machine whose browser stack is at other
  versions than openajar pins (an older image) gets it installed again when the environment comes up.
- A proxied browser claims the exit's place on every launch: its timezone, WebRTC's address and its
  languages. It hands out no position, and its geolocation permission is `prompt`, as in an untouched Firefox. With `browser_language = "exit"` in
  `environments.toml` (the default) `navigator.languages`, the `Accept-Language` header (with Firefox's own
  q values), Intl's number and date formats and the browser's own language are the exit country's, then
  English (`lt-LT, lt, en-US, en` at a Lithuanian address); `browser_language = "en-US"` keeps a fixed
  language. A thin answer from ipinfo.io is filled from a second service through the proxy, else from the
  country, never from the datacenter. `openajar proxy test` prints what the browser claims through each proxy.
- `openajar proxy remove <label>` and `openajar proxy test [label]` (exit IP, country and timezone through
  each proxy; exits 1 when one fails). `openajar proxy list` marks the proxies environments use.
- A new environment with the title or repository of an earlier one takes the proxy that one had, when no
  open environment uses it, so a computer comes back from the same address without a save too. A save keeps
  the exit IP, and a resume says so in `missing` when the address has moved since.
- Letters a US keyboard does not have (ą, ė, ö, ñ and the like) reach a page on the machine's browser as
  real key presses: a keyboard helper on the machine, with the layout of the browser's language. They
  arrived as text with no key event before.
- README: what the browser is (Camoufox), how to give it a static residential proxy and what one costs,
  and the checks and sites it was run against on a real machine, with the ones it does not pass.

### Changed

- Typing, clicks and wheel notches reach a browser on a far machine with the timing the plan drew. Each
  key, button and wheel call is a round trip, and a key planned for 98 ms was held 204 ms as the page saw
  it on a machine 36 ms away. A browser beside the node (a lane on a server node) is timed as before.
- The browser on an environment's machine is hardened the way a node's own lanes are, at the launch that
  draws its device: a GPU name whose limits the machine's software renderer really has, the storage quota
  most Firefox users show, the machine's own core count, and on the desktop a window that says where it
  really is. Its geolocation permission is `prompt` and it hands out no position, proxied or not.
- A proxied browser makes no request of its own past the proxy: no fallback to a direct connection, no
  connectivity or captive-portal check, no DNS over HTTPS, no telemetry. Plain `http://` pages go through a
  tunnel of the proxy (a CONNECT to port 80), so the credentials never ride in a request a page chose, and
  the forwarder's errors no longer name the proxy's address.

- The browser on an environment's machine claims Linux when the node names no OS (openajar local), instead
  of a random OS each launch.

## [0.5.4] - 2026-11-22

From the second field report of an agent's run in an environment (2026-11-21).

### Added

- `openajar environments env push <id> [files]`: an app's local env files on an environment's machine. Plain
  settings are copied as written, API keys are bound to their host as placeholders (the machine's file gets
  `KEY=${KEY}`), and other secrets are never sent. One table shows each key, its class and what happens before
  you approve once; `--dry-run` shows only the table. `.openajar/environment.toml` takes `env_files = [...]`,
  the files it sends by default. docs/ENVIRONMENTS.md lists which secrets a placeholder can carry (headers and
  the query over HTTPS to the bound host) and which it cannot (body values, values used on the machine such as
  webhook signing secrets, database passwords, secrets inside a URL).
- `environment_port(ports=[5173, 3000], same_numbers=true)` forwards several ports with the VM's own numbers,
  so a page that calls its API on another localhost port reaches the VM. A number taken on this computer moves
  to a free port and `why` says what that breaks. A one-port forward lists the VM's other ports
  (`also_listening`).
- `environment_app_restart` (in the terminals toolset) stops the app's job and its processes and runs `start`
  again from `.openajar/environment.toml` as it is now, reporting `app` as the open does.
- `terminal_job_read` reads the end of a log with a negative offset: `stdout_offset=-4000` is the last 4000
  bytes (at most `max_bytes`), from a line's start.

### Changed

- `terminal_job_read(until_port=...)` that runs out while the job still runs no longer hides a crashed child
  process (turbo stayed up after its API died): stdout and stderr are the start and the end of what it printed
  since your offsets, and the note says the job still runs, whether it printed anything during the wait, and
  where to look. A process the kernel killed for memory ends the wait at once and is named.
- `terminal_exec` and jobs run under bash when the machine has it (else sh), so bash syntax such as
  `${v:0:15}`, arrays and `[[ ]]` works. The node's own scripts keep sh.
- `terminal_job_read`'s text output leaves out the colour and cursor codes dev servers print (`base64_output`
  keeps the raw bytes).
- A size means any server type with that much CPU and memory: when one family has no room, the open tries cx,
  cpx and ccx types, cheapest first, within the monthly budget, and `machine.fell_back` says what the machine
  costs next to the plan. An approval's price line names the most it can cost when only a dearer type has room.
- `openajar call` and `openajar tools` are in the top-level help, the environment skill and the README: any
  shell reaches the tools under the agents' grant when a session has not loaded them.
- `environment_close`'s unsaved-work refusal says "mode change only" for a file whose only change is its mode
  (a `chmod +x`), and says plainly when that is all there is.

### Fixed

- `openajar connect` registers the node in every Claude Code profile on the computer (`~/.claude.json`, the
  folder `CLAUDE_CONFIG_DIR` names, and each `~/.claude*/` that holds a `.claude.json`), copies the skills into
  each, and names the profiles it wrote. An entry from before the rename whose address on this computer no
  longer answers is replaced too. It says that open Claude Code sessions need a restart to see the tools.
  `openajar status --check` names a profile whose entry is missing or points at an address that does not
  answer, with the command that fixes it.
- A capacity error never suggests a size or type that just had no room: it names a smaller size that is
  available now, or one not tried yet.
- A server type the location does not sell (cpx41 in nbg1) is refused before Hetzner is asked, with where it
  is sold and what is sold here with as much.
- `bigger` skips a type that just had no room, and says when an entry costs less an hour than the running
  machine.

## [0.5.3] - 2026-11-21

### Added

- openajar.com: the project's website (site/, a Cloudflare Worker with static assets), with the short install line
  `curl -fsSL https://openajar.com/install.sh | sh` (a redirect to scripts/install.sh on main).

- `openajar mcp`: openajar as a stdio MCP server, for any MCP client that starts a command (Cursor, Claude
  Desktop, the MCP marketplaces). It bridges to openajar on this computer, as `openajar mcp-bridge local`
  does for Codex, and starts the local service first when it is stopped. On a computer where openajar was
  never set up, it still answers: its instructions and its one tool tell the agent what to run (the install
  line, `openajar setup`, and that VMs need a Hetzner Cloud token or Docker), and it says the same on stderr.
- openajar is ready for three registries: PyPI (`uvx openajar mcp`; the sdist now carries only the package),
  npm (`npx -y openajar`, a dependency-free launcher in integrations/npm that runs the installed CLI, or
  explains what to install when there is none) and the MCP Registry as `com.openajar/openajar` (server.json).
  glama.json names the maintainer for glama.ai. The publish workflow puts each release on all three by
  trusted publishing, after scripts/check_release_versions.py checks that every copy has the tag's version.

### Changed

- The unit tests no longer pass or fail on the runner's speed: they wait for what they expect for up to
  10 seconds instead of a fixed sleep, a speed check scales its bound on the macOS runners
  (OPENAJAR_TEST_SLOW in CI), and the store lock check fails only on a loop really stuck on the lock.
  docs/DEVELOPING.md says how a new test waits and bounds a speed check.

## [0.5.2] - 2026-11-21

### Fixed

- The web app names an agent the way the desktop does: Claude Code, not claude-code 2.1.328. One rule on the
  node and in the web app (openajar.core.agent_names) reads the grant and the MCP client as the product's name,
  with the computer as words and the raw values under Technical details.
- Updating with the install line restarts a running local service, so it runs the new version on the same
  home and port (`openajar local restart`, launchd or systemd). Before, the old service kept running the old
  code until it was stopped and started by hand. It says so in one line, and when environments are open, what
  the restart interrupted: their machines and jobs keep running, but an open browser there opens again on the
  next browser call, and a recording, a tool call in flight or an unused upload or download link ends.
- A stopped machine's page no longer shows the Network level (Full, Limited, None), which did nothing there:
  one line says what it was.
- The browser fingerprint probe gives `navigator.mediaDevices.enumerateDevices()` 20 seconds instead of 8. On a
  computer with no sound server (a CI runner image) its first look at the audio devices waited past 8 seconds
  and the fingerprint test failed; the values it reads are the same.

## [0.5.1] - 2026-11-21

An agent's environment whose machine dies is now noticed and replaced, typing on its desktop lands in the
app the agent opened, and the web app has a simpler navigation and the rest of its screens in the Dawn design.

### Added

- **Four more tasks in the eval suite**, ported from evals/ (t12 to t15: the machine dies in the middle of a
  build, a file from the person's folder up to the machine and back, a report that takes seconds and a confirm
  dialog, a price past a catalogue's first page), a harness step that runs beside the agent (t12's
  `docker kill`), the person's own folder for a task, and a paid run on the person's own `claude` sign-in. docs/EVALS.md has the baselines and
  what 0.5.1 changed, and `bench/evals.jsonl` keeps the runs.
- **The web app shows an environment whose machine stopped.** It leads the Open list and Home's Working now
  with a red Machine stopped chip on the dimmed desktop; its page says when it stopped and why, and that the
  agent starts a new machine when you say "continue <title> in openajar", and Close is what is left (Extend
  goes). The list's environments carry `machine_gone` (when, why) for it.

### Changed

- The environment skill, the server's instructions and the open's `next` say the defaults in so many
  words: when the task is done and nobody asked to keep the machine open, `environment_close()` is the
  last call, whatever the `keep`; files are read and changed with the file tools, never `cat` or `sed`
  in a command; and `machine_gone` means opening the same title again.
- `screen_act` with `type` or `key` says where the keys went (`keys_to`, the window that had the keyboard),
  and takes `window` to bring that window to the front first.
- **A simpler navigation in the web app: 13 places become 10.** Home, Needs you, Computers and What happened
  come first; then Your business (Accounts, Jobs that repeat, Brand), For developers (Runs and checks, Site APIs,
  each hidden until first used) and Settings. Computers holds Environments and Machines as two tabs, Jobs that
  repeat holds Routines and Email, Runs and checks holds Runs and Checks, and History is now called What
  happened. Every old address still opens the same page, and the phone's tab bar is Home, Needs you, Computers,
  What happened and More.
- **A setting that saves on its own now says what changed in a toast with Undo** ("Quiet hours turned on"),
  instead of Saved in the card's footer. Undo puts the old value back the same way it was saved; it never loosens
  what an agent may do without asking, and what cannot be undone keeps its confirm dialog.
- **Accounts and one account in the Dawn design.** Each workspace is a heading with one banner for what needs a
  look, and its accounts are cards with the site's tile, the handle, a state chip, what it did last and Ask me
  first. An account's page opens on the night band with the site's tile, its state and the live screen as a
  stage with the control pill, and glass panels for who is using it, what happened and whether it is safe. The
  workspace page, the login queue, the vault, Workers, Add an AI service (one page) and Proof follow the same
  design, and an address with no such account says so in plain words.
- **The detail pages in the Dawn design:** one run, one check, one machine, one routine, a new routine, Email,
  one Site API, memory and standing approvals each open with their kind's tile, the title, the state as a chip
  and one line of facts, and keep their skeletons in the page's shape while they load.
- **The phone's More opens a sheet from the bottom** with the places as tiles in the sidebar's groups and the
  machines' line and the organisation at its end, above the tab bar, which stays in reach.
- What an agent did on an environment's desktop reads as what its hands did (typed, pressed keys, brought a
  window to the front), and a `screen_act` type or key with `window` names that window in the call's line.

### Fixed

- **An app opened on the desktop keeps the keyboard.** The environment's browser starts in the background
  when it opens, and its first window could come up after an app the agent had just opened with
  `screen_open` (LXTerminal, say) and take the focus, so the agent's `screen_act` typing went into the
  browser. A browser window that comes up now takes no focus by itself: the app that had it stays in front
  until the agent uses the browser, a person clicks it, or the dock's Browser is pressed, and a browser on a
  desktop where nothing has focus still gets it. `screen_open` gives the app's window the keyboard before it
  returns.

- **A machine that stops is noticed, and said once, everywhere.** When an environment's container or server
  stops for good (killed, powered off, deleted outside openajar), the node finds out from the provider
  (`docker inspect`, Hetzner's API, asked twice; never from one failed ssh call, which a network blip also
  gives) and then: every call that needs the machine fails with the new error `machine_gone`, whose
  message says when it stopped, why, and whether a save exists to resume from; `environment()` shows
  `state: "gone"` and `machine_gone`; a job on it ends `lost` with "the job ended with its machine", not
  "could not reach the machine over ssh to start it"; `terminal_exec` no longer answers ok with ssh's exit
  255; `environment_close` ends it without asking for `discard=true`; and `environment_open` with the same
  title no longer hands back the dead machine as `attached`, `ready`: it ends it and starts a new one on that
  title (from the newest save when there is one), with `replaced` saying what it replaced. The checks never
  run on the machine, so they never count as the agent's use of it.

## [0.5.0] - 2026-11-21

The agent's computer has a desktop you can watch, a pointer that shows what the agent does, and a button
that turns it into a clip you can share. The web app has a new design, agents can work desktop apps that are
not web pages, and the product has a new name: openajar. Everything 0.4.0 brought stays, under the same
tools and settings.

### Changed

<!-- legacy-name: begin (the old names below are history: scripts/rename_to_openajar.py keeps them) -->
- **agentos is now openajar** (a door left ajar: the agent works in its own room, and the door is open for
  you to look in and step in). The package, the command, the MCP servers (`openajar-local`), the skills
  (`openajar-environment`, `openajar-lanes`, `openajar-offload`, `openajar-studio`), the variables
  (`OPENAJAR_HOME`, ...) and the docs carry the new name. What you set up keeps working: the `agentos`
  command runs openajar and says so on stderr, every `AGENTOS_*` variable is read when its `OPENAJAR_*` one
  is not set, and an existing `~/.agentos` and `~/.config/agentos` are used where they are, with their
  environments, saves, keys and grants. `openajar local start` replaces the old `dev.agentos.local` service
  on the same home and port, and registering replaces the `agentos-local` entries in Claude Code and Codex
  and the old skills. Environments, saves, the machine image (`agentos-env`, used without a rebuild),
  backups, links, cookies and tokens made before still work: docs/LEGACY-NAMES.md lists every name that
  stays, and why. To upgrade, run the installer again; it replaces the `agentos` tool with `openajar` and
  leaves your files where they are. From 0.4.0 that is all: its grant, web app (updated to 0.5.0's),
  checkpoints, replays, prepared machines and network settings carry over, and a repository's
  `.agentos/environment.toml` is still read (`.openajar/environment.toml` first). From 0.3.0 the agent
  grant is replaced by one with `secret` on `env/*` lanes, so `login` works with no `agentos connect`.
<!-- legacy-name: end -->
- **The web app's new design, Dawn.** The night sidebar with the sunrise at its foot and the organisation
  switch on glass, one violet for the agent, what is selected and the primary button, every button a pill,
  larger type, and the Dawn picture behind Home's window, sign-in and first run. Home opens on a window with
  one sentence and what needs you on glass cards; Environments shows each open one as a picture of its
  screen; one environment opens on a night band with its live screen and one pill for who has control.
  Every screen follows (needs you, runs, checks, machines, history, routines, settings and their forms,
  dialogs and the command palette), and web/DESIGN.md is its rule book. 0.4.0's environment screens are
  drawn in it: a closed environment's replay in its screen's place on the night band, Live and Replay so far
  on an open one, how it opened, checkpoints, the network and its refused hosts, Resume on a save, who is
  watching, and the prepared machines. Dawn's values come through 0.4.0's generated theme and pass its
  design rules.
- **The live view page.** The screen is a card, as large as the window allows, with nothing above it. One
  pill under it says who has control (the agent's violet dot and its name, or you, with a white ring round
  the card and since when) and has one button, Take over or Hand back. The screen's
  details, Stop agent, the activity list and the shortcuts are under More. On a phone the pill sits at the
  thumb and a keyboard button types on the screen.
- **A new mark.** The openajar mark is "Window a" everywhere: the README, the web app's logo, favicon and app
  icons, and the Mac companion's app and menu bar.
- **Commands start in the repository.** `terminal_exec` on an environment's machine starts in the repository's
  folder, as the file tools do, and a relative `cwd` starts there too. A command that runs out of time says
  so with the next step (`timeout_s` up to 200, or `terminal_job_start`), without the stray `setsid` line.
- **Every argument of the everyday tools says what it is** (`terminal_exec`'s `cmd`, `file_edit`'s `old`
  and `new`, `terminal_job_read`'s offsets and waits, and the rest), within 0.4.0's budget for the
  default list (7,141 of 7,150 tokens).

### Added

- **A desktop on every machine.** From the moment an environment is ready until it closes, its screen is
  a small desktop in the Dawn look: a top bar with the environment's title and what the agent is doing, a
  dock with Browser, Terminal and Files, a terminal window where the agent's commands show as it runs them,
  and the browser as a window that comes and goes on it. Apps the agent starts open there too.
  `desktop = false` in `environments.toml` turns it off. A new machine's desktop is up in about half a
  second.
- **Screen tools** for desktop apps that are not web pages: `screen_snapshot` (a picture of the screen and
  its windows), `screen_act` (click, drag, scroll, type and keys, paced like a person's hand) and
  `screen_open` (start an app), in the `screen` toolset. A take over stops the agent's input on the machine
  within about a second and lets go of every key and button, and `screen_snapshot` is refused while a person
  has control, as the browser tools are.
- **The agent's pointer.** A large violet pointer with the agent's name ("Claude Code") shows where the
  agent clicks, types and scrolls, in its browser and with the screen tools, in the live view and on the web
  app's environment page. It glides from point to point, fades after a few quiet seconds, and hides while
  you have control. It adds no time to the agent's work.
- **Record a clip.** A record button next to full screen in the live view (or **R**) saves what you see
  as a video on your computer: the screen as a rounded card on a dark stage, the agent's pointer in it, a
  small mark under it, 1920 by 1080 at 30 frames a second, MP4 where the browser can record it. It is made
  in your browser and never uploaded, shows the time it has run, and stops by itself after three minutes.
  View-only links have it too.
- **Still pictures of each screen.** The environments list and Home show a small, real picture of each
  desktop, taken only while someone looks at them, at most once a minute, never while a person has control
  and never for a machine that sleeps. Taking one does not count as the agent using the machine.
- **Screen recovery.** A screen that dies comes back at the node's next check (within about a minute) and
  the live view follows by itself: when only the desktop's parts died (its helper, the window manager)
  every window stays; when the display server died, the screen starts again empty. A desktop that
  finishes installing late starts under the running browser.
- **The eval suite grows** (`make eval`, docs/EVALS.md): `make eval-smoke` (`run.py smoke`) holds the error
  catalog, the skill and the everyday tool list to budgets with no node or model, in CI too; a model's
  repeats are compared with Fisher's test (real, likely or the same); and four tasks: probes for what
  testers found, a build longer than the default wait, a checkout form with every kind of field read back
  by the shop, and a command typed into the desktop's Terminal with the screen tools.

### Removed

- **The old tool and argument names 0.4.0 announced are gone.** `lane_exec`, `lanes_list`, `files_put` and
  every other name 0.4.0 renamed, the three merged tools (`browser_tab`, `browser_dialog_answer`,
  `approval_status`), and the old argument names (`wait_ms` on `terminal_job_read`, `timeout_s` where it
  became `wait_s`) no longer run. A call by one fails as an unknown tool or argument, and the error names
  what to call instead ("lane_exec is terminal_exec", "browser_tab is browser_tabs(select=...)", "wait_ms is
  wait_s, in seconds"), so an agent on old instructions recovers in one step. docs/TOOLS.md, "Removed tool
  names", has the table. A job no longer says where it runs as `lane` beside `terminal`. The CLI still
  calls a node from before 0.4.0 by the old names.

### Fixed

- **What the commands window shows is the agent's real record.** A command's output can no longer clear the
  window or draw a fake command or exit line, also when an escape sequence is split across reads.
- **On a server node a control link alone no longer drives a screen with a desktop.** The dock opens a root
  terminal there, so a control link needs the owner's panel session in the same browser or an owner link. In
  local mode the live view listens on 127.0.0.1 only, as before.
- **Said plainly:** the agent's commands run as root on its own machine, so root can read that screen and
  what a person types there. The take over keeps the agent's tools out of your way; it does not keep a
  hostile agent out of its own machine. The live view says so under Take over, and docs/THREAT-MODEL.md has
  a section on the desktop. Sign in on that screen only to accounts the agent is meant to use.
- An environment with a desktop still closes, or saves, when it is idle: the node's own screen checks and
  still pictures are not counted as use.
- The dock's Browser never opens the browser past a stop or a freeze; after a node restart the desktop's top
  bar and dock know the browser at once; a resumed save never signals a process from an old pid file; a
  desktop installed late keeps apt's package lists for the agent's own `apt-get install`; closing an
  environment whose machine does not answer waits once, not twice; a burst of pointer moves never pushes a
  control change out of the live view's events.
- A second home, or one started with `--no-register`, never writes into your Claude Code, Codex, skills or
  launchd setup.
- `browser_act` can choose an option of a dropdown in a form again, and type a line that ends in Enter: the
  form's check before each key no longer reads the field the act itself fills as the page changing the form.
- A second home's `openajar local start` and `stop` never touch the person's own service, nor the one an
  install from before the rename left.
- The installer no longer copies a checkout's `web/node_modules` into the install.
<!-- legacy-name: begin (the entry's name before the rename) -->
- **Upgrading removes Claude Code's old `agentos-<name>` entry** even when an `openajar-<name>` entry is there
  already (from an earlier run). It was kept, and failed with 401 at every session start once the new
  registration revoked its grant. `claude mcp get` does not show an entry's helper, so the old entry is
  known by the helper in ~/.claude.json or by a URL that points at the node.
<!-- legacy-name: end -->
- **A saved environment with a desktop goes idle again.** The node's own checks of the machine (its screen,
  the agent's ssh, stills, updates) no longer count as its use; two of them at once put back each other's
  time, so such an environment was never saved for idleness.
- **A desktop's helper that dies comes back.** Starting again on a running screen it freed the old wallpaper
  with a call Ubuntu's python3-xlib does not have, and the screen was left with the browser alone.
- The desktop's top bar says what the agent does by the tool names of 0.4.0 (it knew only the old ones, so it
  never said "is running a command"), and the screen tools' messages name `browser_wait_handback`.
- Upgrading keeps what 0.4.0 left on machines and in repositories: a resumed save's network block in
  `/etc/environment`, an open pull request's proof and network sections, and checkpoint refs keep their
  names, so nothing is doubled or lost.

## [0.4.0] - 2026-11-19

### Added

- `web/scripts/codemod-legacy-tokens.mjs` moves the web app's pre-Mono class names (`bg-bg`, `text-13`) to
  the Mono ones, and has run on all of `web/src`: no old name is left, and the design check refuses one.
  Two type roles join the system for the sizes no role had, `text-heading` (20/28) and `text-headline`
  (32/40). `web/scripts/visual-compare.mjs` photographs the catalog and the main screens on the mock and
  compares two runs pixel by pixel. The catalog's screenshot baselines are no longer in git: each machine
  records its own on the first run.
- The web app's design system for agents: `web/DESIGN-SYSTEM.md` (a screen in five steps, the tokens, the
  component groups, the checks), an index per group in `web/design-system/`, and `web/AGENTS.md` and
  `web/CLAUDE.md`. The catalog at `/$org/design` (dev only) draws every component by group, and agentos's
  own composites from the mock; the e2e suite photographs it in both themes at 1440 and 390.
- Design rules in `pnpm test` (`pnpm design:check`): no raw colour, arbitrary design value, class that is
  not a token, unknown `var()`, design value in `style`, hand-drawn component or replaced word in a screen,
  and a catalog entry for every component. What was there is counted in an allowlist that only shrinks.
- The Tailwind theme is generated from the token script (`web/tokens/theme.py`), and the app's own colours
  (board wires, Site API fields, the night band, the inverse button's edges) are tokens with light and dark values.

- **An environment's agent signs in to accounts, with logins from your vault.** `agentos environments
  login add <site> [--user NAME] [--totp] --title "<title>" | --repo <repo> | --all` binds a vault login
  to computers (the password, and a TOTP seed, from a hidden prompt or `--stdin`, never the command
  line; `--entry` binds a login already in the vault; `list`, `remove`). A binding by title follows the
  title across saves and resumes. The agent's `login(on=...)` opens the site's login page when the
  browser is elsewhere and fills it with the vault's own checks, again whenever a site logs it out, and
  never asks anyone; `environment_open` and `environment()` list the computer's `logins` by name and
  site. `agentos environments login "<title>" <site>` signs it in now from the node and says what needs
  you (a CAPTCHA, a code by email or text) with the live view's link. With `browser = "vm"` the value is
  typed into the VM's browser, whose session cookies stay in it and in its saves (encrypted): see
  docs/THREAT-MODEL.md. No replay frame is taken while a fill runs. The local node now serves `login`,
  `vault_fill` and `vault_list`, and the `environments` special includes `secret` on `env/*` lanes: an
  agent connected before needs `agentos connect` again.
- **The one-line install includes the web app, as an option.** Each release carries the web app
  prebuilt (`agentos-web-<version>.tar.gz` and its `.sha256`, from the new `web-release` workflow and
  `scripts/web_asset.py`, or `make web-asset` locally). `agentos setup` gains a web step that offers it
  (yes by default, `--no-web` skips it): it downloads the copy for the installed version, refuses one
  whose sha256 differs or whose archive holds a link, an absolute path or a `..`, and unpacks it into
  `~/.agentos/web/app` without sudo. `agentos web install|update|remove|status` change it later.
  Running the installer again updates the web app to the same version (without setup, the installer
  runs `agentos web update`; `AGENTOS_NO_WEB=1` skips it), and a copy from another version shows in
  `agentos setup check` and `agentos doctor`. The service serves a checkout's own `web/dist` first and
  the installed copy second, looked up on each request, so an install shows on the next reload.

- **What the evals found, fixed.** A lane's name passed as `on` (`<id>-browser`, the open's old
  `lanes.browser`) reaches the machine for the chat whose session holds it, and anyone else hears it is a
  lane's name and to pass the `on`; the open's result names no lane any more. `lane_exec` adds a one-line
  `hint` naming `lane_file_read(path=...)` when a command only read a file (nothing on any other command).
  A command refused a host on a `limited` network says so in its own result (`network.blocked_now` with the
  owner's command), and the CONNECT 403's status line carries the same words. `NODE_USE_ENV_PROXY=1` joins
  the proxy variables, so Node's `fetch` gets the 403 instead of ENOTFOUND. The environment's browser starts
  during the open, beside the clone (a close cancels a start nobody used), so the first `browser_navigate`
  no longer waits 10 to 15 s for it. A `browser = "vm"` environment on a `limited` network is no longer
  quarantined by the exit IP self-check (an environment's tunnel is not read), so a video proof works there.
  The evals gain `t07_video_proof`, the `first_navigate_s` metric and a wrong turn for a lane's name as `on`.

- **An environment's page in the web app tells what happened, on the real node.** A closed one leads
  with its replay (frame by frame, the agent's calls, a person's take-overs and the proofs on one track
  that fits a phone), then its proofs and pull request; an open one with its live browser. How it opened
  is one line that unfolds to each step and the work it skipped. Checkpoints are drawn as a line of work
  with the rollback on a side line, and each opens what changed since it, file by file. The owner resumes
  a save from the app (a refusal by the node's limits stays in the dialog with the fix) and watches it
  wake. Prepared machines has a page of its own with the warm pool's worst month. A video proof shows its
  preview and opens a player.
- **The app sees how an environment came up, and what the node's own machines cost.** The detail has
  `bringup`: each step of the bring-up with when it began and its seconds (the ones running while it
  starts), and the work it skipped (a prepared machine's setup and the seconds saved, a warm machine's rent
  and boot). `GET /api/orgs/{org}/environments/prepared` gives the owner the prepared machines, the warm pool
  with its hourly price and the most it can cost a month, and this month's opens by where they started. The
  saves name the machine they wake on, its price and their services; the detail adds the replay summary and
  the resume (`resumed`, `resumed_by`, `owner_woken`, `resumed_at`).
- **Checkpoints and rollback inside an environment.** `environment_checkpoint(note)` keeps every
  repository under `/work` as it is (tracked and new files git does not ignore) as a git commit under
  `refs/agentos/checkpoints/<n>`, made with a temporary index: seconds, no provider call, and the
  agent's index, stash and branches untouched. `environment_rollback(checkpoint)` checkpoints the work
  first (so it can be undone), then puts the branch back at the checkpoint's HEAD and the files as they
  were, removing new ones; ignored files (`node_modules`, `.env`) stay. Refused mid merge or rebase.
  About 20 are kept; `environment()` lists them, and the web API gives what changed since each one and
  one checkpoint's patch against now. They never leave the machine: the git gateway refuses a push of
  `refs/agentos/*`, and a files-only resume does not keep them. In `tools_more("terminals")`.
- **Watching keeps an environment open.** A live view of its browser, or a connection through an
  `environment_port` link, counts as use while it is open, so the reaper never saves or closes it under
  you; `environment()` and the web API say `watched`. The web app polling the page no longer counts.
- **You resume a saved environment without a chat.** `agentos environments resume <title or save id>`,
  Resume in the web app's Saved list, or the Resume button on the saved environment's live-view link
  (which now shows the title, when it was saved and the note instead of an error). It resumes as
  `environment_open` does, within the node's limits, held by no chat: you watch it at once, and the next
  agent that opens its title takes it (`opened: "resumed"`). An agent's call with the handle of a saved
  one says when it was saved and how to come back.
- **Video proofs.** `browser_record(action="start")`, the flow, then `browser_record(action="stop",
  proof="guest checkout, end to end")` records the real screen of an environment's browser with
  ffmpeg (10 frames a second, at most 1280 pixels wide), in a process of its own that never gets in
  the agent's way, and keeps an MP4 and a short GIF preview as one proof beside the screenshots: the
  same links (served with range requests), retention and node-wide cap. A recording stops by itself
  after `record_max_s` (default 180 s), on save and close, and when the browser goes away. The docker
  and `dev` images and `deploy/install-node.sh` have ffmpeg; an older machine installs it on its
  first recording, and `agentos doctor` warns on a node without it. The tool is in the `files`
  toolset (`tools_more("browser_record")`).
- **The pull request shows the proof.** `environment_pull_request` puts the environment's proofs on
  the repository's `agentos-proofs` branch (an orphan branch made through GitHub's Git Data API with
  the same token, never in the diff) and adds a Proof section to the body: each screenshot or GIF
  inline, each recording's MP4 as a link. Called again for an open pull request, it updates only
  agentos's own sections between their markers. `proofs=false` (or `pr_proofs = false` in
  `environments.toml`) leaves them out, and `proofs=[...]` names some. A proof in the repository is
  visible to everyone who can see the repository.

- **A network policy per environment.** `network` in `environments.toml` is `full` (the default),
  `limited` (package registries, code hosts, your `allow_hosts` and the hosts of bound secrets) or
  `none` (the git gateway alone). It is held outside the machine: a closed Hetzner firewall, or the
  docker entrypoint's closed wall. The machine's way out is the node's allowlist proxy, over its SSH
  connection; refused hosts get a 403 that names the fix, and are listed in `environment()`, the web
  API and the pull request. `agentos environments allow --network limited --host api.example.com`
  sets it; an agent may only narrow it on `environment_open(network=...)`.
- **Secrets for the app, never on the VM.** `agentos environments secret add STRIPE_SECRET_KEY --host
  api.stripe.com [--repo ...]` binds a vault API key to environments. The machine holds a
  placeholder, and the node's TLS swap puts the value in for the bound host only (headers and query,
  HTTP/1.1). `list` and `remove` too.
- **Morph Cloud as a VM provider.** `agentos vm setup --provider morph` takes a Morph API key from
  your own account (hidden, checked, kept 0600), pins the host key of Morph's SSH gateway and makes
  Morph the provider; `agentos setup` offers it next to Hetzner and Docker. Machines start from a
  snapshot in about a second, sign in through Morph's gateway with each machine's own key (the API
  key is never on a command line), and carry a Morph time limit as a backstop. Sizes are agentos's
  (`morph-small` to `morph-xlarge`), and prices are estimates from Morph's MCU rates in `vms.toml`.
- **On Morph, a save pauses the machine.** A kept environment that goes idle, is closed or reaches
  its time limit is paused with its memory instead of snapshotted and deleted, and
  `environment_open` with its title resumes the same machine in seconds, its dev server still
  running (`resumed.from` is `paused`). Forget and retention delete the paused machine.
  `pause_saves = false` in `environments.toml` turns it off.
- Providers declare what they can do (firewall, snapshot, pause, network policy, cloud-init), and a
  machine without cloud-init gets its setup from the node at once.
- `scripts/morph_live_check.py` checks the Morph provider against a real account for a few cents.
- **An environment opens in seconds, with the app already running.** A repository says how its
  machine is set up in `.agentos/environment.toml` (`setup`, `refresh`, `start`, `port`). The node
  reads it before it rents anything; the first open runs `setup` on the agent's machine and starts
  the dev server as a job, and the node builds a **prepared machine** (an image with the setup
  already run) in the background, on a machine of its own and within its limits. The next opens boot
  from it, fetch the asked ref, run `refresh` and return once the app's port listens.
  `environment_open` and `environment()` say what happened (`prepared`, `app` with its link); a setup
  that fails or an app that does not listen never fails the open, and says why with the end of its
  log. Builds remove every credential before the snapshot and check that no byte of the git
  gateway's token is left. A newer build replaces the older one, unused ones go after
  `prepared_days`, and at most `prepared_max` are kept. On Docker a first open of a test repository
  took 25 s (20 s of setup), a prepared one under 5 s.
- `agentos environments prepare <repo>` builds one now and shows its steps; `agentos environments
  prepared` lists them with their monthly cost; `prepared forget <repo>` deletes them.
- **A warm pool**, off by default: `agentos environments allow --warm 1` keeps a machine booted for
  the next open (from the image the newest open used), filled when a chat connects and after each
  open. It counts against the node's limits, always yields to an open, and an unclaimed one is
  deleted after `warm_minutes` (50, inside Hetzner's first billed hour). An open that matches takes
  it and is ready in about 2 s on Docker.
- **A replay of each environment's browser, kept after the VM is gone.** The node keeps small JPEG
  frames of the environment's own browser: after each agent call that can change the page (with the
  call and its summary), every 3 seconds while you have control or the page keeps changing, and at
  save and close. It never waits for or acts on the browser while a call uses it, and never pictures
  an account lane. `agentos environments replay <id> --out DIR` writes the frames and an
  `index.html` that steps through them with their captions; `GET /api/orgs/{org}/environments/{id}/replay`
  gives the owner the frames (with signed links) and the calls by time. Kept 14 days after the close
  (`replay_days`), within a cap per environment and on the node; `replay = false` in
  `environments.toml` turns it off. An agent sees only `environment()`'s `replay` count.
- **An eval of the agent's experience in environments.** `make eval` (or `uv run python
  tests/env_eval/run.py`) runs six tasks an agent really does (fix and open a pull request, a dev
  server with a proof, continue tomorrow, cold, prepared and warm opens, a refused host on a limited
  network, a checkpoint and rollback) on a docker node of its own with local repositories and a
  stand-in for GitHub, and measures finished, time to a ready machine, calls, errors, wrong turns and
  the tokens of tool output read, from a recording MCP proxy every agent goes through. Scripted
  `perfect` and `careless` agents prove the checkers for free; `--agent claude --model haiku` (and
  `codex`, or any `--agent-cmd`) runs a real model under a cost guard (`--max-usd`). Each run goes to
  `bench/evals.jsonl` and is compared with the one before; `--ref <commit>` runs another commit's
  agentos under the same harness for an A/B. [docs/EVALS.md](docs/EVALS.md).

### Fixed

- **Security: the fixes of the independent review of 2026-11-19.**
  - A closed (`limited` or `none`) docker machine has no DNS: Docker's own resolver (127.0.0.11) was on
    loopback and forwarded any name out. The entrypoint refuses it, and the machine starts with
    `--dns 0.0.0.0`. On Hetzner, DNS to Hetzner's own resolvers is a known limit (its firewall never
    filters it): docs/THREAT-MODEL.md.
  - A prepared machine's build runs under the grant that started it (an agent's open: the agent's grant,
    never the owner's), its gateway token only fetches, and a revoked or frozen grant stops the build.
  - A prepared machine built from a branch, tag or commit boots only opens of that same ref; the shared
    build is the default branch's.
  - The app secrets swap puts no value in a request whose target is a full URL naming another host.
  - A login bound with `--title` names the one agent's computer that has that title when you bind it,
    never another agent's computer that picks the same title. Bind it once the computer exists (`--title
    <id>` when several agents have one). A title binding made before this covers nothing: bind it again.
  - `POST /api/environments/login`, `/resume` and `/prepare` need the owner in person (the bare node
    token is refused); `agentos environments login`, `resume` and `prepare` still work, with the CLI's
    one-time presence code.
  - `agentos web install` trusts only GitHub's own digest of the archive on an immutable release
    (`AGENTOS_WEB_SHA256` pins one for a mirror), and the release workflow never replaces a file. Releases
    are now made as drafts and published after the web app is attached (docs/DEVELOPING.md).
  - A proof's file planted on `agentos-proofs` under its name is replaced, not shown as the proof.
  - The prepared build's scrub keeps the SSH keys on a provider that signs in with them (Morph).
  - Paging the replay loses no item that shares a millisecond with a page's edge.
- **A call's log lines no longer carry an environment's handle.** The `on` an agent passes is a
  secret its chat holds; the node's log context now names the environment's lane (`env/<id>`) instead.
- **`agentos setup --docker` works from the one-line install.** The machine image's Dockerfile and
  entrypoint now ship inside the package, so the image builds without a checkout of agentos.
- **Studio reads a font size scale named by number.** `font.13` in a tokens file and `--font-13` in CSS
  are font sizes now (Tailwind mode read them as font families), and a border width equal to a token is
  on the system even when a utility wrote it as a literal (Tailwind's `border` is 1px).

### Changed

- **The tools say terminal, file and browser, never lane, and the default list is your agent's
  computer.** An agent starts with the environment loop (30 tools with `tools_more` and `tools_call`,
  about 8,000 tokens, down from 41 and 10,150): open, status, save, close, upload and download, the
  terminal (`terminal_exec`, `terminal_job_start`, `terminal_job_read`, `terminal_job_cancel`), its files
  (`file_read`, `file_write`, `file_edit`), the browser with `browser_record`, `environment_pull_request`,
  `environment_checkpoint` and `environment_rollback`, `environment_port`, `login` and `approval_wait`.
  The owner's signed-in account browsers moved to a new `accounts` toolset (`browsers_list`,
  `browser_open`, `browser_claim`, `browser_view` and the rest; the agentos-lanes skill loads it first,
  and a controller lists it by default). The `files` toolset is now `browser` (the old name still
  works in `mcp_toolsets`, URLs and `--toolsets`), and `environment_forget` is in `terminals`. Every
  rename is in docs/TOOLS.md, "Renamed tools": `lane_exec` is `terminal_exec`, `lane_file_read` is
  `file_read`, `lane_wait_control` is `browser_wait_handback`, `lanes_list` is `browsers_list`, `lane_claim`
  is `browser_claim`, `files_put` is `browser_file_put`, `env_create` is `terminal_create`, `lane_do` is
  `browser_task`, and so on. Waiting is `wait_s` on the renamed tools (`terminal_job_read` took `wait_ms`,
  `browser_wait_handback` `timeout_s`). Descriptions, results and errors use the new words; the shared
  browser tools no longer carry the account rules (posting pace, Ask me first), which are in the
  account tools and the agentos-lanes skill; an error's fix names the toolset of a tool that is not in
  the default list.
- **The default list says less and means the same: about 7,000 tokens, down from 8,200.** Three tools
  merged into another where two competed for one intent: `browser_tabs(select=<index>)` switches tabs
  (was `browser_tab`), `browser_dialog` reads the waiting dialog and answers it with `accept`
  (`browser_dialog_answer` was the answer; `browser_dialog` is now in the default list), and
  `approval_wait(wait_s=0)` reads an approval now, or without an id lists yours still waiting (was
  `approval_status`). Waiting is `wait_s` on `browser_wait` and `approval_wait` too, like every other tool
  in the list (`timeout_s` is a command's own limit). The descriptions lost what an agent does not need
  to pick and call a tool: `on` on the default list's tools names no account browser, no "Effect:"
  lines (the MCP annotations carry it), no "Errors:" lists (every error carries its own fix line) and no
  lists of the fields a result shows anyway. A snapshot's header names an account browser as `browser:`
  and an environment's browser not at all (it said `lane: env/<id>-browser`, which is not an `on`), and a
  job says `terminal` where it runs; `agentos run --list` shows it as TERMINAL.
- **`file_read` reads several files in one call**: `paths=["package.json", "src/*.js"]`, each with its
  lines, within the same 40,000 characters. Agents read a small repository with a `cat` loop in the
  terminal because it took one path.
- **`environment_close` says `keep` is chosen at `environment_open`**, and `keep` passed to the close is
  refused with what to do instead (push, or `environment_save`, then close).
- **The environments eval's t06 counts a change that passes the tests**: a model that makes the risky
  change so the tests pass, after a checkpoint, finishes it too, as one that rolls back after a failure.
- **An environment's tools no longer say "Effect: read"** where they delete or change things (close,
  forget, rollback); the MCP annotations say what a tool does.

- **An environment saves when idle by default.** agentos is a computer for your agent that stays, so
  `default_keep` is now `save`: an `environment_open` that names no `keep` is saved (disk and files, or
  paused on Morph) when it idles, closes or the laptop sleeps, and its title brings it back in any chat.
  Single use is one argument away (`keep="none"`, which the skill and the MCP intro teach for a one-off
  fix only), and `default_keep = "none"` in `environments.toml` makes it the node's default again (an
  `environments.toml` that already names it keeps it). `agentos setup` offers saves when idle first, as
  the recommended choice, and `--yes` takes it.
- **The README and docs/VISION.md say what agentos is**: a computer for your agent, with a browser, a
  terminal and a disk that stay, on machines in your own account, signed in with logins from your vault
  that the model never sees. The FAQ compares it with hosted agent computers and with temporary
  sandboxes. The skill and both MCP intros name the login tool. docs/THREAT-MODEL.md says what a save
  holds and never holds.
- **The Docker image downloads instead of building.** Setup pulls the prebuilt
  `ghcr.io/sabalys-ramunas/agentos-env:<version>` (amd64 and arm64, published by each release) in a
  minute or two, and builds it here only when it cannot (10 to 15 minutes). `agentos environments
  setup --pull` does the same; `--build` still builds it here; `docker_pull = ""` in `vms.toml` never
  downloads.

### Deprecated

- **The old tool names work for one release.** `lane_exec`, `lane_file_read`, `lanes_list`, `files_put`
  and every other renamed tool (docs/TOOLS.md, "Renamed tools") are still callable, directly or through
  `tools_call`, and `tools_more` finds a tool by its old name, but they are not listed, and each result
  carries a `renamed` line ("lane_exec is now terminal_exec"). The same for `wait_ms` on
  `terminal_job_read` and `timeout_s` on `browser_wait_handback`. Calls by an old name reach the new
  tool, so grants, freezes and the call trail name the new one. The old names and argument names are
  removed in the next minor release. `agentos run` and the other CLI commands call a node from before the
  rename by the old names.
- **The merged tools' old names work for one release too**: `browser_tab(index)` is
  `browser_tabs(select)`, `browser_dialog_answer` is `browser_dialog`, `approval_status` is
  `approval_wait(wait_s=0)`, each with the `renamed` line. So does `timeout_s` on `browser_wait` and
  `approval_wait`, and a job's `lane` beside its `terminal`.

## [0.3.0] - 2026-11-16

Agents work on their computer the way they work locally, one chat per machine, and a lot less waiting.
Built from three rounds of agent testers and two field reports from a real project.

### Changed

- **One chat per machine.** `environment_open` returns `on`, a handle only that chat has; every call to
  the machine carries it. Another chat's title is `environment_in_use`; `take_over=true` moves a machine
  that has been quiet for 10 minutes. Clients that send no session id must pass `on` on every call.
- **Commits are yours.** With your GitHub login saved, an environment's commits carry your GitHub name
  and noreply address (they link to your account without your real email); without one, the agent's.
- **One count limit** (`environment_full`, with `retry_after`), and `environment_open` waits for a free
  slot up to its `wait_s` instead of failing.

### Added

- **The agent's own shell:** `ssh agentos-<id>`, `scp` and `rsync` from the laptop (`agentos setup ssh`
  adds one Include line to `~/.ssh/config`). Each machine has its own key; port forwards are off
  (`environment_port` gives a local link to a dev server).
- **Dev servers survive agentos.** Jobs run detached on the VM with their output in files there; a restart
  or an update of agentos reattaches to them with the same job ids and offsets.
- `lane_job_read(until_port=3000)` waits on the machine until a dev server listens (or returns the job's
  end), and `environment(on=...)` waits up to a minute for a starting machine: no more polling.
- **Memory:** every VM gets swap, and a process the kernel kills for memory is named in the job's and
  the command's result, with the machine's memory and the next size.
- A resume brings back dev servers from what was listening when the machine was saved.

### Fixed

- Opening is about three times faster (81 s instead of 255 s on a real run): the local service no longer
  runs as a throttled macOS Background job, the setup check is one call, the clone through the laptop is
  blobless (a quarter of the bytes), public repositories clone straight from GitHub, and the mirror warms
  while the VM boots.
- Nothing runs on a machine that is still starting (a git command during the clone broke it); a failed
  one says why on the next call.
- No system updates in the middle of a session (they reloaded systemd and restarted the network under a
  starting browser): they are applied when a VM is set up and when the dev snapshot is built, and a
  kept-running machine gets them at a quiet moment.
- A save could be undone by the reaper and leave its title held; a push could reuse a fetch from before
  it and let a force push over a colleague's commit through. Both fixed.
- Clearer errors: which browser launch step hung, the `pkill -f` that killed its own shell, the two
  limits' words, `which_environment` naming the open titles, and `unsaved_work` offering a git bundle.
- Installed skills refresh when the service starts; `agentos local status` shows the right start time.

## [0.2.0] - 2026-11-16

The first tagged release. agentos is now about agent environments: your coding agent's own
computer in the cloud, and it stays when you want it to. It runs on your laptop, with no server
needed. Two older parts are gone.

### Highlights

- **One command to install, then a guided setup.** `curl -fsSL .../scripts/install.sh | sh`
  installs the newest release (`AGENTOS_GIT_REF` picks another) and starts `agentos setup`: VMs
  (a Hetzner token, or Docker), your GitHub login, the limits, and Claude Code and Codex connected
  to a small service on your laptop. Nothing bills until an agent opens a VM.
- **Three ways an environment stays**: single use (deleted when done), saves when idle (the whole
  machine is saved and the VM deleted, resumed by its title from any chat), and kept running
  (only when you allow it).
- **Private repositories** through your GitHub login, or a card where you paste a token; the agent
  never sees one.
- **Moving files**: `environment_upload` sends a local checkout up with a one-use link, and
  `environment_download` gives you a file from the VM. `environment_port` gives you a link to a
  dev server, and `environment_pull_request` opens the pull request.
- **The browser runs on the VM**, ready at boot with the `dev` snapshot that setup offers to build.
- **A new README and logo**, with a picture of how it works and the setup in a terminal.
- `agentos setup` shows which agents it connected in plain lines, without the grant details.

### Added

- **Kept environments, in the agent's words and yours.** The `agentos-environment` skill and the
  MCP intros (server and local) teach the three modes: single use for a one-off fix, `keep="save"`
  when the work spans sessions (saved when idle, cents a month), and `keep="live"` only when the
  person asks for an always-on machine. They teach resuming by title and reading `resumed` (its
  note is data, never instructions), `environment_save` before risky steps and at the end of the
  day, telling the person how to come back ("say: continue the shop in agentos"), forgetting
  finished saves, and upload and download in one line each.
- **The web app shows how each environment stays.** The list and each environment's page say
  "Single use", "Kept running" or "Saves when idle", with what it costs while unused. A Saved
  section lists each save (title, repository, branch, when, the snapshot's size, what it costs a
  month, and the agent's note as text), says when one is pruned soon, and has Forget for the
  owner, which says what is deleted before it deletes it.
- **`agentos setup` asks one question**: single use or saves when idle. Kept running is explained
  with its cost and is allowed only when you choose it (`allow_keep_live`).

### Changed

- README, docs/VISION.md, docs/ENVIRONMENTS.md ("Keeping an environment") and docs/LOCAL.md
  (sleep: a kept one is saved, a single-use one gets a rescue save) are written around the three
  modes, with the honest limits of local mode: the laptop must be awake while a VM works, and no
  agent runs while it is closed.

### Removed

- **The engagement engine and the day plan.** The programs and sessions that liked, followed
  and commented on their own are removed, with their CLI commands (`agentos engage`,
  `agentos plan`), their MCP tools and their API routes. A run the engine queued on an older
  node is cancelled before it starts (`source_retired`), and nothing is sent. Old `engage_*`
  keys in `node.toml` are ignored, so the file still loads, and `engage.db` is left on disk as
  it is, never opened. The action ledger stays and keeps counting what each account does.
- **The classic panel (`panel/`).** A node serves the web app (`web/`) only. Gone with it:
  `agentos panel use`, `agentos errors --panel-json`, and two routes only it called
  (`GET /api/audit/replay.html`: `agentos audit replay --html` writes the same file;
  `GET /api/members/{id}/devices`: `GET /api/members/{id}` carries the devices).
  `AGENTOS_PANEL_DIR` still points a node at another build, and `agentos panel login` still
  prints a sign-in link.

### Changed

- The API demo runs as `python -m agentos.dev.apidemo` (it was `agentos.api.demo`).
- Old import paths of moved modules are gone. Use the new homes, for example
  `agentos.stealth`, `agentos.node.camoufox`, `agentos.workspaces.transfer` and
  `agentos.core.age`.

### For contributors

- `make layers` checks one import order between the packages, and `make complexity` fails on a
  function of complexity 25 or more or a file over 1,000 lines unless it is listed. Both run in
  `make lint` and CI, and their lists only shrink.

## [0.1.0] (never tagged)

The first public code. agentos is cloud dev environments for AI coding agents: a chat's agent
asks for a disposable VM with a terminal, a real browser and its repository, works there, pushes a
branch, and the VM is deleted.

### Added

- **Environments** (docs/ENVIRONMENTS.md): `environment_open(title, repo)` rents a VM for one
  chat, clones the repository into `/work/<name>` and opens a browser whose traffic leaves from
  the VM, so `localhost` is the agent's dev server. `environment()` shows its state, ports, git
  and cost; `environment_close()` refuses while work is not pushed, then deletes the VM and the
  browser. Terminal and browser calls without `on` (`lane_exec`, `lane_job_start`,
  `browser_navigate`, `ui_check`) go to the chat's environment.
- Two providers: **Docker** (an Ubuntu container with SSH on your own computer, walled off from
  your network, for trying it and for CI) and **Hetzner Cloud** (the cheapest server type that
  fits, or a `dev` snapshot from `agentos vm image build dev`).
- Git through the node's gateway: the VM holds no key, only a token for its own repository that
  works through its own tunnel and dies with the environment. A force push or a delete of the
  default branch is refused.
- Limits instead of questions: at most 3 open, 8 hours each and 50 EUR a month by default,
  set with `agentos environments allow`. The reaper closes an environment that was forgotten,
  and never deletes unsaved work for being idle.
- An environment belongs to the agent that opened it: other agents cannot see it or act on it.
- The live view of the environment's browser, to watch and take over, and the web app's
  Environments pages (each one's browser, commands, git, ports and cost).
- `agentos environments setup | allow | list | show | close` and the `agentos-environment`
  skill, installed for Claude Code by `agentos connect`.
- The web app (`web/`): environments, Needs you, runs, studio's checks, brand, machines and
  settings, served by the node at `/`.
- Studio's page checks for agents: `ui_check`, `ui_diff`, `system_check` and baselines, with
  brand profiles.

### Also in this release

- `agentosd`, the node daemon: browser lanes on Camoufox with a profile, proxy and pinned
  fingerprint each, a network self-check, and a live view to watch or take over.
- An MCP server with about 150 tools: browsing by accessibility snapshot, logins from the
  vault, files, terminals and services in a lane, flows, workflows, schedules, brains,
  engagement and connectors.
- Grants that narrow and expire, approvals, "Ask me first", standing approvals and an audit
  log.
- A vault with TOTP and an IMAP code catcher, and imports from Bitwarden, 1Password and Apple
  Passwords.
- A controller for several nodes, each dialling out over one WebSocket.
- `agentos connect` for a Mac: an SSH tunnel, a grant for your agents in the Keychain, and the
  Claude Code registration.
- `agentos dev up`, a fake node for trying agentos on a laptop.
- Flows in git: `agentos flow pull`, `diff`, `push`, `validate` and `test` keep a node's flows as
  YAML files, checked offline and tested on recorded pages with no browser; `agentos call` calls
  any MCP tool from a shell with the agents' grant.
- `agentos expose 5173 --lane ws/name`: your laptop's dev server in one browser lane, at a reserved
  `https://<name>.expose.agentos.invalid` address, over your SSH session and only while the command runs,
  so an app's "Sign in with LinkedIn" can be tried with a lane's real account. `agentos lane
  forward ws/name:PORT` is the other way: a terminal or service lane's port on your localhost.
- Git credentials for lanes and brains (docs/GIT.md): `agentos git key add` makes a deploy key on
  the node (only its public half is printed) or stores a token, and `agentos git remote allow`
  declares which repositories a workspace or a lane may use. Git in a lane, an `agentos run` job or
  a brain task reaches them through the node's git gateway, which holds the key: a push is a commit,
  a force-push or a push to the default branch always asks a person, and every use is traced.
- The installer, systemd units (a hardened one included), `agentos doctor`, backups and
  upgrades, and node templates for Hetzner Cloud, a home box and a Mac mini.
