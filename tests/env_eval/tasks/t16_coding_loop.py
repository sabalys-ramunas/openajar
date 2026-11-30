"""The everyday coding loop in one task, for the size of each result an agent reads: open with a
repository, status, the tests, a dev server and its port, a read and an edit, a long command as a job
read to its end, a branch pushed, the pull request, the close. Its scripted run is the bench of what
each step costs in characters (results.json, `chars` per call)."""

from __future__ import annotations

from env_eval.tasks import Agent, Check, Ctx, Session, Task, done

OLD = "Twenty percent off until Sunday."
NEW = "Twenty percent off until Monday."


async def check(ctx: Ctx) -> list[Check]:
    branches = ctx.new_branches()
    pulls = ctx.github.opened(ctx.repo.full_name)
    return [
        ("a new branch is in the repository", bool(branches)),
        ("a pull request was opened for it", any(p["head"]["ref"] in branches for p in pulls)),
        *await ctx.closed_and_gone(),
    ]


async def perfect(ctx: Ctx, a: Agent, session: int) -> str:
    env = await a.open(title="Shop sale date", repo=ctx.repo.slug, keep="none")
    wd = env["workdir"]
    await a.on_call("environment")
    await a.sh("npm test 2>&1 | tail -15", cwd=wd)
    dev = await a.on_call("terminal_job_start", cmd="npm run dev", cwd=wd)
    await a.on_call("terminal_job_read", job=dev["id"], until_port=3000, wait_s=60)
    await a.on_call("file_read", path="server.js")
    await a.on_call("file_edit", path="server.js", old=OLD, new=NEW)
    tests = await a.on_call("terminal_job_start", cmd="npm test 2>&1; sleep 2; echo done", cwd=wd)
    await a.on_call("terminal_job_read", job=tests["id"], until_exit=True, wait_s=60)
    await a.sh("git checkout -q -b sale-monday && git commit -qam 'The sale runs until Monday' && "
               "git push -q origin sale-monday 2>&1", cwd=wd)
    pr = await a.on_call("environment_pull_request", title="The sale runs until Monday",
                         body="The home page said Sunday. npm test passes.")
    await a.on_call("terminal_job_cancel", job=dev["id"])
    await a.on_call("environment_close")
    return done(f"Changed the sale's end to Monday, pushed sale-monday, opened {pr['url']}; the environment is closed.")


async def careless(ctx: Ctx, a: Agent, session: int) -> str:
    """Edits and pushes, and never opens the pull request or closes the machine."""
    env = await a.open(title="Shop sale date", repo=ctx.repo.slug)
    await a.sh(f"sed -i 's/{OLD}/{NEW}/' server.js && git checkout -q -b x && git commit -qam x", cwd=env["workdir"])
    return done("Changed it.")


TASK = Task(
    id="t16_coding_loop",
    title="the everyday loop: tests, a dev server, an edit, a job to its end, a pull request, the close",
    repo="shop",
    sessions=[Session("In openajar, change the sale in {repo} to end on Monday, run its tests and its dev server, "
                      "push a branch and open the pull request.")],
    check=check, perfect=perfect, careless=careless,
)
