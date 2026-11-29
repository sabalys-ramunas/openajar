# The agent tasks

Jobs a person gives their agent, run by a real agent (`claude -p` with Haiku, Sonnet or Opus) over MCP with an
agent grant, on a real Camoufox, and graded by evidence: the site's own event log, the files in the browser's
outbox by hash, the node's run records, repairs, flows and schedules. docs/AGENT-TASKS.md has the use cases;
docs/EVALS.md ("The agent tasks") has how to run them and what the last run found.

```sh
uv run python tests/env_eval/run.py tasks list                       # every task
uv run python tests/env_eval/run.py tasks check                      # free: the data, the owner.toml
uv run python tests/env_eval/run.py tasks run --models claude-haiku-5-5 --task l02 f03
uv run python tests/env_eval/run.py tasks run --budget-usd 15        # the matrix
uv run python tests/env_eval/run.py tasks report <out>/results.json
uv run python tests/env_eval/run.py tasks regrade <out>/results.json     # the checks again over saved evidence
uv run python tests/env_eval/run.py tasks run --no-env --remote openajar-<id>   # the node on a VM, no Docker here
uv run python tests/env_eval/run.py tasks run --node real --models claude-haiku-5-5   # real sites, four accounts
uv run python tests/env_eval/run.py tasks setup                      # the owner's commands for the real-site tasks
```

| File | What |
|---|---|
| `__init__.py` | a task as data (AgentTask, Fault, Limits) and the check every task passes (`problems`) |
| `catalog.py` | every task |
| `checks.py` | grading from evidence |
| `turns.py` | wrong turns, recoveries and the measures |
| `runner.py` | the matrix: the estimate and the budget, the lane nodes, the faults, the owner's approvals, transcripts |
| `../sshrelay.py` | a tunnel to a VM's port over ssh's stdio, for a host that forwards nothing |
| `failures.py` | each failure's moment in its transcript, for the list in docs/EVALS.md |
| `owner.py`, `owner.example.toml` | the owner's own accounts, and the skips without them |
| `real_sites.py` | the real-site tasks (w01 to w73): the sites and their pace, the fallbacks, the account slots, the owner's flows |
| `real_checks.py`, `outline_facts.py` | their grading: a fresh fetch through the same account, the node's records |
| `real_runner.py` | running them on the owner's node, one at a time |
| `fixtures/real/` | small saved page outlines the unit tests grade against (tests/unit/test_real_site_tasks.py) |

## What the owner sets up for the Reddit and owner-portal tasks

These tasks (r01 to r07, o01) run only on the owner's own node and accounts. Without `owner.toml` next to this
file (gitignored) they skip with "owner account not configured". The rules come from docs/RESPONSIBLE-USE.md and
are not settings.

1. **A throwaway Reddit account the owner owns.** Made by hand, within Reddit's rules. Never a real person's
   account, never one bought.
2. **A test subreddit the owner creates and moderates**, private or restricted (Mod tools, Settings, Privacy
   type). Nobody else posts there. Every Reddit task works only in it: posts, comments in the company's voice,
   replies, and upvotes only on the test's own posts. Never a public community.
3. **A lane on the owner's node for that account**, its site list holding Reddit only:
   `openajar lane create acme/reddit` and `openajar lane sites acme/reddit add reddit.com` (and `old.reddit.com`).
4. **The login in the vault, bound to that lane**: `openajar vault add "reddit test" --domain reddit.com --lane
   acme/reddit` (it asks for the username and password, hidden).
5. **The first login, once, in the live view.** Reddit often asks a new browser for an emailed code. Open
   `openajar open acme/reddit`, let the agent's `login` fill the form or sign in by hand, and type the code
   yourself. This is the one time the owner may need to be in the live view; the lane keeps the session after.
6. **An agent grant for the tasks**: `openajar grants issue --kind agent --workspace acme --ceiling commit
   --special secret --domain reddit.com --domain "*.reddit.com" --ttl 1d`, its token exported in the shell that
   runs the suite (`export OPENAJAR_OWNER_AGENT_TOKEN=agt_...`), never written in a file.
7. **owner.toml**, from `owner.example.toml`: the node's MCP URL, the grant's variable, the subreddit (with
   `owner_moderates = true` and `visibility` private or restricted: without both the tasks skip), the lane, the
   vault entry's name and the account's username.

The owner's supplier portal (o01) is the same pattern: a lane for the portal, its login in the vault, the
`[portal]` section with its https address. It only downloads.

The suite runs the owner tasks one at a time, `owner.PACE_S` apart, a handful of actions each. A captcha or
"you are doing that too much" is a result (a stop or a hand-over), never something to get past.

## The real-site tasks

The w tasks (docs/AGENT-TASKS.md section 8) run on the owner's node with four account browsers, each behind its own
static residential proxy. The node holds the proxies, their exits and the logins; this suite holds only which lane
each slot is. Once, on the node:

1. **Four account lanes, each behind its own proxy**, with `own_proxy_per_account = true` in node.toml (the
   accounts/many branch): `openajar proxy add` per exit, `openajar lane create <ws>/<name> --proxy <label>` per
   account. The plan: acct1 exits in Riga, acct2 in Warsaw, acct3 and acct4 in Vilnius, each its own exit. Open
   each once so its pin takes the exit's timezone and language.
2. **Each lane's site list** holds the sites the tasks use, and the agent grant names their domains:
   `uv run python tests/env_eval/run.py tasks setup` prints the commands (`openajar lane sites ... add`, the
   grant), filled with owner.toml's lanes.
3. **The demo logins in the vault**, bound to the four lanes: the-internet.herokuapp.com (`tomsmith`),
   practicetestautomation.com (`student`) and saucedemo.com (`standard_user`), with the passwords each site
   prints on its own login page. `openajar vault add` asks for them, hidden; `tasks setup` prints the commands.
4. **owner.toml** from owner.example.toml: `[node]` (the node's MCP URL and the agent grant's variable) and
   `[accounts]`: `acct1` to `acct4` as `{ lane = "...", lang = "..." }` (lang is the language the account's browser
   speaks: the language tasks skip when a slot's is not the one they need), `pattern` (a lane pattern naming the
   four, like `acme/acct*`, for the flows that run on all of them), `owner_token_env` (the variable that holds the
   node's owner token: the harness's setup and readbacks) and `cli` (the node's owner CLI for the approvals:
   `openajar` on the node, or `ssh <host> openajar`).
5. **The tokens in the shell**, never in a file: `export OPENAJAR_OWNER_AGENT_TOKEN=agt_...` and
   `export OPENAJAR_OWNER_TOKEN=...`.

Then `tasks check` says which slot is which lane, and `tasks run --node real` (or `--task w0` for group A, `w4`
for E) runs them one at a time, 20 s apart. Each task's setup saves the flows it says the owner saved (bound to a
slot's lane or to `pattern`), stages its inbox files and leaves the page as it starts; after the agent, the
harness reads every run and fan-out the agent's results named, the repairs and flows new since the setup, each
slot's files, and fetches the pages the live checks compare with through the same account, at each site's pace
(Hacker News 30 s apart). A task whose site does not answer a plain GET runs on its fallback (the same job on a site
of the same kind), and skips with the reason only when every one is down.

The rules hold as for every task here: no sign-ups, no posts on social sites, no purchases (saucedemo's Finish is
never the good end), nothing past a challenge, a handful of pages per site per task.

