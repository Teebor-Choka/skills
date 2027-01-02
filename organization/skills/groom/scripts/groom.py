#!/usr/bin/env python3
"""groom: the command-line entry point the agent drives, one short command per dialog step.

    groom.py start --manifest M --workspace W [--write] [--connected-server NAME ...] [--live-tool NAME ...]
    groom.py step                                  (MCP only: continue the tracker reads after a batch ran)
    groom.py cluster ID|N
    groom.py decide ID|N accept|skip|ask-later     groom.py decide ID|N edit --json -   (proposals on stdin)
    groom.py summary [--full]                      groom.py apply --approve HASH
    groom.py decide ID|N dismiss [--item ID ...]   groom.py verdicts [list | withdraw ID]
    groom.py status                                groom.py revert RUN_ID [--groom-author LOGIN]
    groom.py finish [--force-other-session]

`--json` before the command prints JSON instead of text. A refusal exits 1 with one line on stderr, a
usage error 2. The run lives in `<guard state dir>/cli/session.json` between commands, so no command
line names the state directory or a run file (the hook denies those). Only the `gh` transport runs
live (`session.GhExecutor`). An MCP transport (Kaneo) reads in steps: `start` saves the run and prints a batch of
planned calls, the agent runs each with its own MCP tool, the hook stores each reply, and `step` reads those replies
and prints the next batch or finishes the collection; the agent never relays a reply. Output shows
item titles and flag evidence only, with secret-shaped lines withheld and every control, bidi and
zero-width character escaped (`session.display`), text and `--json` alike. The session that ran `start`
owns the run: other sessions are refused. See `references/dialog.md`.
Stdlib plus PyYAML only.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import hmac
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Iterator, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parent))

import changelog  # noqa: E402
import changes  # noqa: E402
import guard  # noqa: E402
import manifest as manifest_mod  # noqa: E402
import nodes  # noqa: E402
import revert  # noqa: E402
import runlock  # noqa: E402
import secretscan  # noqa: E402
import session  # noqa: E402
import tracker_profile  # noqa: E402
import verdicts  # noqa: E402

SCHEMA = "groom-cli/v1"
CLI_DIR = "cli"
SESSION_FILE = "session.json"
MUTEX = ".mutex"  # serializes commands; not the guard's `.lock` or runlock's mutex, which commands take inside
LOCK_WAIT = 30.0  # seconds a command waits for another one to finish
MAX_STDIN = 1024 * 1024
WITHHELD = "<withheld: secret-shaped text>"
NO_RUN = "no active run: start one with `start`"
# session.json carries a digest: an integrity check (a half-written or hand-edited file), not tamper
# protection; code that can run anything can recompute it (adapter-contract.md, Limits).
CORRUPT = ("no active run: the saved run state is inconsistent or was changed outside groom; run `finish`, "
           "then `start`")
ERROR_CAP = 1000  # characters of the one error line
NOT_OWNER = ("groom run {run} belongs to another agent session; only the session that started it drives it "
             "(`finish --force-other-session` ends the run of a session that is gone)")
CUT = ("The summary was cut short: run `summary --full` and show all of it to the human before asking for "
       "approval; apply refuses until then.")
NO_STEP_FLOW = ("the mcp transport is not live for profile {p}: it has no MCP step flow yet (only {steps} reads over "
                "MCP); gh runs live")
MCP_WRITE = ("write mode over MCP is not built: the step protocol covers the tracker reads only, so nothing could be "
             "applied; start a read-only run (no --write)")
COLLECTING = "the tracker reads are not finished: run the calls of the last batch, then `step`"
STATUS_SITE = ("status site: build the atlas IR for this workspace, start the status site with --atlas-ir set to "
               "that file and open #/atlas (lens backlog)")
_KEYS = ("schema", "run", "steps", "warnings", "items", "analysis", "decisions", "decision_seq", "summary",
         "collect", "last_apply", "digest")
OPTIONAL_KEYS = ("mcp",)  # present only while an MCP run is collecting: {batch, calls}


class Refused(Exception):
    """A command refused; the message is the one line the human sees."""


# ---- output ---------------------------------------------------------------------------------------------


def _clean(text: Any) -> str:
    """Printed text: a secret-shaped line withheld, every other line escaped (`session.display`). Split
    on `\\n` only, so a `\\r` or a separator in tracker text shows as an escape, not as a line break."""
    return "\n".join(WITHHELD if secretscan.scan_text(line) else session.display(line, cap=None)
                     for line in str(text).split("\n"))


def _clean_obj(value: Any) -> Any:
    if isinstance(value, str):
        return WITHHELD if secretscan.scan_text(value) else session.display(value, cap=None, multiline=True)
    if isinstance(value, Mapping):
        return {k: _clean_obj(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_obj(v) for v in value]
    return value


def _emit(args: argparse.Namespace, text: str, doc: Mapping[str, Any]) -> None:
    print(json.dumps(_clean_obj(doc), sort_keys=True, indent=1) if args.json else _clean(text))


# ---- state ----------------------------------------------------------------------------------------------


def _cli_dir() -> Path:
    return guard.resolve_state_dir() / CLI_DIR


def _session_path() -> Path:
    return _cli_dir() / SESSION_FILE


def _canon(doc: Any) -> str:
    return json.dumps(doc, sort_keys=True, ensure_ascii=True, separators=(",", ":"))


def _digest(doc: Any) -> str:
    return hashlib.sha256(_canon(doc).encode("ascii")).hexdigest()


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@contextlib.contextmanager
def _serialized() -> Iterator[None]:
    """One groom command at a time per state directory: concurrent ones wait, then refuse."""
    d = _cli_dir()
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(d / MUTEX, "a+") as fh:
        try:
            import fcntl
        except ImportError:  # no flock on this platform: one command at a time is assumed
            yield
            return
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refused("another groom command is running; try again when it is done") from None
                time.sleep(0.05)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _save(state: dict[str, Any]) -> None:
    body = {k: v for k, v in state.items() if k != "digest"}
    doc = dict(body, digest=_digest(body))
    path = _session_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".session-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(_canon(doc))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _load() -> dict[str, Any]:
    path = _session_path()
    if not path.exists():
        raise Refused(NO_RUN)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        raise Refused(CORRUPT) from None
    if (not isinstance(doc, dict) or doc.get("schema") != SCHEMA or set(doc) - set(OPTIONAL_KEYS) != set(_KEYS)
            or not hmac.compare_digest(str(doc.get("digest")), _digest({k: v for k, v in doc.items() if k != "digest"}))):
        raise Refused(CORRUPT)
    return doc


def _decision_in(raw: Mapping[str, Any]) -> dict[str, Any]:
    props = []
    for p in raw["proposals"]:
        prop = changes.Proposal(**dict(p, evidence=tuple(p.get("evidence") or ())))
        if not prop.intact() or (prop.op in changes.REVERT_ONLY and raw["answer"] != "revert"):
            raise Refused(CORRUPT)
        props.append(prop)
    return {"decision_id": raw["decision_id"], "cluster": raw["cluster"], "answer": raw["answer"], "proposals": props,
            "verdicts": list(raw.get("verdicts") or [])}


def _decision_out(d: Mapping[str, Any]) -> dict[str, Any]:
    return {"decision_id": d["decision_id"], "cluster": d["cluster"], "answer": d["answer"],
            "proposals": [p.to_dict() for p in d["proposals"]], "verdicts": list(d.get("verdicts") or [])}


def _run_from(state: Mapping[str, Any]) -> session.Run:
    """The session Run as `start` left it, rebuilt from disk; fails closed on any mismatch."""
    r = state["run"]
    try:
        manifest_path = Path(r["manifest"])
        if _file_digest(manifest_path) != r["manifest_digest"]:
            raise Refused("the manifest changed since `start`; run `finish`, then `start` again")
        manifest = manifest_mod.load_manifest(manifest_path)
        pin = r.get("connector")
        found = session.locate(manifest, pin)
        # a run saved before discovery existed has no pin: it stands only on the built-in connector
        if (_found_doc(found) if found else None) != pin and not (pin is None and (found is None or found.source == "built-in")):
            raise Refused("the connector changed since `start`; run `finish`, then `start` again")
        profile = session.load_profile_of(found, manifest.data["tracker"]["profile"])
        if _digest(profile) != r["profile_digest"]:
            raise Refused("the adapter profile changed since `start`; run `finish`, then `start` again")
        analysis = None  # a run still collecting has no analysis and no snapshot yet
        if not state.get("mcp"):
            analysis = dict(state["analysis"])
            snap_path = Path(r["workspace"]) / session.SNAPSHOT_DIR / "snapshot.json"
            if _file_digest(snap_path) != analysis.pop("snapshot_digest"):
                raise Refused("the published snapshot changed since this run wrote it; run `finish`, then `start` again")
            analysis["snapshot"] = json.loads(snap_path.read_text(encoding="utf-8"))
        run = session.Run(
            mode=r["mode"], run_id=r["run_id"], manifest=manifest, profile=profile, found=found, transport=r["transport"],
            workspace=Path(r["workspace"]), state_dir=None, scope=tuple(r["scope"]), server=r["server"],
            self_check_ok=r["self_check_ok"], now=r["now"], groom_author=r["groom_author"], gh_path=r["gh_path"],
            unsupported_ops=dict(r.get("unsupported_ops") or {}),  # absent in a session an older version saved
            steps=list(state["steps"]), decisions=[_decision_in(d) for d in state["decisions"]],
            warnings=list(state["warnings"]))
    except Refused:
        raise
    except (session.SessionError, tracker_profile.ProfileError) as err:
        raise Refused(_one_line(err)) from None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Refused(CORRUPT) from None
    run.state.update(items=dict(state["items"]), analysis=analysis, decision_seq=state["decision_seq"],
                     collect=state["collect"], session_id=r["session_id"])
    if "unsupported_ops" not in r:
        run.state["floor_unchecked"] = True  # a session an older version saved: see `_floor_check`
    if state["summary"]:
        run.state["summary"] = list(state["summary"]["ids"])
    return run


def _found_doc(found: Any) -> dict[str, Any]:
    """What `start` pinned about the connector: a later `step` finds it again and compares."""
    return {"source": found.source, "path": str(found.path) if found.path else None,
            "connector_sha": found.connector_sha, "profile_sha": found.profile_sha}


def _run_doc(run: session.Run) -> dict[str, Any]:
    return {"mode": run.mode, "run_id": run.run_id, "manifest": str(run.manifest.path.resolve()),
            "manifest_digest": _file_digest(run.manifest.path), "profile_digest": _digest(run.profile),
            "workspace": str(run.workspace.resolve()),
            "transport": run.transport, "server": run.server, "scope": list(run.scope),
            "self_check_ok": run.self_check_ok, "now": run.now, "groom_author": run.groom_author,
            "gh_path": run.gh_path, "session_id": run.state.get("session_id"),
            **({"connector": _found_doc(run.found)} if run.found else {}),
            "state_dir": str(guard.resolve_state_dir().resolve()),
            **({} if run.state.get("floor_unchecked") else {"unsupported_ops": dict(run.unsupported_ops)})}


def _collecting_state(run: session.Run, mcp: Mapping[str, Any]) -> dict:
    """The saved state of an MCP run whose tracker reads are not finished: no analysis, no snapshot, no decisions."""
    return {"schema": SCHEMA, "run": _run_doc(run), "steps": list(run.steps),
            "warnings": list(dict.fromkeys(run.warnings)), "items": {}, "analysis": None, "decisions": [],
            "decision_seq": 0, "summary": None, "collect": None, "last_apply": None, "mcp": dict(mcp)}


def _state_of(run: session.Run, *, summary: Mapping[str, Any] | None, last_apply: Any, snapshot_path: Path) -> dict:
    analysis = {k: v for k, v in run.state["analysis"].items() if k != "snapshot"}
    analysis["snapshot_digest"] = _file_digest(snapshot_path)
    return {
        "schema": SCHEMA,
        "run": _run_doc(run),
        "steps": list(run.steps), "warnings": list(dict.fromkeys(run.warnings)),
        "items": run.state["items"], "analysis": analysis,
        "decisions": [_decision_out(d) for d in run.decisions],
        "decision_seq": run.state.get("decision_seq", 0), "summary": dict(summary) if summary else None,
        "collect": run.state.get("collect"), "last_apply": last_apply,
    }


def _snapshot_path(run: session.Run) -> Path:
    return (run.workspace / session.SNAPSHOT_DIR / "snapshot.json").resolve()


def _persist(run: session.Run, state: Mapping[str, Any], **changed: Any) -> None:
    keep = {"summary": state["summary"], "last_apply": state["last_apply"]}
    keep.update(changed)
    _save(_state_of(run, snapshot_path=_snapshot_path(run), **keep))


# ---- helpers --------------------------------------------------------------------------------------------


def _session_id() -> str | None:
    return os.environ.get("CLAUDE_CODE_SESSION_ID") or None


def _check_owner(run_id: Any, owner: Any) -> None:
    """The session that started the run drives it; a run started without a session id has no owner."""
    if owner and _session_id() != owner:
        raise Refused(NOT_OWNER.format(run=run_id))


def _check_state_dir(r: Mapping[str, Any]) -> None:
    """The run was started under one guard state directory, the one the hook reads. A different one (an environment
    override the hook does not share) would let a store the hook never bound stand in for its replies."""
    here = str(guard.resolve_state_dir().resolve())
    if r.get("state_dir") not in (None, here):
        raise Refused("this run started under another guard state directory than the one in use now "
                      "(GROOM_STATE_DIR or XDG_STATE_HOME changed); run `finish` there, then `start` again")


def _open() -> tuple[dict[str, Any], session.Run]:
    """The saved state and its run, for the session that owns it."""
    state = _load()
    r = state["run"]
    _check_owner(r.get("run_id"), r.get("session_id"))
    _check_state_dir(r)
    if state.get("mcp"):
        raise Refused(COLLECTING)
    return state, _run_from(state)


def _floor_check(run: session.Run) -> None:
    """A session saved before the gh version check existed has no `unsupported_ops` key (`_run_from` marks the run
    `floor_unchecked`, and `_state_of` keeps the key absent until it is answered, whatever command saves the state in
    between): ask `gh --version` now, before the first command that can send a parent op, and keep the answer. An
    explicit empty list means the check ran at `start` and passed: it is not asked again."""
    if not run.state.pop("floor_unchecked", False) or run.transport != "gh":
        return
    found = tracker_profile.floor_unsupported(run.profile, "gh", session.gh_version_text(run.gh_path))
    run.unsupported_ops.update(found)
    run.warnings.extend(dict.fromkeys(found.values()))


def _keep_lock(run: session.Run) -> None:
    """Write mode: refresh the run lock while it is fresh; a lapsed lock refuses (INV-7)."""
    if run.mode != "write":
        return
    try:
        runlock.refresh(run.project, run.run_id)
    except runlock.RunLockError:
        raise Refused("the run lock lapsed (no command for 30 minutes, or another run took it); run `finish`, "
                      "then `start --write` again") from None


def _clusters(run: session.Run) -> list[dict[str, Any]]:
    return list(run.state["analysis"]["clusters"]["clusters"])


def _find_cluster(run: session.Run, ref: str) -> dict[str, Any]:
    clusters = _clusters(run)
    if ref.isdigit() and 1 <= int(ref) <= len(clusters):
        return clusters[int(ref) - 1]
    for c in clusters:
        if c["id"] == ref:
            return c
    raise Refused(f"no cluster {nodes.label(ref)} in this run; `status` lists them")


def _cluster_rows(run: session.Run) -> list[dict[str, Any]]:
    return [{"n": n, "id": c["id"], "type": c["type"], "title": session._safe(c.get("title") or c["id"]),
             "items": [i["id"] for i in c.get("items", [])], "proposals": len(c.get("proposals", []))}
            for n, c in enumerate(_clusters(run), start=1)]


def _cluster_lines(rows: list[dict[str, Any]]) -> list[str]:
    return [f"  {r['n']:>3}  {r['id']}  {r['title']} ({len(r['items'])} item(s), {r['proposals']} proposal(s))"
            for r in rows] or ["  none"]


def _pending(run: session.Run) -> int:
    return sum(len(d["proposals"]) for d in run.decisions)


def _rebuild(run: session.Run, execute: Any) -> Path:
    analysis = session.analyze(run, session.collect(run, execute))
    return session.publish(run, analysis["snapshot"]).resolve()


def _counts(run: session.Run) -> dict[str, Any]:
    analysis = run.state["analysis"]
    collect = run.state.get("collect") or {}
    return {"items": len(run.state["items"]), "pages": collect.get("pages"), "truncated": collect.get("truncated"),
            "flagged": sum(1 for v in analysis["flags"].values() if v), "closed": len(analysis["closed"]),
            "deferred": len(analysis["deferred_ids"]), "clusters": len(_clusters(run)),
            "dismissed": len(set(analysis.get("verdicts", {}).get("dismissed", ()))
                             | set(analysis.get("verdicts", {}).get("stale_reset", ()))),
            "verdicts": session.verdict_count(run)}


def _tally(outcomes: list[Mapping[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for o in outcomes:
        counts[o["status"]] = counts.get(o["status"], 0) + 1
    return counts


def _one_line(err: BaseException) -> str:
    return " ".join(str(err).split())


def _warnings(run: session.Run) -> list[str]:
    return [session._safe(w) for w in dict.fromkeys(run.warnings)]


# ---- commands -------------------------------------------------------------------------------------------


def cmd_start(args: argparse.Namespace) -> None:
    if _session_path().exists():
        try:
            held = _load()["run"]["run_id"]
        except Refused:
            raise Refused("a saved groom run state is unreadable; run `finish` to clear it, then `start`") from None
        raise Refused(f"groom run {held} is still active; run `finish` first")
    mode = "write" if args.write else "read-only"
    if args.write and args.skip_self_check:
        raise Refused("the self-check can be skipped in read-only mode only; write mode refuses without it")
    if args.now is not None:
        try:
            nodes.parse_timestamp(args.now)
        except ValueError as err:
            raise Refused(f"--now {err}") from None
    try:
        manifest = manifest_mod.load_manifest(args.manifest)
        tracker = manifest.data["tracker"]
        found = session.locate(manifest)
        profile = session.load_profile_of(found, tracker["profile"])
    except (manifest_mod.ManifestError, tracker_profile.ProfileError, session.SessionError) as err:
        raise Refused(_one_line(err)) from None
    gh_path, ready = None, False
    if "gh" in tracker["transports"]:
        try:
            gh_path = session.resolve_gh(refuse_under=(Path(args.workspace), Path(args.manifest).resolve().parent))
        except session.SessionError as err:
            if err.rule != "gh-missing":
                raise Refused(_one_line(err)) from None
        ready = gh_path is not None and session.gh_ready(exe=gh_path)
    try:
        transport = tracker_profile.pick_transport(profile, server=tracker.get("server"),
                                                   connected_servers=args.connected_server, gh_ready=ready,
                                                   order=tracker["transports"])
    except tracker_profile.ProfileError as err:
        raise Refused(_one_line(err)) from None
    if transport == "mcp":
        if found is None:
            raise Refused(NO_STEP_FLOW.format(p=tracker["profile"], steps=", ".join(session.STEP_PROFILES)))
        if args.write:
            raise Refused(MCP_WRITE)
    # the tool self-check needs the server's live tool names: gh has none to check, an MCP run may give them
    live_tools = None if args.skip_self_check else list(args.live_tool) if transport == "mcp" and args.live_tool \
        else None if transport == "mcp" else []
    try:
        run = session.prepare_run(args.manifest, mode=mode, workspace=args.workspace, found=found,
                                  connected_servers=args.connected_server, gh_ready_fn=lambda: ready,
                                  live_tools=live_tools,
                                  session_id=_session_id(), now=args.now, groom_author=args.groom_author,
                                  gh_path=gh_path)
    except (session.SessionError, manifest_mod.ManifestError, tracker_profile.ProfileError) as err:
        raise Refused(_one_line(err)) from None
    run.state["session_id"] = _session_id()
    try:
        if transport == "mcp":
            _plan_next(args, run, {})
            return
        path = _rebuild(run, session.GhExecutor(run))
        _save(_state_of(run, summary=None, last_apply=None, snapshot_path=path))
    except BaseException as err:
        session.finish(run)  # no half-started write run: the lock and the guard marker go
        if isinstance(err, (session.SessionError, nodes.NodeError, guard.GuardError, OSError)):
            raise Refused(_one_line(err)) from None
        raise
    _started(args, run, path)


def _started(args: argparse.Namespace, run: session.Run, path: Path) -> None:
    """The report that ends the tracker reads: `start` on gh, the last `step` on MCP."""
    counts = _counts(run)
    rows = _cluster_rows(run)
    warnings = _warnings(run)
    lines = [f"groom run {run.run_id} started: mode {run.mode}, transport {run.transport}, scope {run.project}",
             f"items: {counts['items']} read in {counts['pages']} page(s)"
             + (" (budget reached: part of the scope only)" if counts["truncated"] else "")
             + f"; {counts['flagged']} flagged, {counts['closed']} closed, {counts['deferred']} deferred",
             f"clusters ({len(rows)}):", *_cluster_lines(rows), f"snapshot: {path}", STATUS_SITE]
    lines += [f"warning: {w}" for w in warnings]
    lines.append("next: `cluster 1`, one cluster at a time" if rows else "next: nothing to decide; `finish`")
    _emit(args, "\n".join(lines), {"status": "done", "run_id": run.run_id, "mode": run.mode, "transport": run.transport,
                                   "scope": list(run.scope), "counts": counts, "clusters": rows,
                                   "snapshot": str(path), "status_site": STATUS_SITE, "warnings": warnings})


def _plan_next(args: argparse.Namespace, run: session.Run, replies: Mapping[str, Any]) -> None:
    """MCP: plan the next batch of tracker reads from the stored replies (`step_collect`), open it for the hook and
    save the run, or, when nothing more is needed, analyze and publish as `start` does on gh."""
    try:
        out = session.step_collect(run, replies)
        if "items" in out:
            guard.close_batch(run.run_id)
            path = session.publish(run, session.analyze(run, out["items"])["snapshot"]).resolve()
            _save(_state_of(run, summary=None, last_apply=None, snapshot_path=path))
            _started(args, run, path)
            return
        entries = guard.open_batch(run.run_id, [{"tool": c["tool"], "args": c["args"]} for c in out["needs"]])
    except (session.SessionError, nodes.NodeError, guard.GuardError, OSError) as err:
        if not replies:  # a `start` that cannot plan its first batch leaves no run behind
            session.finish(run)
        raise Refused(_one_line(err)) from None
    batch = int(entries[0]["id"].split("c")[0][1:])
    _save(_collecting_state(run, {"batch": batch, "calls": len(entries)}))
    lines = [run.found.report(), f"groom run {run.run_id}: reading the tracker (mode {run.mode}, transport {run.transport}), "
             f"batch {batch}, {len(entries)} call(s) to run",
             "Run each call below with your own MCP tool, exactly as written and nothing else, then run `step`. "
             "The hook stores each reply; never copy or edit one. While this run is live the hook denies every `gh` "
             "command and any other call on this server; `finish` ends the run and is never blocked."]
    lines += [f"  {e['id']}  {e['tool']}  {json.dumps(e['args'], sort_keys=True)}" for e in entries]
    lines += [f"warning: {w}" for w in _warnings(run)]
    _emit(args, "\n".join(lines), {"status": "needs-calls", "run_id": run.run_id, "mode": run.mode,
                                   "transport": run.transport, "batch": batch, "calls": entries,
                                   "connector": run.found.report(), "warnings": _warnings(run)})


def cmd_step(args: argparse.Namespace) -> None:
    """MCP only: read the replies the hook stored for the open batch and plan the next one, or finish the reads."""
    state = _load()
    r = state["run"]
    _check_owner(r.get("run_id"), r.get("session_id"))
    _check_state_dir(r)
    if not state.get("mcp"):
        raise Refused("no tracker reads in progress: `step` continues a `start` on an MCP transport")
    run = _run_from(state)
    try:
        live = guard.load_active_run()
        batch = guard.load_batch(run.run_id)
        replies = guard.load_replies(run.run_id)
    except guard.GuardError as err:
        raise Refused(_one_line(err)) from None
    if not live or live.get("run_id") != run.run_id or not batch:
        raise Refused("the guard run or the open batch of this collection is gone; run `finish`, then `start` again")
    entries = batch["entries"]
    missing = [e for e in entries if e["id"] not in replies]
    if missing:
        raise Refused(f"{len(missing)} planned call(s) have no stored reply: "
                      + ", ".join(f"{e['id']} {e['tool']} {json.dumps(e['args'], sort_keys=True)}" for e in missing)
                      + "; run exactly those calls with your own MCP tools, then `step` again")
    bad = session.unusable_replies(run, entries, replies)
    if bad:
        raise Refused("unusable reply stored for " + ", ".join(
            f"{b['id']} {b['tool']} ({b['kind']}: {b.get('reason')})" for b in bad)
            + "; that call cannot be run again in this run: `finish`, fix the cause, then `start`")
    _plan_next(args, run, replies)


def cmd_cluster(args: argparse.Namespace) -> None:
    state, run = _open()
    _keep_lock(run)
    cluster = _find_cluster(run, args.id)
    text = session.present(run, cluster)
    _persist(run, state)
    _emit(args, text, {"cluster": cluster["id"], "text": text})


def _edit_payload(args: argparse.Namespace) -> tuple[str, list[dict[str, Any]]]:
    if args.payload != "-":
        raise Refused("edit reads its proposals from stdin: `decide ID edit --json -`")
    raw = sys.stdin.read(MAX_STDIN + 1)
    if len(raw) > MAX_STDIN:
        raise Refused("the edit payload is over 1 MiB")
    try:
        doc = json.loads(raw)
    except ValueError:
        raise Refused("the edit payload is not JSON: a list of {op, item, field, after}") from None
    if not isinstance(doc, list) or not all(isinstance(p, dict) for p in doc):
        raise Refused("the edit payload is a JSON list of {op, item, field, after}")
    return session.edit(doc)


def _resolve_items(cluster: Mapping[str, Any], refs: list[str]) -> list[str]:
    """`--item` values as ids of the cluster: a full node id, or a bare key (`24` or `#24`)."""
    ids = [i["id"] for i in cluster.get("items", [])]
    out: list[str] = []
    for ref in refs:
        hits = [i for i in ids if i == ref] or [i for i in ids if i.rsplit("/", 1)[-1] == ref.lstrip("#")]
        if len(hits) != 1:
            raise Refused(f"item {nodes.label(ref)} is not in cluster {cluster['id']}" if not hits
                          else f"item {nodes.label(ref)} names more than one item of cluster {cluster['id']}; "
                               "use the full id")
        out.append(hits[0])
    return list(dict.fromkeys(out))


def cmd_decide(args: argparse.Namespace) -> None:
    state, run = _open()
    _keep_lock(run)
    cluster = _find_cluster(run, args.id)
    if args.answer != "edit" and args.payload is not None:
        raise Refused("--json - goes with edit only")
    if args.item and args.answer != "dismiss":
        raise Refused("--item goes with dismiss only")
    if args.answer == "edit":
        answer = _edit_payload(args)
    elif args.answer == "dismiss":
        answer = session.dismiss(_resolve_items(cluster, args.item) if args.item else None)
    else:
        answer = args.answer
    try:
        decision = session.decide(run, cluster, answer)
    except (session.SessionError, verdicts.VerdictError, ValueError, KeyError, TypeError, AttributeError) as err:
        raise Refused(_one_line(err) or "the edit is malformed") from None
    _persist(run, state)
    props = decision["proposals"]
    if decision["answer"] == "dismiss":
        n = len(decision["verdicts"])
        text = (f"decision {decision['decision_id']}: dismiss on cluster {cluster['id']}, {n} verdict(s) kept locally, "
                "nothing written to the tracker")
        _emit(args, text, {"decision_id": decision["decision_id"], "cluster": cluster["id"], "answer": "dismiss",
                           "proposals": [], "verdicts": list(decision["verdicts"])})
        return
    tiers = {t: sum(1 for p in props if p.tier == t) for t in changes.TIERS}
    text = (f"decision {decision['decision_id']}: {decision['answer']} on cluster {cluster['id']}, "
            f"{len(props)} proposal(s) ({', '.join(f'{n} {t}' for t, n in tiers.items())})")
    _emit(args, text, {"decision_id": decision["decision_id"], "cluster": cluster["id"], "answer": decision["answer"],
                       "proposals": [{"id": p.id, "item": p.item, "op": p.op, "field": p.field, "tier": p.tier}
                                     for p in props]})


def cmd_summary(args: argparse.Namespace) -> None:
    state, run = _open()
    _keep_lock(run)
    session.approval_summary(run, run.decisions)  # the step and the ids apply_decisions checks
    text, facts = session.render_summary(run, run.decisions, full=args.full)
    digest = session.approval_hash(run, run.decisions)
    complete = args.full or not facts["truncated"]
    _persist(run, state, summary={"ids": list(run.state["summary"]), "hash": digest,
                                  "truncated": facts["truncated"], "full_shown": bool(args.full)})
    # the hash comes only after the whole text: the human approves what was shown, all of it
    lines = [text]
    if complete:
        lines.append(f"Approval hash: {digest}")
        if run.mode == "write":
            lines.append(f"Apply exactly this batch, once the human approved it: apply --approve {digest}")
    else:
        lines.append(CUT)
    _emit(args, "\n".join(lines), {"text": text, "hash": digest if complete else None, "mode": run.mode,
                                   "proposals": facts["approvable"], "refused": facts["refused"],
                                   "hidden": facts["hidden"], "truncated": facts["truncated"],
                                   "full": bool(args.full)})


def cmd_apply(args: argparse.Namespace) -> None:
    state, run = _open()
    if run.transport != "gh":
        raise Refused(MCP_WRITE)
    if run.mode != "write":
        raise Refused("read-only run: nothing is written; start a write run (`start --write`) to apply")
    shown = state["summary"]
    if not shown:
        raise Refused("show the summary first; apply takes the hash it prints")
    if shown.get("truncated") and not shown.get("full_shown"):
        raise Refused("the summary shown was cut short; run `summary --full`, show all of it to the human, "
                      "then apply its hash")
    current = session.approval_hash(run, run.decisions)
    if not hmac.compare_digest(str(shown["hash"]), current):
        raise Refused("the batch changed since the summary was shown; run `summary` again and approve the new hash")
    if not hmac.compare_digest(str(args.approve), current):
        raise Refused("the approval hash does not match the summary shown; nothing applied")
    _keep_lock(run)
    _floor_check(run)
    execute = session.GhExecutor(run)
    try:
        result = session.apply_decisions(run, run.decisions, execute)
    except session.SessionError as err:
        raise Refused(_one_line(err)) from None
    outcomes = [{k: o.get(k) for k in ("id", "item", "op", "tier", "status", "rule")} for o in result.outcomes]
    counts = _tally(outcomes)
    tally = ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "nothing to do"
    run.decisions.clear()  # applied or reported: a rerun proposes again only what is still missing (INV-14)
    run.state.pop("summary", None)
    _persist(run, state, summary=None, last_apply=counts)
    lines = [f"applied the approved batch: {tally}"]
    lines += [f"  {o['item']} {o['op']} ({o['tier']}): {o['status']}" + (f" [{o['rule']}]" if o["rule"] else "")
              for o in outcomes]
    try:
        path = _rebuild(run, execute)
    except (session.SessionError, nodes.NodeError) as err:
        raise Refused(f"applied ({tally}), but the rebuild failed: {_one_line(err)}; `status` shows the run") from None
    _save(_state_of(run, summary=None, last_apply=counts, snapshot_path=path))
    rows = _cluster_rows(run)
    lines += [f"rebuilt and published: {path}", f"clusters ({len(rows)}):", *_cluster_lines(rows)]
    _emit(args, "\n".join(lines), {"outcomes": outcomes, "counts": counts, "clusters": rows, "snapshot": str(path)})


def cmd_status(args: argparse.Namespace) -> None:
    state, run = _open()
    shown = state["summary"]
    current = session.approval_hash(run, run.decisions)
    fresh = runlock.is_fresh(run.project, run.run_id) if run.mode == "write" else None
    rows = _cluster_rows(run)
    # no hash here: `summary` prints it after the text the human approves
    doc = {"run_id": run.run_id, "mode": run.mode, "transport": run.transport, "scope": list(run.scope),
           "counts": _counts(run), "clusters": rows, "decisions": len(run.decisions), "pending": _pending(run),
           "summary_shown": bool(shown), "summary_current": bool(shown) and shown["hash"] == current,
           "lock_fresh": fresh, "last_apply": state["last_apply"], "snapshot": str(_snapshot_path(run)),
           "warnings": [session._safe(w) for w in state["warnings"]]}
    lines = [f"groom run {run.run_id}: mode {run.mode}, transport {run.transport}, scope {run.project}",
             f"decisions: {doc['decisions']}, pending proposal(s): {doc['pending']}",
             "summary: " + ("not shown" if not shown else "shown"
                            + ("" if doc["summary_current"] else " (stale: the batch changed; show it again)"))]
    if run.mode == "write":
        lines.append(f"run lock: {'fresh' if fresh else 'lapsed; finish and start again'}")
    if state["last_apply"]:
        lines.append("last apply: " + ", ".join(f"{n} {s}" for s, n in sorted(state["last_apply"].items())))
    lines += [f"clusters ({len(rows)}):", *_cluster_lines(rows), f"snapshot: {doc['snapshot']}"]
    _emit(args, "\n".join(lines), doc)


def cmd_revert(args: argparse.Namespace) -> None:
    state, run = _open()
    if run.transport != "gh":
        raise Refused("revert over MCP is not built: it reads and writes through gh only")
    _keep_lock(run)
    _floor_check(run)
    if len(run.scope) != 1:
        raise Refused("revert takes a run with one scope entry; item keys mean nothing across repos")
    try:
        has_log = changelog.log_path(args.run_id).exists()
    except changelog.ChangeLogError:
        raise Refused("revert refused: that is not a run id") from None
    author = args.groom_author or run.groom_author
    label = None
    if author:
        # an override names whose comment blocks are trusted: in a write run only the token's own login
        try:
            login = session.GhExecutor(run).whoami()
        except session.SessionError as err:
            if run.mode == "write":
                raise Refused(f"revert refused: the token's login is unknown ({err}), so --groom-author "
                              "cannot be checked") from None
            login = None
        if run.mode == "write" and author.casefold() != login.casefold():
            raise Refused(f"revert refused: groom author {session._safe(author)} is not the token's login {login}; "
                          "a write run trusts only blocks the token's own login wrote")
        if run.mode == "write":
            author = login  # the login as the tracker spells it
        else:
            label = f"blocks trusted from author {session._safe(author)} (token login {login or 'unknown'})"
    elif not has_log:
        try:
            author = session.GhExecutor(run).whoami()
        except session.SessionError as err:
            raise Refused(f"revert refused: the local log is gone and the groom login is unknown ({err}); "
                          "pass --groom-author") from None
    scope = run.scope[0]
    items = {i["id"]: i for i in run.state["items"].values() if i["scope"] == scope}
    try:
        plan = revert.plan_revert(args.run_id, items, revert_run_id=run.run_id,
                                  author_ids={author} if author else None, scope=scope,
                                  label_events=session.label_events_reader(run, session.GhExecutor(run)))
    except revert.RevertError as err:
        raise Refused(_one_line(err)) from None
    unread = [k for k in revert.changed_items(args.run_id) if k not in items]
    manual = [dict(m) for m in plan.manual] + [
        {"item": k, "op": None, "field": None, "proposal": None,
         "reason": "not read in this run (closed or past the budget)"} for k in unread]
    run.state["decision_seq"] = run.state.get("decision_seq", 0) + 1
    decision = {"decision_id": f"{run.run_id}-d{run.state['decision_seq']}", "cluster": f"revert:{args.run_id}",
                "answer": "revert", "proposals": list(plan.proposals)}
    run.decisions[:] = [d for d in run.decisions if d["cluster"] != decision["cluster"]] + [decision]
    run.steps.append("revert")
    _persist(run, state)
    lines = [f"revert of run {args.run_id} planned as decision {decision['decision_id']}: "
             f"{len(plan.proposals)} proposal(s); `summary`, then `apply --approve HASH`"
             + ("" if run.mode == "write" else " in a write run")]
    if label:
        lines.append(label)
    safe = session._safe
    lines += [f"  {safe(p.item)} {safe(p.op)} {safe(p.field)} ({p.tier})" for p in plan.proposals]
    lines.append(f"by hand ({len(manual)}):" if manual else "by hand: nothing")
    lines += [f"  {safe(m['item'])} {safe(m['op'] or '-')} {safe(m['field'] or '-')}: {safe(m['reason'])}"
              for m in manual]
    lines += [f"note: {safe(n)}" for n in plan.notes]
    _emit(args, "\n".join(lines), {
        "run_id": args.run_id, "decision_id": decision["decision_id"],
        "proposals": [{"id": p.id, "item": p.item, "op": p.op, "field": p.field, "tier": p.tier}
                      for p in plan.proposals],
        "manual": [{k: m.get(k) for k in ("item", "op", "field", "reason")} for m in manual],
        "notes": [session._safe(n) for n in plan.notes], "trusted_author": label})


def _verdict_dir(args: argparse.Namespace) -> Path:
    if args.workspace:
        return Path(args.workspace) / session.SNAPSHOT_DIR
    try:
        return Path(_load()["run"]["workspace"]) / session.SNAPSHOT_DIR
    except (Refused, KeyError, TypeError):
        return Path(".") / session.SNAPSHOT_DIR


def _verdict_statuses(base: Path) -> dict[str, str]:
    """verdict id -> status, judged against the items a held run of this workspace read. With no such run
    nothing can be judged without reading the tracker, so the caller shows `unchecked`."""
    try:
        run = _run_from(_load())
    except Refused:
        return {}
    if (run.workspace / session.SNAPSHOT_DIR).resolve() != base.resolve():
        return {}
    return session.verdict_statuses(run)


def cmd_verdicts(args: argparse.Namespace) -> None:
    """List the verdicts kept for the workspace, or withdraw one. Local only: no tracker call, no run needed.
    Each row shows its status: active, lifted (the item or its finding changed), expired (a stale verdict past
    `stale_days`), absent (the item is not in the run), or unchecked (no run of this workspace is held, so
    nothing was compared). A withdrawal takes effect at the next `start`."""
    base = _verdict_dir(args)
    if args.action == "withdraw":
        if not args.id:
            raise Refused("withdraw needs a verdict id: `verdicts withdraw ID`")
        try:
            done = verdicts.withdraw(base, [args.id], run=f"cli-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}",
                                     at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime()))
        except verdicts.VerdictError as err:
            raise Refused(_one_line(err)) from None
        _emit(args, f"withdrew {len(done)} verdict(s); takes effect at the next `start`", {"withdrawn": done})
        return
    if args.id:
        raise Refused("list takes no id")
    store = verdicts.load(base)
    statuses = _verdict_statuses(base)
    rows = [dict({k: r.get(k) for k in ("id", "item", "kind", "cluster", "at", "run", "flags")},
                 status=statuses.get(r["id"], "unchecked")) for r in store.active()]
    lines = [f"verdicts ({len(rows)}), kept in the workspace, never written to the tracker:"]
    lines += [f"  {r['id']}  {r['status']}  {r['kind']}  {r['cluster']}  {r['item']}  {r['at']}  run {r['run']}"
              for r in rows]
    if not rows:
        lines.append("  none")
    lines += [f"warning: {w}" for w in store.warnings]
    _emit(args, "\n".join(lines), {"verdicts": rows, "warnings": list(store.warnings)})


def cmd_finish(args: argparse.Namespace) -> None:
    """Release the lock and finish the guard run. With missing or unreadable state, a live guard run is
    finished too: ending a run only takes write access away. Another session's run is refused unless
    `--force-other-session` (a session that is gone); that warns and does nothing more than a finish."""
    try:
        r = _load()["run"]
        run_id, mode, project, owner = r["run_id"], r["mode"], ",".join(r["scope"]), r.get("session_id")
    except (Refused, KeyError, TypeError):
        run_id = mode = project = owner = None
    if run_id is None:  # no usable session file: the guard's own marker names the run, even a broken or expired one
        pointer = guard.marker_pointer()
        if pointer:
            run_id, owner = pointer["run_id"], pointer.get("session_id")
            scope = guard.run_scope(run_id)
            project = ",".join(scope) if scope else None
    warning = None
    if owner and _session_id() != owner:
        if not args.force_other_session:
            raise Refused(NOT_OWNER.format(run=run_id))
        warning = (f"warning: groom run {run_id} belongs to another agent session; finishing it anyway "
                   "(--force-other-session): its lock is released and its guard run ends")
    if run_id:
        if project:
            with contextlib.suppress(runlock.RunLockError):
                runlock.release(project, run_id)  # a read-only run holds no lock: this is then a no-op
        guard.end_run(run_id)
    _session_path().unlink(missing_ok=True)
    text = f"finished groom run {run_id}" if run_id else "no active run; nothing to finish"
    if warning:
        print(f"groom: {_clean(warning)}", file=sys.stderr)
    _emit(args, text, {"finished": run_id, "warning": warning})


# ---- entry point ----------------------------------------------------------------------------------------


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # one line, exit 2
        self.exit(2, f"groom: {message}\n")


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="groom.py", description="Drive a groom run one dialog step at a time.")
    p.add_argument("--json", action="store_true", help="print JSON instead of text")
    sub = p.add_subparsers(dest="command", required=True, parser_class=_Parser)
    s = sub.add_parser("start", help="load the manifest, collect, analyze, publish the snapshot")
    s.add_argument("--manifest", required=True)
    s.add_argument("--workspace", required=True)
    s.add_argument("--write", action="store_true", help="write mode (only when the human asked for it)")
    s.add_argument("--connected-server", action="append", default=[], metavar="NAME",
                   help="an MCP server connected in this session (repeat); none means gh")
    s.add_argument("--live-tool", action="append", default=[], metavar="NAME",
                   help="an MCP tool the connected server has (repeat): the tool self-check write mode needs")
    s.add_argument("--skip-self-check", action="store_true", help="read-only only")
    s.add_argument("--groom-author", default=None, metavar="LOGIN", help="the login groom comments as")
    s.add_argument("--now", default=None, metavar="ISO8601", help="the clock for the quality checks")
    sub.add_parser("step", help="MCP: read the stored replies and plan the next batch of tracker reads, or finish them")
    c = sub.add_parser("cluster", help="show one cluster")
    c.add_argument("id", help="cluster number (from start or status) or id")
    d = sub.add_parser("decide", help="record the human's answer on one cluster")
    d.add_argument("id")
    d.add_argument("answer", choices=("accept", "skip", "ask-later", "edit", "dismiss"))
    d.add_argument("--item", nargs="+", action="extend", default=None, metavar="ID",
                   help="dismiss: only these items of the cluster (a node id or a key such as 24 or #24)")
    d.add_argument("--json", dest="payload", default=None, metavar="-", help="edit: the proposals as JSON on stdin")
    sm = sub.add_parser("summary", help="the approval summary and its hash")
    sm.add_argument("--full", action="store_true", help="show every change uncut (needed when the summary is cut)")
    a = sub.add_parser("apply", help="apply exactly the batch the summary showed")
    a.add_argument("--approve", required=True, metavar="HASH")
    sub.add_parser("status", help="where the run stands")
    r = sub.add_parser("revert", help="plan the revert of an earlier run as a decision")
    r.add_argument("run_id")
    r.add_argument("--groom-author", default=None, metavar="LOGIN")
    v = sub.add_parser("verdicts", help="list the local verdicts, or withdraw one")
    v.add_argument("action", nargs="?", choices=("list", "withdraw"), default="list")
    v.add_argument("id", nargs="?", default=None)
    v.add_argument("--workspace", default=None, help="default: the active run's workspace, else the current directory")
    f = sub.add_parser("finish", help="release the lock and end the run")
    f.add_argument("--force-other-session", action="store_true",
                   help="finish a run another (gone) agent session started; warns")
    return p


COMMANDS = {"start": cmd_start, "step": cmd_step, "cluster": cmd_cluster, "decide": cmd_decide, "summary": cmd_summary,
            "apply": cmd_apply, "status": cmd_status, "revert": cmd_revert, "verdicts": cmd_verdicts,
            "finish": cmd_finish}


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        with _serialized():
            COMMANDS[args.command](args)
    except Refused as err:
        print(f"groom: {session.display(_clean(_one_line(err)), cap=ERROR_CAP)}", file=sys.stderr)
        return 1
    except Exception as err:  # noqa: BLE001 - one line, no traceback: messages never quote item text
        print(f"groom: failed ({type(err).__name__}): {session.display(_clean(_one_line(err)), cap=ERROR_CAP)}",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
