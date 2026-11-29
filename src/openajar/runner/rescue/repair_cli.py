"""`openajar flows repairs | repair apply | repair accept | repair reject | stats`, and `openajar connector
repair export`.

The flows commands work on this computer next to the repository, through the connection's MCP
endpoint (openajar.client.call), as `openajar flows pull | diff | push` do: flow_repairs and
flow_repair_get to read, flow_stats for the numbers. `repair apply` writes the repair into the flow
file (openajar.runner.rescue.repair_files), with its recording and a test case `openajar flows
test` runs; the change is then reviewed and pushed like any edit, and the node marks the repair
merged when the pushed flow is exactly the patched one.

`repair accept` and `repair reject` run on the node, as `openajar approvals approve` does: the owner at the
node decides in person, as Accept and Reject in the panel do. `connector repair export` runs on the node, as
the other `openajar connector` commands do.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any

import typer

from openajar.client.call import CallError, NodeOpt, Session, UrlOpt
from openajar.client.errors import ClientError
from openajar.core.errors import InvalidRequest, OpenajarError

repair_app = typer.Typer(no_args_is_help=True, help="One repair: write it into the flow files (apply), or accept or "
                         "reject it as the owner at the node.")
DirArg = Annotated[Path, typer.Argument(help="The flows folder (or the flow's file).")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON.")]


def _fail(message: str, hint: str | None = None) -> typer.Exit:
    typer.secho(f"error: {message}", err=True, fg=typer.colors.RED)
    if hint:
        typer.echo(f"  {hint}", err=True)
    return typer.Exit(1)


def _session(node: str | None, url: str | None) -> Any:
    from openajar.client.call import open_session

    return open_session(node, url)


# ---- repairs --------------------------------------------------------------------------------


def repairs(flow: Annotated[str | None, typer.Option("--flow", help="Only this flow's repairs.")] = None,
            state: Annotated[str | None, typer.Option("--state", help="proven, unproven, failed, accepted, merged "
                                                      "or rejected.")] = None,
            as_json: JsonOpt = False, node: NodeOpt = None, url: UrlOpt = None) -> None:
    """List the repairs rescued runs left on the node, with each change in words.

    A proven repair ended in a verified run. `openajar flows repair apply` writes one into the flow
    files."""
    from openajar.client.call import call_tool

    args = {k: v for k, v in (("flow", flow), ("state", state)) if v}
    try:
        with _session(node, url) as session:
            rows = call_tool(session, "flow_repairs", args).get("repairs") or []
    except (ClientError, InvalidRequest) as e:
        raise _fail(e.message, getattr(e, "hint", None)) from None
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo("No repairs.")
    for r in rows:
        where = f"step {r.get('step')} {r.get('code') or ''}".strip()
        typer.echo(f"{r['id']}  {r['state']:<9} {r['flow']}  ({where}, {r.get('count', 1)} runs)")
        for change in r.get("changes") or []:
            typer.echo(f"    {change}")


# ---- repair apply ---------------------------------------------------------------------------


def _wanted(session: Session, root: Path, repair_id: str | None) -> list[str]:
    """The repairs to apply: the one named, or the newest proven or accepted repair of each flow with a file here
    (the node accepts a proven one on its own by default, rescue_accept, and the file in git still lacks it)."""
    from openajar.client.call import call_tool
    from openajar.runner.rescue.repair_files import flow_file_of

    if repair_id:
        return [repair_id]
    out, seen = [], set()
    rows = [r for state in ("proven", "accepted")
            for r in call_tool(session, "flow_repairs", {"state": state}).get("repairs") or []]
    rows.sort(key=lambda r: str(r.get("updated_at") or ""), reverse=True)
    for row in rows:
        if row["flow"] not in seen and flow_file_of(root, row["flow"]) is not None:
            seen.add(row["flow"])
            out.append(row["id"])
    return out


def _target(session: Session, repair: dict[str, Any], current: Any) -> Any:
    """The patched definition for the file as it is: the repair applied to its base, or moved onto the
    file's newer version (refused with the reason when it does not fit)."""
    from openajar.client.call import call_tool
    from openajar.runner.flows import parse_definition
    from openajar.runner.rescue.patch import apply, rebase
    from openajar.runner.rescue.provenance import mark

    version = current.content_hash()
    if version in (repair["base"], repair["patched"]):  # the file holds the repair's marks too (D7.3)
        return mark(apply(current, repair["ops"]), current, repair["id"]) if version == repair["base"] else current
    base = parse_definition(call_tool(session, "flow_get", {"name": repair["flow"],
                                                            "version": repair["base"]})["definition"])
    moved = rebase({"flow": repair["flow"], "base": repair["base"], "ops": repair["ops"]}, base, current)
    return mark(apply(current, moved.ops), current, repair["id"])


def apply_cmd(directory: DirArg, repair_id: Annotated[str | None, typer.Argument(
        help="The repair (default: the newest proven repair of each flow in the folder).")] = None,
        node: NodeOpt = None, url: UrlOpt = None) -> None:
    """Write a repair into its flow file, with its recording and a test case.

    Only the changed steps of the file differ (comments and layout elsewhere are kept), the pages the
    rescued run saw go next to it as <flow id>.<repair id>.recording.yaml, and <flow id>.test.yaml gets
    a case that fails on the old flow and passes on the patched one. Run `openajar flows test`, review
    the diff, then push."""
    from openajar.client.call import call_tool
    from openajar.runner.flowfiles import load_flow
    from openajar.runner.rescue.repair_files import flow_file_of, write_repair

    done = 0
    try:
        with _session(node, url) as session:
            for rid in _wanted(session, directory, repair_id):
                repair = call_tool(session, "flow_repair_get", {"id": rid, "recording": True})
                path = flow_file_of(directory, repair["flow"])
                if path is None:
                    raise InvalidRequest(f"repair {rid} is for flow {repair['flow']}, which has no file in {directory}"
                                         " (`openajar flows pull` writes it)")
                ff = load_flow(path)
                if ff.definition is None:
                    raise InvalidRequest(f"{path}: " + "; ".join(ff.errors))
                applied = write_repair(path, ff.definition, _target(session, repair, ff.definition), repair)
                done += 1
                typer.echo(applied.diff, nl=False)
                typer.echo(f"{rid}: {path}: {applied.kept}")
                if applied.recording is not None:
                    typer.echo(f"{rid}: wrote {applied.recording}")
                for note in applied.notes:
                    typer.echo(f"{rid}: {note}")
    except (ClientError, InvalidRequest) as e:
        raise _fail(e.message, getattr(e, "hint", None)) from None
    if not done:
        typer.echo("No proven repair for a flow in this folder.")
        return
    typer.echo(f"{done} repairs written. Next: `openajar flows test {directory}`, review the diff, then "
               "`openajar flows push`.")


# ---- stats ----------------------------------------------------------------------------------


def stats(flow: Annotated[str | None, typer.Option("--flow", help="Only this flow.")] = None, as_json: JsonOpt = False,
          node: NodeOpt = None, url: UrlOpt = None) -> None:
    """The numbers: runs, runs with no model, alternates matched, interruptions handled, rescues, rescues
    proven, repairs waiting and what rescues cost, per flow and for the node."""
    from openajar.client.call import call_tool

    try:
        with _session(node, url) as session:
            out = call_tool(session, "flow_stats", {"flow": flow} if flow else {})
    except (ClientError, InvalidRequest) as e:
        raise _fail(e.message, getattr(e, "hint", None)) from None
    if as_json:
        typer.echo(json.dumps(out, indent=2))
        return
    typer.echo(out["line"])
    for fid, n in sorted(out.get("flows", {}).items()):
        typer.echo(f"  {fid}: {n['runs']} runs, {n['runs_no_model']} with no model, {n['rescues']} rescues "
                   f"({n['rescues_proven']} proven), {n['repairs_waiting']} repairs waiting, "
                   f"{n['alternates_matched']} alternates matched, {n['interruptions_handled']} interruptions "
                   f"handled, ${n['rescue_cost_usd']} on rescues")


# ---- after a push ---------------------------------------------------------------------------


def merged_by(session: Session, flow_id: str, version: str | None) -> list[str]:
    """The repairs the node marked merged because `version` is exactly their patched flow."""
    from openajar.client.call import call_tool

    if not version:
        return []
    try:
        rows = call_tool(session, "flow_repairs", {"flow": flow_id, "state": "merged"}).get("repairs") or []
    except CallError:  # a node without repairs
        return []
    return [r["id"] for r in rows if r.get("patched") == version]


# ---- repair accept | reject, on the node -------------------------------------------------------

CLI_OWNER = {"kind": "human", "id": "owner", "owner": "owner", "via": "cli"}  # who decided, as the repair keeps it


def _node_repairs() -> Any:
    from openajar.core.config import home_from_env
    from openajar.core.runtime import Runtime
    from openajar.runner.service import build

    runtime = Runtime()
    build(runtime, home=home_from_env())  # this node's runner database, as `openajar flows save` uses it
    return runtime.require("repairs")


def accept_cmd(repair_id: Annotated[str, typer.Argument(help="The repair (openajar flows repairs).")],
               as_json: JsonOpt = False) -> None:
    """Accept a repair as the owner, in person at the node: its patched flow is saved as a new version.

    Run it where the node runs, as `openajar approvals approve` is: you vouch for the change, as Accept in the
    panel does, so a repair that changes a step that may publish is then reused by later runs of the old
    version. A repair accepted already answers with the version it produced, and nothing is saved again."""
    from openajar.core.models import Principal

    owner = Principal(kind="human", id="owner", owner="owner", grant_id="owner")  # root on the node is the owner
    try:
        out = _node_repairs().accept_in_person(repair_id, owner=owner, by=CLI_OWNER)
    except OpenajarError as e:
        raise _fail(e.message) from None
    if as_json:
        typer.echo(json.dumps(out, indent=2, default=str))
        return
    typer.echo(out.get("message") or f"{out['id']} accepted: {out['flow']} is now version {out['version']}")


def reject_cmd(repair_id: Annotated[str, typer.Argument(help="The repair (openajar flows repairs).")],
               reason: Annotated[str, typer.Option("--reason", help="Why: kept with the repair.")]) -> None:
    """Reject an open repair as the owner, in person at the node, so no run reuses it."""
    svc = _node_repairs()
    try:
        out = svc.reject(repair_id, reason, by=CLI_OWNER, person=True)
    except OpenajarError as e:
        raise _fail(e.message) from None
    typer.echo(f"{out['id']} rejected")


# ---- connector repair export ------------------------------------------------------------------


def export_cmd(repair_id: Annotated[str, typer.Argument(help="The repair of a connector.* flow.")],
               source: Annotated[Path, typer.Argument(exists=True, help="The connector's directory (connector.json).")],
               out: Annotated[Path | None, typer.Option("--out", help="Where to write the patched connector "
                                                        "(a directory; default: the source, for a local connector)."
                                                        )] = None) -> None:
    """Write a connector repair into connector.json, as a local override to install.

    Maps the compiled flow's steps back to the operation's own and bumps the patch version. A catalog
    connector is never changed in place: give --out. What cannot be mapped (an interruption, the
    preflight the compiler adds) is refused and named."""
    from openajar.core.config import home_from_env
    from openajar.core.runtime import Runtime
    from openajar.runner.rescue.connector_export import export_repair
    from openajar.runner.service import build

    runtime = Runtime()
    build(runtime, home=home_from_env())  # this node's runner database, as the other connector commands use it
    svc = runtime.require("repairs")
    try:
        result = export_repair(svc, svc.get(repair_id), source, out)
    except InvalidRequest as e:
        raise _fail(e.message) from None
    typer.echo(f"wrote {result.path}: {result.connector} {result.version}, operation {result.operation} "
               f"(contract {'unchanged' if result.same_contract else 'CHANGED'})")
    typer.echo(f"Install it with `openajar connector install {result.path.parent}`; it is your local override.")


def register(flows_app: typer.Typer) -> None:
    flows_app.command("repairs")(repairs)
    flows_app.command("stats")(stats)
    repair_app.command("apply")(apply_cmd)
    repair_app.command("accept")(accept_cmd)
    repair_app.command("reject")(reject_cmd)
    flows_app.add_typer(repair_app, name="repair")


def register_connector(connector_app: typer.Typer) -> None:
    group = typer.Typer(no_args_is_help=True, help="A connector repair: export it to connector.json.")
    group.command("export")(export_cmd)
    connector_app.add_typer(group, name="repair")
