"""The live suite's rows, its JSON report and the one table it prints.

A flow row has a result per stage (passed, failed, skipped with a reason, or xfail with the finding)
and the measures the plan asks for, all taken from the tool results. A question row compares the
size of a debugging tool's answer with a full browser_snapshot of the same page and with the
estimated cost of a screenshot (which is never taken).

    python tests/live/report.py live-2026-11-27.json     # print the table of a saved run
"""

from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

STAGES = ("author", "run", "drift", "data_fix", "rescue", "repair", "rerun")
STAGE_TITLES = {"author": "author", "run": "run", "drift": "break", "data_fix": "fix as data",
                "rescue": "rescue", "repair": "repair", "rerun": "run again"}
PASSED, FAILED, SKIPPED, XFAIL = "passed", "failed", "skipped", "xfail"
CELL = {PASSED: "ok", FAILED: "FAIL", SKIPPED: "skip", XFAIL: "xfail"}
NOT_BUILT = "not built yet"


@dataclass
class Stage:
    status: str
    why: str = ""

    def ok(self) -> bool:
        return self.status in (PASSED, XFAIL) or (self.status == SKIPPED and bool(self.why))


@dataclass
class FlowRow:
    site: str
    flow: str
    how: str
    drift: str
    stages: dict[str, Stage] = field(default_factory=dict)
    rescued: bool | None = None
    tries: int = 0
    brief_chars: int = 0
    brief_tokens: int = 0
    rescuer_calls: int = 0
    read_chars: int = 0
    read_tokens: int = 0
    author_tokens: int = 0   # tool output read while authoring the flow (recording it, or saving it)
    screenshots: int = 0
    approvals: int = 0          # every approval a run of this row waited on (a run's own start included)
    rescue_approvals: int = 0   # those a rescue opened: after a fix, or on a run that holds a patch. Must be 0 (D6)
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)

    def set(self, stage: str, status: str, why: str = "") -> Stage:
        if stage not in STAGES:
            raise ValueError(f"unknown stage {stage!r}")
        if status == SKIPPED and not why:
            raise ValueError("a skipped stage needs its reason")
        self.stages[stage] = Stage(status, why)
        return self.stages[stage]

    def skip_rest(self, why: str) -> None:
        """Every stage not decided yet is skipped with this reason (an earlier stage it needs did not pass)."""
        for stage in STAGES:
            self.stages.setdefault(stage, Stage(SKIPPED, why))

    @property
    def passed(self) -> bool:
        return self.screenshots == 0 and self.rescue_approvals == 0 and \
            all(self.stages.get(s, Stage(FAILED, "never decided")).ok() for s in STAGES)

    def public(self) -> dict[str, Any]:
        out = asdict(self)
        out["passed"] = self.passed
        return out


@dataclass
class QuestionRow:
    site: str
    question: str
    tool: str
    status: str
    why: str = ""
    answer_chars: int = 0
    answer_tokens: int = 0
    snapshot_chars: int = 0
    snapshot_tokens: int = 0
    screenshot_tokens: int = 0

    @property
    def passed(self) -> bool:
        return Stage(self.status, self.why).ok()

    @property
    def saving(self) -> str:
        if not self.answer_tokens or not self.snapshot_tokens:
            return "–"
        return f"{100 * (1 - self.answer_tokens / self.snapshot_tokens):.0f}%"

    def public(self) -> dict[str, Any]:
        out = asdict(self)
        out["passed"], out["saving_vs_snapshot"] = self.passed, self.saving
        return out


def build(rows: list[FlowRow], questions: list[QuestionRow], *, meta: dict[str, Any]) -> dict[str, Any]:
    flows = [r.public() for r in rows]
    asked = [q.public() for q in questions]
    return {**meta, "rows": flows, "questions": asked, "summary": summary(flows, asked)}


def summary(flows: list[dict[str, Any]], asked: list[dict[str, Any]]) -> dict[str, Any]:
    stages: dict[str, dict[str, int]] = {s: {} for s in STAGES}
    for r in flows:
        for s in STAGES:
            st = (r["stages"].get(s) or {}).get("status", SKIPPED)
            stages[s][st] = stages[s].get(st, 0) + 1
    def count(stage: str, status: str = PASSED) -> int:
        return stages[stage].get(status, 0)

    rescue_approvals = sum(int(r.get("rescue_approvals") or 0) for r in flows)
    return {"flows": len(flows), "sites": len({r["site"] for r in flows}),
            # the three numbers: rescued, repaired with a test case that passes offline, run again with no rescue
            "rescued": sum(1 for r in flows if r.get("rescued")), "repaired": count("repair"),
            "run_again": count("rerun"),
            # D6: no rescue asks a person. A rescue's approvals must be 0, or the suite fails
            "approvals": sum(int(r.get("approvals") or 0) for r in flows), "rescue_approvals": rescue_approvals,
            "flows_passed": sum(1 for r in flows if r["passed"]), "questions": len(asked),
            "questions_passed": sum(1 for q in asked if q["passed"]),
            "screenshots": sum(r["screenshots"] for r in flows), "stages": stages,
            "all_passed": all(r["passed"] for r in flows) and all(q["passed"] for q in asked)
            and rescue_approvals == 0}


def _num(n: Any) -> str:
    return "–" if n in (None, 0, 0.0, "") else str(n)


def flow_table(flows: list[dict[str, Any]]) -> list[str]:
    head = ["site", "flow", "drift", *(STAGE_TITLES[s] for s in STAGES), "rescued", "tries", "brief tok",
            "calls", "read tok", "shots", "rescue appr", "s"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in flows:
        cells = [r["site"], r["flow"], r["drift"]]
        cells += [CELL.get((r["stages"].get(s) or {}).get("status", SKIPPED), "?") for s in STAGES]
        rescued = {True: "yes", False: "no", None: "–"}[r["rescued"]]
        cells += [rescued, _num(r["tries"]), _num(r["brief_tokens"]), _num(r["rescuer_calls"]),
                  _num(r["read_tokens"]), str(r["screenshots"]), str(int(r.get("rescue_approvals") or 0)),
                  f"{r['seconds']:.0f}"]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def question_table(asked: list[dict[str, Any]]) -> list[str]:
    head = ["site", "question", "tool", "answer tok", "snapshot tok", "screenshot tok (est.)", "saving vs snapshot"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for q in asked:
        if q["status"] != PASSED:
            cells = [q["site"], q["question"], q["tool"], CELL[q["status"]], "–", "–", q["why"][:60]]
        else:
            cells = [q["site"], q["question"], q["tool"], str(q["answer_tokens"]), str(q["snapshot_tokens"]),
                     str(q["screenshot_tokens"]), q["saving_vs_snapshot"]]
        lines.append("| " + " | ".join(cells) + " |")
    return lines


def reasons(flows: list[dict[str, Any]]) -> list[str]:
    """Each skip and expected failure once, with the rows it covers."""
    seen: dict[str, list[str]] = {}
    for r in flows:
        for s in STAGES:
            st = r["stages"].get(s) or {}
            if st.get("status") in (SKIPPED, XFAIL, FAILED) and st.get("why"):
                key = f"{CELL[st['status']]} {STAGE_TITLES[s]}: {st['why']}"
                seen.setdefault(key, []).append(f"{r['site']}/{r['flow']}")
    return [f"- {k} ({len(v)}: {', '.join(v[:6])}{', ...' if len(v) > 6 else ''})" for k, v in seen.items()]


def render(report: dict[str, Any]) -> str:
    s = report["summary"]
    out = [(f"live suite, {report.get('date', '?')}, commit {report.get('commit', '?')}"
           f"{' (dirty)' if report.get('dirty') else ''}: {s['flows']} flows on {s['sites']} sites, "
           f"{s['flows_passed']} passed or skipped with a reason; {s['screenshots']} screenshots"),
           (f"rescued {s.get('rescued', 0)}, repaired {s.get('repaired', 0)}, run again with no rescue "
            f"{s.get('run_again', 0)}; approvals a rescue opened: {s.get('rescue_approvals', 0)} (must be 0); "
            f"approvals a run's own start waited on (the node's policy, not a rescue's): "
            f"{s.get('approvals', 0) - s.get('rescue_approvals', 0)}"),
           ""]
    out += flow_table(report["rows"])
    if report["questions"]:
        out += ["", *question_table(report["questions"])]
    why = reasons(report["rows"])
    if why:
        out += ["", "Why a stage did not pass:", *why]
    return "\n".join(out)


def write(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, sort_keys=False) + "\n")


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python tests/live/report.py live-<date>.json", file=sys.stderr)
        return 2
    report = json.loads(Path(argv[0]).read_text())
    print(render(report))
    return 0 if report["summary"]["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
