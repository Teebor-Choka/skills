#!/usr/bin/env python3
"""OWS Workflow Adapter for Atlas (Phase 4a).

Projects Serverless Workflow DSL 1.1.0 documents carrying `metadata.org` governance into Canonical
Atlas Graph IR v1:
- L0 workflow container nodes (`ows:<workflow>`)
- L1..L3 nested container (`do`/`for`/`fork`/`try`) and leaf task nodes (`ows:<workflow>/<path>`)
- Non-skippable floors, buckets (`create`/`rule`/`pick`/`irreversible`), `pick` thresholds, calls,
  and escalations (`raise -> to`)
- Workflow diff overlay against a git baseline (highlighting added/removed/modified tasks and
  flagging modified floors or pick thresholds as T3 risk)
- Optional read-only live ledger overlay (never reads `ledger.key` or signing keys)
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import adapter_protocol as ap  # noqa: E402
import atlas_ir  # noqa: E402

WORKFLOW_GLOBS = (".agents/workflows", "workflows")
VALID_EXTS = {".yaml", ".yml", ".json"}
CONTAINER_KEYS = ("do", "for", "fork", "try")
MAX_WORKFLOW_BYTES = 10 * 1024 * 1024
SAFE_GIT_REF_RE = re.compile(r"^[A-Za-z0-9._/^~@{}-]+$")


def _is_safe_git_ref(ref: str | None) -> bool:
    return isinstance(ref, str) and bool(ref) and not ref.startswith("-") and bool(SAFE_GIT_REF_RE.match(ref))


def _read_regular_text(path: Path, max_bytes: int = MAX_WORKFLOW_BYTES) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"{path.name}: not a regular file")
        if st.st_size > max_bytes:
            raise ValueError(f"{path.name}: exceeds {max_bytes} byte limit")
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        raise ValueError(f"{path.name}: exceeds {max_bytes} byte limit")
    return raw.decode("utf-8", errors="replace")


def _load_doc(path: Path) -> dict[str, Any]:
    text = _read_regular_text(path, MAX_WORKFLOW_BYTES)
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        try:
            import yaml  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(f"PyYAML required to parse {path.name}") from exc
        data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: expected mapping")
    return data


def _load_text_doc(text: str, suffix: str) -> dict[str, Any] | None:
    try:
        if suffix.lower() == ".json":
            data = json.loads(text)
        else:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(text)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _is_ows_workflow(doc: dict[str, Any]) -> bool:
    return isinstance(doc.get("document"), dict) and isinstance(doc.get("do"), list)


def _task_kind(body: dict[str, Any]) -> str:
    if "fork" in body:
        return "fork"
    if "for" in body:
        return "for"
    if "try" in body:
        return "try"
    if "do" in body:
        return "do"
    if "raise" in body:
        return "raise"
    if "listen" in body:
        return "gate"
    if "emit" in body:
        return "emit"
    if "switch" in body:
        return "switch"
    run = body.get("run")
    if isinstance(run, dict) and "workflow" in run:
        return "call"
    return "step"


def _walk_tasks(
    items: list[Any],
    prefix: str = "",
    parent_key: str | None = None,
    depth: int = 1,
) -> list[dict[str, Any]]:
    """Pre-order walk of OWS task lists (`do`, `for.do`, `fork.branches`, `try.try`, `try.catch.do`)."""
    out: list[dict[str, Any]] = []
    if depth > 16 or not isinstance(items, list):
        return out
    prev_key: str | None = None
    for entry in items:
        if not isinstance(entry, dict) or len(entry) != 1:
            continue
        name, body = next(iter(entry.items()))
        if not isinstance(name, str) or not isinstance(body, dict):
            continue
        key = f"{prefix}/{name}" if prefix else name
        kind = _task_kind(body)
        meta = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        org = meta.get("org") if isinstance(meta.get("org"), dict) else {}
        out.append({
            "key": key,
            "name": name,
            "kind": kind,
            "parent_key": parent_key,
            "prev_key": prev_key,
            "depth": depth,
            "body": body,
            "org": org,
        })
        prev_key = key

        if isinstance(body.get("do"), list):
            out.extend(_walk_tasks(body["do"], key, key, depth + 1))
        if isinstance(body.get("for"), dict) and isinstance(body.get("do"), list):
            pass  # already walked body["do"] above
        if isinstance(body.get("fork"), dict) and isinstance(body["fork"].get("branches"), list):
            out.extend(_walk_tasks(body["fork"]["branches"], key, key, depth + 1))
        if isinstance(body.get("try"), list):
            out.extend(_walk_tasks(body["try"], key, key, depth + 1))
        catch = body.get("catch")
        if isinstance(catch, dict) and isinstance(catch.get("do"), list):
            out.extend(_walk_tasks(catch["do"], f"{key}/catch", key, depth + 1))
    return out


def _manifest_floors(workspace: Path) -> dict[str, set[str]]:
    floors: dict[str, set[str]] = {}
    for candidate in (workspace / "manifest.json", workspace / "manifest.yaml", workspace / ".agents" / "manifest.json"):
        if not candidate.is_file() or candidate.is_symlink():
            continue
        try:
            doc = _load_doc(candidate)
        except Exception:
            continue
        wfs = doc.get("workflows")
        if not isinstance(wfs, dict):
            continue
        for wf_name, wf_meta in wfs.items():
            if isinstance(wf_meta, dict) and isinstance(wf_meta.get("floors"), list):
                floors[wf_name] = {str(x) for x in wf_meta["floors"]}
    return floors


def _git_show_file(workspace: Path, baseline: str, relpath: str) -> str | None:
    if not _is_safe_git_ref(baseline) or not atlas_ir.is_safe_relpath(relpath):
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(workspace), "show", f"{baseline}:{relpath}"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return proc.stdout if proc.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def _git_diff_file(workspace: Path, baseline: str | None, relpath: str) -> str:
    if not atlas_ir.is_safe_relpath(relpath):
        return ""
    cmd = ["git", "-C", str(workspace), "diff", "--no-color"]
    if baseline:
        if not _is_safe_git_ref(baseline):
            return ""
        cmd += [f"{baseline}...HEAD"]
    cmd += ["--", relpath]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        return proc.stdout if proc.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _read_live_ledgers(paths: list[str]) -> dict[str, dict[str, Any]]:
    """Read latest task state and cost from append-only ledger JSONL files (never reads keys)."""
    latest: dict[str, dict[str, Any]] = {}
    for raw in paths:
        p = Path(raw)
        if p.name.lower() == "ledger.key" or any(part.lower() == "keys" for part in p.parts):
            continue
        try:
            content = _read_regular_text(p, MAX_WORKFLOW_BYTES)
        except (OSError, ValueError):
            continue
        for line in content.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            wf = ev.get("workflow")
            task = ev.get("task") or ev.get("step")
            if not isinstance(wf, str) or not isinstance(task, str):
                continue
            node_uri = f"ows:{wf}/{task}"
            raw_st = str(ev.get("state") or ev.get("status") or "").lower()
            mapped = {
                "running": "running",
                "started": "running",
                "waiting": "waiting-gate",
                "gate": "waiting-gate",
                "accepted": "done",
                "done": "done",
                "ok": "done",
                "failed": "failed",
                "error": "failed",
                "blocked": "blocked",
                "escalated": "escalated",
            }.get(raw_st)
            entry = latest.setdefault(node_uri, {"state": "idle"})
            if mapped:
                entry["state"] = mapped
            cost = ev.get("cost_usd")
            if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
                entry["cost_usd"] = round(float(entry.get("cost_usd", 0.0)) + float(cost), 6)
    return latest


class OWSAdapter:
    name = "ows"

    def _find_workflows(self, workspace: Path) -> list[Path]:
        found: list[Path] = []
        ws_resolved = workspace.resolve()
        for rel in WORKFLOW_GLOBS:
            d = workspace / rel
            if d.is_symlink() or not d.is_dir() or not d.resolve().is_relative_to(ws_resolved):
                continue
            for p in sorted(d.iterdir()):
                if (
                    p.is_file()
                    and not p.is_symlink()
                    and p.suffix.lower() in VALID_EXTS
                    and p.resolve().is_relative_to(ws_resolved)
                ):
                    found.append(p)
        return found

    def discover(self, workspace: Path, config: dict[str, Any]) -> ap.DiscoverResult:
        files = self._find_workflows(workspace)
        valid_sources: list[str] = []
        for p in files:
            try:
                if _is_ows_workflow(_load_doc(p)):
                    valid_sources.append(p.relative_to(workspace).as_posix())
            except Exception:
                continue
        if not valid_sources:
            return ap.DiscoverResult(available=False, reason="no OWS 1.1.0 workflow files found")
        return ap.DiscoverResult(available=True, sources=valid_sources)

    def project(self, workspace: Path, baseline: str | None, config: dict[str, Any]) -> dict[str, Any]:
        files = self._find_workflows(workspace)
        manifest_floors = _manifest_floors(workspace)
        ledger_paths = list(config.get("ledgers") or [])
        for sd in config.get("state_dirs") or []:
            ld = Path(sd) / "ledgers"
            if ld.is_dir() and not ld.is_symlink():
                ledger_paths.extend(str(x) for x in sorted(ld.glob("*.ledger")))
        live_map = _read_live_ledgers(ledger_paths)

        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        warnings: list[dict[str, str]] = []

        for wf_path in files:
            rel = wf_path.relative_to(workspace).as_posix()
            try:
                doc = _load_doc(wf_path)
            except Exception as exc:
                warnings.append({"source": "ows", "code": "parse-error", "message": f"{rel}: {exc}"})
                continue
            if not _is_ows_workflow(doc):
                continue

            doc_meta = doc.get("document") or {}
            wf_name = str(doc_meta.get("name") or wf_path.stem)
            wf_uri = f"ows:{wf_name}"
            wf_floors = manifest_floors.get(wf_name, set())

            # Optional baseline diff for this workflow
            base_tasks: dict[str, dict[str, Any]] = {}
            has_baseline_file = False
            if baseline:
                old_text = _git_show_file(workspace, baseline, rel)
                if old_text is not None:
                    old_doc = _load_text_doc(old_text, wf_path.suffix)
                    if old_doc and _is_ows_workflow(old_doc):
                        has_baseline_file = True
                        for bt in _walk_tasks(old_doc.get("do", [])):
                            base_tasks[bt["key"]] = bt

            nodes.append({
                "id": wf_uri,
                "lens": "ows",
                "kind": "workflow",
                "label": wf_name,
                "summary": str(doc_meta.get("summary") or f"OWS workflow {wf_name} ({rel}).")[:300],
                "layer": 0,
                "attributes": {
                    "dsl": str(doc_meta.get("dsl") or "1.1.0"),
                    "version": str(doc_meta.get("version") or ""),
                    "file": rel,
                },
                "provenance": [{"path": rel}],
            })

            tasks = _walk_tasks(doc.get("do", []))
            seen_keys: set[str] = set()
            for t in tasks:
                key = t["key"]
                if key in seen_keys:
                    warnings.append({
                        "source": "ows",
                        "code": "duplicate-task-key",
                        "message": f"{wf_name}: skipped duplicate task key {key!r}",
                    })
                    continue
                seen_keys.add(key)
                t_uri = f"ows:{wf_name}/{key}"
                parent_uri = f"ows:{wf_name}/{t['parent_key']}" if t["parent_key"] else wf_uri
                org = t["org"]
                is_floor = bool(org.get("floor")) or (key in wf_floors)
                bucket = str(org.get("bucket") or "")
                role = str(org.get("role") or "")
                attrs: dict[str, Any] = {"kind": t["kind"]}
                if role:
                    attrs["role"] = role
                if org.get("by"):
                    attrs["by"] = str(org["by"])
                if bucket:
                    attrs["bucket"] = bucket
                if isinstance(org.get("metrics"), list) and org["metrics"]:
                    attrs["metrics"] = [str(m) for m in org["metrics"]]
                pick = org.get("pick")
                if isinstance(pick, dict):
                    if pick.get("mode"):
                        attrs["pick_mode"] = str(pick["mode"])
                    if pick.get("threshold") is not None:
                        attrs["pick_threshold"] = str(pick["threshold"])
                    if pick.get("criteria_version"):
                        attrs["criteria_version"] = str(pick["criteria_version"])

                overlays: dict[str, Any] = {}
                risk: dict[str, Any] = {}
                findings: list[str] = []
                if is_floor:
                    risk["floor"] = True
                if bucket == "irreversible":
                    risk["tier"] = "T3"
                    risk["hard_stop"] = True
                elif t["kind"] == "gate":
                    risk["tier"] = "T2"

                # Workflow baseline diff
                if baseline:
                    if not has_baseline_file:
                        overlays["diff"] = {"status": "added", "summary": "New workflow in branch"}
                    elif key not in base_tasks:
                        overlays["diff"] = {"status": "added", "summary": f"Added task {key}"}
                    else:
                        old_t = base_tasks[key]
                        if old_t["body"] != t["body"]:
                            overlays["diff"] = {"status": "modified", "summary": f"Modified task {key}"}
                            old_floor = bool(old_t["org"].get("floor")) or (key in wf_floors)
                            if old_floor != is_floor or is_floor:
                                risk["tier"] = "T3"
                                findings.append("Floor task modified in branch diff")
                            if old_t["org"].get("pick") != org.get("pick"):
                                risk["tier"] = "T3"
                                findings.append("Pick cascade threshold/mode changed in branch diff")

                if findings:
                    risk["findings"] = findings
                if risk:
                    overlays["risk"] = risk
                if t_uri in live_map:
                    overlays["live"] = live_map[t_uri]

                summary_bits = [f"{t['kind']} task"]
                if role:
                    summary_bits.append(f"role {role}")
                if bucket:
                    summary_bits.append(f"bucket {bucket}")
                if is_floor:
                    summary_bits.append("non-skippable floor")

                node_obj: dict[str, Any] = {
                    "id": t_uri,
                    "lens": "ows",
                    "kind": t["kind"],
                    "parent": parent_uri,
                    "label": t["name"],
                    "summary": ", ".join(summary_bits)[:300],
                    "layer": min(3, t["depth"]),
                    "attributes": attrs,
                    "provenance": [{"path": rel, "symbol": key}],
                }
                if overlays:
                    node_obj["overlays"] = overlays
                nodes.append(node_obj)

                # Sequential flow edge
                if t["prev_key"]:
                    edges.append({
                        "id": f"ows:{wf_name}:{t['prev_key']}>{key}",
                        "source": f"ows:{wf_name}/{t['prev_key']}",
                        "target": t_uri,
                        "relation": "flows_to",
                        "label": "next",
                    })
                # Call edge to sub-workflow
                run = t["body"].get("run")
                if isinstance(run, dict) and isinstance(run.get("workflow"), dict):
                    called = run["workflow"].get("name")
                    if isinstance(called, str) and called:
                        edges.append({
                            "id": f"ows:{wf_name}:{key}:calls:{called}",
                            "source": t_uri,
                            "target": f"ows:{called}",
                            "relation": "depends_on",
                            "label": "calls",
                        })

            # Flag removed baseline tasks as warnings (and T3 if a floor was deleted!)
            if has_baseline_file:
                for old_key, old_t in sorted(base_tasks.items()):
                    if old_key not in seen_keys:
                        was_floor = bool(old_t["org"].get("floor")) or (old_key in wf_floors)
                        warnings.append({
                            "source": "ows",
                            "code": "floor-removed" if was_floor else "task-removed",
                            "message": f"{wf_name}: removed {'floor ' if was_floor else ''}task {old_key}",
                        })

        return {"lenses": ["ows"], "nodes": nodes, "edges": edges, "decisions": [], "warnings": warnings}

    def slice(self, workspace: Path, node_id: str, config: dict[str, Any]) -> ap.ContextSlice | None:
        if not node_id.startswith("ows:"):
            return None
        rest = node_id[len("ows:") :]
        wf_name = rest.split("/", 1)[0]
        for wf_path in self._find_workflows(workspace):
            try:
                doc = _load_doc(wf_path)
            except Exception:
                continue
            doc_name = str((doc.get("document") or {}).get("name") or wf_path.stem)
            if doc_name != wf_name:
                continue
            rel = wf_path.relative_to(workspace).as_posix()
            diff_hunk = _git_diff_file(workspace, config.get("baseline"), rel)
            return ap.ContextSlice(
                node_id=node_id,
                adapter=self.name,
                summary=f"OWS workflow source for {node_id} ({rel})",
                provenance=[{"path": rel, "symbol": rest}],
                snippets=[{"path": rel, "content": wf_path.read_text(encoding="utf-8", errors="replace")}],
                diff_hunk=diff_hunk,
            ).sanitized()
        return None
