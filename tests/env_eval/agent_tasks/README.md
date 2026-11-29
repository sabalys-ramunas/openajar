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
