"""`openajar job wait`: an agent's background shell waits for a job with no model turns."""

from openajar.client import jobwait


class Session:
    """terminal_job_read answers: running for `runs` waits, then exited."""

    def __init__(self, runs: int, exit_code: int = 0, state: str = "exited"):
        self.runs, self.exit_code, self.state, self.calls = runs, exit_code, state, []

    def call(self, tool, arguments=None):
        self.calls.append((tool, dict(arguments or {})))
        if arguments.get("until_exit"):
            if self.runs > 0:
                self.runs -= 1
                return {"state": "running", "stdout": "", "stderr": ""}
            return {"state": self.state, "exit_code": self.exit_code, "stdout": "", "stderr": ""}
        return {"state": self.state, "exit_code": self.exit_code, "duration_s": 412.0,
                "stdout": "built 3 targets\n", "stderr": "warning: x\n"}


def test_it_waits_until_the_job_ends_then_reads_its_end():
    s = Session(runs=2, exit_code=3)
    said = []
    end = jobwait.wait_for(s, "job-1", on="e1.abc", say=said.append)
    waits = [a for t, a in s.calls if a.get("until_exit")]
    assert len(waits) == 3 and all(a["wait_s"] == jobwait.WAIT_S and a["on"] == "e1.abc" for a in waits)
    assert waits[0]["stdout_offset"] == -1  # each wait reads almost nothing: the end is read once, at the end
    last = s.calls[-1][1]
    assert "until_exit" not in last and last["stdout_offset"] == -jobwait.TAIL_BYTES
    assert end["stdout"] == "built 3 targets\n" and jobwait.exit_code_of(end) == 3 and len(said) == 2


def test_a_timeout_stops_waiting_and_says_the_job_runs_on():
    now = [0.0]

    def clock():
        now[0] += 50.0
        return now[0]

    s = Session(runs=100)
    s.state = "running"
    end = jobwait.wait_for(s, "job-1", timeout_s=120, clock=clock)
    assert jobwait.exit_code_of(end) == jobwait.EXIT_STILL_RUNNING
    assert all(a["wait_s"] <= 120 for t, a in s.calls if a.get("until_exit"))


def test_a_job_that_did_not_exit_has_its_own_exit_code():
    assert jobwait.exit_code_of({"state": "cancelled", "signal": "SIGTERM"}) == jobwait.EXIT_NOT_EXITED
    assert jobwait.exit_code_of({"state": "exited", "exit_code": 0}) == 0
