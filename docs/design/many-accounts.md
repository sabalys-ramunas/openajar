# Many accounts, one machine

The owner's words: "if there are 2 tasks that are the same but need to be done from 3 company accounts,
it should be automated: the browser profile switches, the login changes, and the playbook runs on the same
VM instead of recreating a VM; the browser profile switched with its ID, proxy and the like."

Status: built on branch `accounts/many` (2026-11-29). Measured on an openajar environment (Hetzner cx33:
4 vCPU, 8 GB) with real Camoufox browsers behind test proxies of our own.

## 1. What already worked, and what was missing

Before this work, a node already held several accounts side by side, one **lane** per account:

| Piece | Where | What it already did |
|---|---|---|
| One lane per account | `openajar lane create biz-a/linkedin`, src/openajar/node/lanes/ | Its own profile directory (cookies, storage, history), its own browser process, its own X display and live view, its own systemd scope |
| Cold, warm, active | docs/ARCHITECTURE.md section 3, node.toml `max_warm_lanes` (default 3), `max_slots` | A lane opens from its profile on disk, stays warm while used, and the least recently used idle lane goes cold when the cap or the memory floor is reached (`_reserve`, `_pick_victim`) |
| Its device and its proxy | `openajar proxy add`, `openajar device create --proxy`, docs/PROXIES.md | One pinned fingerprint and one static proxy per company, reused on every launch; the first launch pins the timezone and language where the proxy exits |
| The exit IP self-check | quarantine.py (AUD-14) | Every warm-up reads the exit IP inside the new browser: a proxied lane never leaves from the node's address, an IP-literal proxy must exit from its own address, a gateway's first exit is pinned and a change quarantines the lane |
| Its login | `openajar vault add --lane biz-a/linkedin`, `login`, `vault_fill` | An entry fills only on the lanes it is bound to (vault/policy.py `lane_bound`) |
| A flow for any account | a flow bound to `*/linkedin`, `flow_run(name, on="biz-b/linkedin")` | One run per call, on the lane named |
| The runner | runner/dispatch.py | One run per lane at a time, at most `max_concurrent` runs (`min(2, max_warm_lanes - 1)`), fair across workspaces; a hold, a captcha or a person in control defers that lane's runs only |
| Pace | policy/pace.py | Each lane's posting pace and waking hours, checked on every publish |
| Machines | docs/NODE-TEMPLATES.md, `node join`; docs/ENVIRONMENTS.md | A node can run on a Hetzner server joined to a controller; an environment is a separate VM for one agent's task |

So for "run this flow for A, B and C on one machine" an agent could already do it, in three calls:

```
flow_run(name="any.linkedin.post", on="biz-a/linkedin", params={...})
flow_run(name="any.linkedin.post", on="biz-b/linkedin", params={...})
flow_run(name="any.linkedin.post", on="biz-c/linkedin", params={...})
```

Each run switched the machine to that account (with `max_warm_lanes` reached, the previous lane went cold
first). What was missing:

1. **One call for several accounts**: no fan-out, so no parent to watch or cancel as one, no per-account
   params in one call, no one-at-a-time or warm-cap parallelism of the caller's choice, and the same for
   connector tools and schedules.
2. **The same post from several accounts**: nothing refused it. Three calls could post one text from
   three companies' accounts on one site in a minute.
3. **The switch as one checked step**: the exit IP was checked, but a lane with no proxy started from the
   machine's own address, two accounts could be pointed at one proxy label or two labels at one exit
   address, the timezone and language the new browser showed were never compared with its pin, and a
   switch left no record of what the account came up as. A proxied browser's own background traffic
   (DNS prefetch, the predictor, HTTP/3, connectivity checks, DoH) was not turned off for account lanes
   (it was for environments' browsers).
4. **Isolation proved channel by channel**: cookies across a device's lanes had one test; the other
   channels had none.
5. **A machine that sleeps**: a Hetzner node could be made, not put to sleep and woken with its accounts.

## 2. One call for several accounts

```
flow_run(name="any.linkedin.post",
         accounts=["biz-a/linkedin", "biz-b/linkedin", "biz-c/linkedin"],   # or a pattern: "*/linkedin"
         params={"image": "..."},                                            # shared
         per_account={"biz-a/linkedin": {"text": "...", "page_id": "11"},    # each company's own
                      "biz-b/linkedin": {"text": "...", "page_id": "22"},
                      "biz-c/linkedin": {"text": "...", "page_id": "33"}},
         parallel=1,                                                         # optional
         wait_seconds=60)
```

It returns one id for the whole fan-out and one result per account:

```
{"id": "fan_...", "kind": "fanout", "status": "succeeded_verified", "done": true, "parallel": 1,
 "accounts": [{"on": "biz-a/linkedin", "id": "run_...", "status": "succeeded_verified", "proof": {...}, ...},
              {"on": "biz-b/linkedin", ...}, {"on": "biz-c/linkedin", ...}],
 "counts": {"succeeded_verified": 3}}
```

- The typed tool of a pattern flow (`flow_any_linkedin_post`) takes the same `accounts`, `per_account` and
  `parallel`; a connector tool (`linkedin_post`) takes `accounts` as a list of surfaces, each acting as
  its own account through its own binding.
- Schedules: `POST /api/schedules` with `accounts` (and `per_account`), and `openajar flows schedules add
  FLOW --accounts a,b,c --per-account-file F`, make one schedule per account, together or not at all
  (runner/schedule_accounts.py). Each account fires on its own, at its own pace slot.
- Workflow steps: a workflow belongs to one workspace, and its action steps already name one account's
  operation each, so a step per account is how a workflow runs for several of them. The same-content
  rule (section 5) is checked where every run is queued (`submit`), so a workflow that would post the
  same text from two accounts stops at the second step. An `accounts` field on one step is not built.
- `run_status(id="fan_...")` reads the parent's status from its children (running, waiting, then
  succeeded_verified, succeeded_unverified, partial, failed or cancelled), and `run_cancel` on it cancels
  every child that has not finished.
- **Each account runs as itself.** Each child is an ordinary run on its own lane: its own authorization
  and, with Ask me first on, its own approval card; its own pace ledger row; its own holds and signals. A
  child refused at the start (its pace, a broken connector) is recorded as `refused` and the others are
  queued anyway. A captcha or a hold on one account defers that account's run only (tested with a held
  lane: the other two finish).
- **Parallel.** At most `parallel` children run at once (dispatch asks `fanout_turn`); by default as many
  as the warm cap and the runner allow (`min(max_warm_lanes, max_concurrent)`), so on a machine with one
  warm browser the accounts go one after another, the machine switching from one to the next.
- **Retries.** An idempotency key gives each child `<key>/<account>`; the same key returns the same
  fan-out. A keyless call identical to a fan-out still open within an hour gets that fan-out back.
- **Limits.** At most 10 accounts per fan-out (docs/RESPONSIBLE-USE.md: one business's handful). A flow
  bound to one browser refuses `accounts` and says to bind it to a pattern.

Code: runner/fanout.py (the parent, the children, the turn, the view, cancel), runner/tools.py
(`run_accounts`), runner/connectors/tools.py (`run_surfaces`), runner/schedule_accounts.py.

## 3. The switch: each account behind its own exit, as one

When the machine moves to an account, everything that makes it that account changes together, to its own
values and never to anything else:

| What | How it switches | Checked |
|---|---|---|
| Profile directory | The lane's own `lanes/<ws>/<name>/profile`; one browser process per lane, so the previous account's browser, its memory and its open connections are gone (or in another process) | each launch's command line names its own profile (node test) |
| Device identity | The lane's pin (or its device's pin), reused byte for byte; never drawn again | the pin's digest is the same on every `switched_in` event |
| Proxy | The lane's (or its device's) proxy label, given to the browser at launch, so its very first request already goes through it | the test proxies' logs: no request of one account ever reached another's proxy |
| Exit IP | Read inside the new browser before it serves (the self-check) | a proxy that is down, or an exit that moved, quarantines that lane only |
| Timezone and language | From the pin, which took them from the exit on the first launch | compared inside the new browser with the pin (`verify_identity`); a difference closes the browser before it serves |

New in this branch (node/lanes/own_exit.py, node/camoufox/prefs.py):

- **`own_proxy_per_account = true`** in node.toml: an account lane with no proxy of its own does not start
  (it would leave from the machine's own address), and neither does one whose proxy is another account's
  (the same label, or another label pinned to the same exit address). An account is a device (one
  company's computer, shared by its lanes, docs/PROXIES.md) or a lane of its own. The lane is held with
  the reason, the runner defers its runs, and the other accounts go on.
- **The identity check**: after the exit IP passes, the browser's `Intl` timezone and `navigator.language`
  are compared with its pin.
- **A `switched_in` event** per open: proxy, exit IP, timezone, language, the pin's digest, the profile
  and how long the switch took (`switch_refused` when it was refused).
- **Nothing around the proxy**: a proxied account lane now launches with DNS prefetch, the predictor,
  link prefetch and HTTP/3 off, and the quiet prefs environments' browsers already had (no failover to
  direct, no connectivity or captive portal checks, DoH off, no telemetry or Safe Browsing polls). WebRTC
  was already ICE through the proxy only.

No identity is generated, varied or rotated here: a lane's pinned device and its own proxy are reused
exactly, launch after launch. "Switching proxies" means only that the machine moves from one account's own
exit to another account's own exit.

## 4. Where the machine is: a node on a cloud VM

Two places could hold the accounts:

- **A node on a cloud VM** (node templates, `node join`): agentosd with its lanes, the vault, grants,
  approvals, the pace ledger and the scheduler, on a Hetzner server joined to the owner's controller.
- **Lanes inside a saved environment**: an environment's VM, kept with `keep: "save"`.

**Chosen: the node on a cloud VM.** Reasons:

1. *Trust.* An environment is the agent's machine: the agent has a root shell there and runs code nobody
   reviewed (install scripts, a PR's tests). docs/ENVIRONMENTS.md says what is not on it: "openajar itself,
   a node token, a grant, the vault, any key or token, any account". Account profiles there would put every
   company's cookies one `cat` away from any agent, beside the proxies' credentials, outside grants,
   approvals and pace. A node is the trusted side: agents reach accounts only through its tools.
2. *Everything above is the node's.* The warm cap, the scheduler, holds, the self-check, the pace ledger,
   own_proxy_per_account and the fan-out all run in agentosd. An environment has one browser and none of
   them.
3. *Long-lived by design.* docs/design/vms.md: a VM that joins as a node "fits long-lived capacity (more
   browser lanes, a company's lanes on their own IP)". It is made once, not per task.
4. *Its address does not matter.* Every account leaves through its own proxy, so a node that wakes on a
   new server with a new IP looks the same to every site.

Sleep and wake (built, deploy/templates/hetzner/sleep.sh and wake.sh, docs/NODE-TEMPLATES.md): a clean
shutdown (agentosd closes every browser and writes its profile out), a disk snapshot labelled
`openajar-node=NAME`, the delete only once the snapshot is available; wake makes a server from the newest
snapshot with no user data. The scripts are tested against a fake hcloud; no real node was put to sleep
here. What they rely on, a whole-disk snapshot of a machine running lanes and then a new server from it,
is the path an environment's save takes; its run with accounts on it is prepared and still to verify
(section 7).

## 5. The rules a fan-out keeps

From docs/RESPONSIBLE-USE.md, not negotiable:

- **One business's handful of accounts it owns or may run**: at most 10 per fan-out, each a lane the
  caller's grant reaches.
- **Each account acts as itself**: its own lane, device, proxy, login, approval and pace. Nothing is
  generated or varied per account.
- **Reads, drafts and downloads fan out freely.**
- **A publish goes through each account's own pace**, and is refused when it would publish the same
  content from more than one account of the same site, in one fan-out or within a day
  (runner/same_content.py, error `same_content`, 403):

  > refused: biz-a/linkedin and biz-b/linkedin would post the same text on linkedin.com in one fan-out,
  > and the same post from several accounts of one site reads as coordinated. Give each account its own
  > words and its own pictures (per_account), or post from one of them.

  The same content: the post's words (every string param that is not a choice, an id or an address),
  equal after folding case, accents, spacing, punctuation and links, or near-identical (a difflib ratio
  of 0.9 or more, on texts of 40 characters or more); or the same media (an upload param's file, by its
  bytes' sha256 from that lane's own inbox, and for an image, a difference hash within 6 bits when Pillow
  is installed, so a re-encoded copy counts). The fan-out is refused whole, before anything is authorized
  or queued. The day check runs wherever a run is queued (tools, schedules, workflows, the panel), so
  three single calls cannot do what one fan-out may not. A profile sync, which sets the same field on
  every account by design, and a site API's try are not posts and are not checked. The sends ledger of a
  workflow's send step (mail) keeps its own daily limit per account; a flow that sends to people runs only
  as such a step.
- **Workspaces**: the parent holds no output; each child's result stays on its own run, and a view shows
  a child only to a caller whose grant sees that child's browser (the others are counted as `hidden`, not
  named). Nothing one child produces is an input of another.

## 6. Isolation, channel by channel

Each channel has a test. "Node" tests run real Camoufox browsers on the VM (tests/node/test_many_accounts_node.py,
behind three test proxies of our own on 127.0.0.2, .3 and .4 that connect onwards from their own address
and serve only the fixture site and `.test` names); "unit" tests run anywhere.

| Channel | Test | Result |
|---|---|---|
| Cookies (page and server set) | node: storage | pass: B saw none of A's; A's came back after B |
| localStorage, sessionStorage, IndexedDB | node: storage | pass |
| Service workers, CacheStorage | node: storage (both supported on `localhost`) | pass: B has no registration and no cache of A's |
| HTTP cache | node: storage (`/cached` with max-age) | pass: B fetched for itself (server count 2), A's copy stayed A's (1) |
| Connection pool, keep-alive | node: switch (proxy logs) | pass: each browser is its own process; no request of one account reached another's proxy |
| Proxy and exit IP | node: switch, A B C A B C A | pass: every visit left from its own exit, read inside the browser; the site saw no request from the machine itself |
| DNS | node: names (tcpdump on port 53, with a positive control) | pass: no name of the page (dns-prefetch, preconnect, prefetch, links, images) was looked up on the machine |
| WebRTC | node: names (a STUN socket on the machine, ICE candidates) | pass: no STUN packet left the machine; the only reflexive address is B's own exit, host candidates are mDNS names |
| Timezone and language | node: switch; unit: own_exit | pass: Europe/Vilnius, Europe/Berlin, Europe/Paris, each matching its pin, every switch |
| Downloads and the files inbox | node: side by side | pass: each download landed in its own lane's outbox only |
| Clipboard | node: side by side (xclip on each display) | pass: each display holds only its own copy |
| Display and window titles | node: side by side (xwininfo) | pass: each account's display shows only its own windows |
| Autofill and saved forms | node: storage | pass: Camoufox keeps no form history and no saved passwords at all (`browser.formfill.enable` and `signon.rememberSignons` off), so no profile holds what a form was given |
| Browser history | node: storage (places.sqlite) | pass: A's page is in A's history only |
| The vault | unit: test_many_accounts_isolation | pass: each company's login fills on its own lane only |
| Run state and step journal | unit: test_many_accounts_isolation | pass: each child keeps its own params, journal and step state; the parent keeps no output |
| A proxy down, an exit moved | node: proxy down, exit moved; unit: own_exit | pass: that account is held with the reason, never falls back, the others open; it comes back once its own proxy answers |
| A restart | node: restart (prepare, new manager, verify) | pass: same exit, same pin, own marks back, none of the others' |

## 7. Measured

On a Hetzner cx33 (4 vCPU, 8 GB), with `max_warm_lanes = 1`, so every open is a switch:

- **Switch time** (the previous account's browser closed, the next one launched with its own profile, pin
  and proxy, its exit IP and its timezone and language checked): median **2.5 s** (2.34 to 2.67 s over 4
  switches). A first launch, which also pins the device: 3.5 to 4.2 s.
- **Memory per warm lane** (PSS of the browser and its child processes, on a blank page): median
  **428 MB** (482 to 496 MB on a first launch). A real site's page adds to it; the docs' 500 MB a warm
  browser is the planning number.
- **One fan-out for three accounts** through the real runner and flow driver (fill, click, readback),
  one account at a time: **52.5 s** for the three, each `succeeded_verified`, each post from its own exit.
- **Save and restore of the machine**: prepared, not yet verified. The three accounts were set up on the
  machine (`tests/node/many_accounts_rig.py prepare --home /work/many-home`: each lane launched behind its
  own proxy, marks written, the manifest kept), and the machine was saved whole (save `sh4p52a93qj`, a
  3.9 GB disk snapshot) and deleted. Resuming it to run `verify` was refused for two hours by the node's
  two-machine limit, then by Hetzner's request limit, so the comparison after the restore is still to run:
  `environment_open(title="many accounts one machine check")`, then
  `cd /work/openajar/tests/node && uv run python many_accounts_rig.py verify --home /work/many-home` (exit 0
  when every account's exit, pin, timezone, language and marks are as before). The same comparison passed
  across a restart of the node (section 6).

## 8. Not built

- An `accounts` field on one workflow step (a step per account works today, section 2).
- A node sleep driven by openajar itself (`openajar node sleep`, the controller deciding when): the
  scripts are the owner's to run.
- Near-identical video (only byte-identical media and still images are compared).
