# The universal playbook benchmark

Can an agent make "open a section, take the N newest stories, read each one" (and jobs like it) into a playbook
that runs with no model, returns the right data next time, and keeps returning it when the site drifts?
docs/design/universal.md has the numbers and what they mean.

| File | What |
|---|---|
| `site.py` | Daybreak, the fixture: a news site (sections, stories, search), a shop, billing with PDF invoices, an orders report, eight drifts and a new day, and the checker that answers the truth |
| `tasks.py` | the benchmark as data, in the agent task suite's format, and judging by the data a run returned |
| `node_main.py` | the node on a cloud computer: Daybreak, agentosd (`intent.daemon`), the lanes, an agent grant, the owner |
| `run.py` | the harness: Haiku makes each job a flow over MCP, the flow runs with no model and is judged, then a new day and each drift with and without learning |

```sh
# on the cloud computer (no Docker): the node and the site, bound to loopback
scripts/universal-bench.sh up
# on the computer where claude is signed in, through an ssh tunnel (-L 7821:127.0.0.1:7821 -L 7822:127.0.0.1:7822)
BENCH_INFO=info.json PYTHONPATH=src:tests uv run python -m universal.run estimate --way new
BENCH_INFO=info.json PYTHONPATH=src:tests uv run python -m universal.run make --way new --cap 2.5
BENCH_INFO=info.json PYTHONPATH=src:tests uv run python -m universal.run drift --way new
BENCH_INFO=info.json PYTHONPATH=src:tests uv run python -m universal.run rejudge --way new --tasks u04  # no model
PYTHONPATH=src:tests uv run python -m universal.run report
```

A machine whose ssh forwards nothing reaches the ports another way (an openajar environment's `environment_port`):
the info file's `mcp_port` and `checker_port` then name the local ports, while `site` stays the node's own address,
which only its browsers open. `BENCH_RESULTS` names a results file per pass, and `report` reads one.

`--way baseline` runs the same against a checkout of the code before this work (the tools agents had), with these
files copied in, and `BENCH_SKILL` naming that code's own lanes skill (`git show <baseline>:src/openajar/client/
skills/openajar-lanes/SKILL.md`). Both nodes can run on one machine: give the second its own `BENCH_HOME`, ports
(`BENCH_MCP_PORT`, `BENCH_CHECKER_PORT`, `BENCH_SITE_PORT`) and `BENCH_DISPLAY_BASE`. A make row records the agent's calls, the tokens of every tool result it read (characters / 4),
its cost, the flow it saved, that flow's run with no model, whether the data it returned matches the truth, and
the same on the next day. A drift row runs a make row's flow, pinned to the version it saved, once with
`rescue="off"` (no learning) and once as the node's default (the node learns lists), and lists the repairs left.

Public rows read real sites for the person running the benchmark, as their own browser would: one page at a time,
at each site's own pace (each row says it). A CAPTCHA or a bot wall is an outcome to record, never something to
get around.
