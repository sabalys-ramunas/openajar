"""The `repairs` table in runner.db (docs/design/rescue.md 5.2), and the reads the numbers need.

A row is one repair: one patch against one flow version, however many rescued runs made it (`key`
is patch.dedupe_key, unique). `doc` holds the rest as JSON (repairs.Repair). Found by
openajar.core.migrate.discover() through openajar.runner.migrations and applied when the store
opens, as the site API drafts are.

Nothing here holds a hidden param or a vault value: the service masks the operations, the failure
and the recording before a row is written (repairs.RepairService).
"""

from __future__ import annotations

import dataclasses
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from openajar.core import migrate
from openajar.core.errors import ServiceUnavailable
from openajar.core.migrate import Migration, MigrationSet
from openajar.runner.store import RunnerStore

DB = "runner.db"

SCHEMA_V1 = """
        CREATE TABLE IF NOT EXISTS repairs (
          id          TEXT PRIMARY KEY,
          flow        TEXT NOT NULL,
          base        TEXT NOT NULL,
          key         TEXT NOT NULL UNIQUE,
          state       TEXT NOT NULL,
          created_at  TEXT NOT NULL,
          updated_at  TEXT NOT NULL,
          doc         TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS repairs_flow ON repairs(flow, base, state)
"""


def _v1(conn: sqlite3.Connection) -> None:
    _create(conn.execute)


MIGRATIONS = MigrationSet(package="flow_repairs", db=DB, migrations=(Migration(1, "flow repairs", _v1),))

# a journal row of a handled interruption's step: '<path>.int<k>.<i>' (runner.interruptions.INT_PATH)
_INTERRUPTION_PATH = re.compile(r"^(?P<step>.+)\.int(?P<k>\d+)\.(?P<i>\d+)$")


class RepairStore:
    def __init__(self, store: RunnerStore):
        self._exec, self._rows = store._exec, store._rows
        if str(store.path) in (":memory:", "memory"):
            _create(self._exec)
            return
        try:  # the file may be named otherwise in a test; the set is the same
            migrate.migrate(Path(store.path).parent, [dataclasses.replace(MIGRATIONS, db=Path(store.path).name)],
                            backup=False)
        except migrate.MigrationError as e:
            raise ServiceUnavailable(f"cannot open flow repairs: {e}") from None

    # ------------------------------------------------------------ rows

    def get(self, repair_id: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT doc FROM repairs WHERE id=?", (repair_id,))
        return json.loads(rows[0]["doc"]) if rows else None

    def by_key(self, key: str) -> dict[str, Any] | None:
        rows = self._rows("SELECT doc FROM repairs WHERE key=?", (key,))
        return json.loads(rows[0]["doc"]) if rows else None

    def put(self, doc: dict[str, Any]) -> None:
        self._exec("INSERT INTO repairs (id, flow, base, key, state, created_at, updated_at, doc) "
                   "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state, "
                   "updated_at=excluded.updated_at, doc=excluded.doc",
                   (doc["id"], doc["flow"], doc["base"], doc["key"], doc["state"], doc["created_at"],
                    doc["updated_at"], json.dumps(doc, sort_keys=True, default=str)))

    def list(self, *, flow: str | None = None, base: str | None = None, states: tuple[str, ...] = (),
             patched: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        where, args = [], []
        if flow:
            where.append("flow=?")
            args.append(flow)
        if base:
            where.append("base=?")
            args.append(base)
        if states:
            where.append(f"state IN ({','.join('?' * len(states))})")
            args += list(states)
        sql = "SELECT doc FROM repairs" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY updated_at DESC, id LIMIT ?"
        out = [json.loads(r["doc"]) for r in self._rows(sql, [*args, limit])]
        return [d for d in out if patched is None or d.get("patched") == patched]

    # ------------------------------------------------------------ what the numbers read

    def run_counts(self, flow: str | None = None) -> dict[str, int]:
        """flow id -> how many runs it has (every status), for one flow or all."""
        sql, args = "SELECT flow_id, COUNT(*) AS n FROM runs WHERE flow_id IS NOT NULL", []
        if flow:
            sql, args = sql + " AND flow_id=?", [flow]
        return {r["flow_id"]: int(r["n"]) for r in self._rows(sql + " GROUP BY flow_id", args)}

    def step_counts(self, flow: str | None = None) -> dict[str, Counter[str]]:
        """flow id -> {alternates: steps done through an alternate (result.matched > 0), interruptions:
        handlings with a step done}, by the rule of work package 2's runner.interruptions.run_counts (one
        handling is one '<path>.int<k>' of one run, whatever number of its steps the journal holds)."""
        sql = ("SELECT r.flow_id AS flow, s.run_id AS run, s.path AS path, s.result AS result FROM steps s "
               "JOIN runs r ON r.id = s.run_id WHERE r.flow_id IS NOT NULL AND s.status IN ('done', 'skipped') "
               "AND (s.path LIKE '%.int%' OR s.result LIKE '%\"matched\"%')")
        args: list[Any] = []
        if flow:
            sql, args = sql + " AND r.flow_id=?", [flow]
        out: dict[str, Counter[str]] = {}
        handled: set[tuple[str, str, str]] = set()
        for row in self._rows(sql, args):
            c = out.setdefault(row["flow"], Counter())
            m = _INTERRUPTION_PATH.match(row["path"] or "")
            if m:
                if (row["run"], m["step"], m["k"]) not in handled:
                    handled.add((row["run"], m["step"], m["k"]))
                    c["interruptions"] += 1
                continue
            result = _json(row["result"])
            matched = result.get("matched") if isinstance(result, dict) else None
            if isinstance(matched, int) and not isinstance(matched, bool) and matched > 0:
                c["alternates"] += 1
        return out


def _json(text: str | None) -> Any:
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _create(execute: Any) -> None:
    for statement in SCHEMA_V1.split(";"):
        if statement.strip():
            execute(statement)
