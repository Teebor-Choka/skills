#!/usr/bin/env python3
"""Atlas IR-to-D2 Projector and @import Repo Exporter.

Projects validated Canonical Atlas Graph IR v1 into clean deterministic D2 source:
- parent containment -> nested D2 containers
- multi-layer drill-downs -> D2 layers
- overlays (diff, risk, live, memory, proposed) -> semantic D2 classes using stroke
  colors, border dashes, and text badges ONLY (no hardcoded style.fill hex values)
- provenance -> tooltip and safe repo-relative link
- secret scrubbing on all emitted labels, tooltips, and details

Standard library only (Python 3.11+).
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import atlas_ir  # noqa: E402

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


class SafetyError(ValueError):
    """Raised when path safety or export invariant checks fail."""


def get_d2_scripts_dir() -> Path | None:
    """Resolve engineering/tools/visualization/skills/d2/scripts path."""
    skills_pub = os.environ.get("SKILLS_PUBLIC")
    if skills_pub:
        candidate = Path(skills_pub) / "engineering/tools/visualization/skills/d2/scripts"
        if candidate.is_dir() and (candidate / "d2_cli.py").is_file():
            return candidate.resolve()
    candidate = Path(__file__).resolve().parents[4] / "engineering/tools/visualization/skills/d2/scripts"
    if candidate.is_dir() and (candidate / "d2_cli.py").is_file():
        return candidate.resolve()
    return None


def load_d2_modules() -> tuple[Any, Any]:
    """Import and return (d2_cli, d2_viewer), or (None, None) if unavailable."""
    d2_dir = get_d2_scripts_dir()
    if d2_dir and str(d2_dir) not in sys.path:
        sys.path.insert(0, str(d2_dir))
    try:
        import d2_cli
        import d2_viewer
        return d2_cli, d2_viewer
    except ImportError:
        return None, None


SYSTEM_SYMLINK_ALLOWLIST = frozenset({Path("/tmp"), Path("/var")})


def _check_no_symlink_components(path: Path | str) -> None:
    """Walk every path component using non-dereferencing abspath and reject symlinks."""
    abs_p = Path(os.path.abspath(str(path)))
    for comp in list(reversed(abs_p.parents)) + [abs_p]:
        if comp in SYSTEM_SYMLINK_ALLOWLIST:
            continue
        if comp.is_symlink():
            raise SafetyError(f"symlink path component detected: {comp}")


def escape_d2_id(raw_id: str) -> str:
    """Escape and double-quote a D2 node identifier."""
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(raw_id))
    escaped = (
        cleaned.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    return f'"{escaped}"'


def escape_d2_str(text: str) -> str:
    """Scrub credentials and escape a string literal for D2."""
    scrubbed = atlas_ir.scrub_secrets(str(text))
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", scrubbed)
    escaped = (
        cleaned.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("$", "\\$")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f'"{escaped}"'


D2_CLASSES_BLOCK = """classes: {
  diff_added: {
    style: {
      stroke: "#15803d"
      stroke-width: 2
    }
  }
  diff_modified: {
    style: {
      stroke: "#b45309"
      stroke-width: 2
      stroke-dash: 3
    }
  }
  diff_removed: {
    style: {
      stroke: "#b91c1c"
      stroke-width: 2
      stroke-dash: 2
    }
  }
  diff_replaced: {
    style: {
      stroke: "#b91c1c"
      stroke-width: 2
      stroke-dash: 2
    }
  }
  diff_api_changed: {
    style: {
      stroke: "#b45309"
      stroke-width: 2
      stroke-dash: 3
    }
  }
  diff_stale: {
    style: {
      stroke: "#6b21a8"
      stroke-width: 2
      stroke-dash: 4
    }
  }
  risk_t3: {
    style: {
      stroke: "#b91c1c"
      stroke-width: 3
      stroke-dash: 2
    }
  }
  risk_floor: {
    style: {
      stroke: "#1d4ed8"
      stroke-width: 2
    }
  }
  live_waiting_gate: {
    style: {
      stroke: "#92400e"
      stroke-width: 2
      stroke-dash: 3
    }
  }
  live_escalated: {
    style: {
      stroke: "#92400e"
      stroke-width: 2
      stroke-dash: 3
    }
  }
  live_blocked: {
    style: {
      stroke: "#b91c1c"
      stroke-width: 2
      stroke-dash: 2
    }
  }
  live_failed: {
    style: {
      stroke: "#b91c1c"
      stroke-width: 2
      stroke-dash: 2
    }
  }
  live_running: {
    style: {
      stroke: "#0369a1"
      stroke-width: 2
    }
  }
  live_done: {
    style: {
      stroke: "#15803d"
      stroke-width: 2
    }
  }
  mem_conflict: {
    style: {
      stroke: "#6b21a8"
      stroke-width: 2
      stroke-dash: 4
    }
  }
  mem_stale: {
    style: {
      stroke: "#6b21a8"
      stroke-width: 2
      stroke-dash: 4
    }
  }
  proposed: {
    style: {
      stroke: "#0369a1"
      stroke-width: 2
      stroke-dash: 4
    }
  }
}
"""


def _node_classes_and_badges(node: dict[str, Any]) -> tuple[list[str], list[str]]:
    """Derive semantic D2 classes and text badges from node overlays."""
    classes: list[str] = []
    badges: list[str] = []

    ov = node.get("overlays") or {}
    risk = ov.get("risk") or {}
    diff = ov.get("diff") or {}
    live = ov.get("live") or {}
    mem = ov.get("memory") or {}

    # Risk overlay
    if risk.get("hard_stop") or risk.get("tier") == "T3":
        classes.append("risk_t3")
        badges.append("[T3]")
    elif risk.get("floor"):
        classes.append("risk_floor")
        badges.append("[FLOOR]")

    # Live overlay
    live_st = live.get("state")
    if live_st in ("waiting-gate", "escalated"):
        classes.append(f"live_{live_st.replace('-', '_')}")
        badges.append("[LOCK]")
    elif live_st == "blocked":
        classes.append("live_blocked")
        badges.append("[BLOCKED]")
    elif live_st == "failed":
        classes.append("live_failed")
        badges.append("[FAILED]")
    elif live_st == "running":
        classes.append("live_running")
        badges.append("[RUNNING]")
    elif live_st == "done":
        classes.append("live_done")

    # Diff overlay
    diff_st = diff.get("status")
    if diff_st in ("added", "modified", "removed", "replaced", "api-changed", "stale"):
        cls_name = f"diff_{diff_st.replace('-', '_')}"
        classes.append(cls_name)
        badge_map = {
            "added": "[+]",
            "modified": "[~]",
            "removed": "[-]",
            "replaced": "[REPLACED]",
            "api-changed": "[API]",
            "stale": "[STALE]",
        }
        badges.append(badge_map[diff_st])

    # Memory overlay
    if mem.get("conflict"):
        classes.append("mem_conflict")
        badges.append("[CONFLICT]")
    elif mem.get("stale") and "diff_stale" not in classes:
        classes.append("mem_stale")
        badges.append("[STALE]")

    # Proposed state
    if node.get("proposed"):
        classes.append("proposed")
        badges.append("[PROP]")

    return classes, badges


def _ancestor_path(nid: str, nodes_by_id: dict[str, dict[str, Any]]) -> list[str]:
    """Return the chain of IDs from root ancestor down to nid."""
    path = [nid]
    curr = nid
    visited = {nid}
    while True:
        p_id = nodes_by_id.get(curr, {}).get("parent")
        if not p_id or p_id not in nodes_by_id or p_id in visited:
            break
        path.append(p_id)
        visited.add(p_id)
        curr = p_id
    path.reverse()
    return path


def _d2_path(nid: str, nodes_by_id: dict[str, dict[str, Any]]) -> str:
    """Format the full dot-separated quoted path for D2 edge endpoints."""
    return ".".join(escape_d2_id(p) for p in _ancestor_path(nid, nodes_by_id))


def project_ir_to_d2(ir_doc: dict[str, Any], parent_id: str | None = None) -> str:
    """Validate Canonical Atlas Graph IR v1 and project to deterministic D2 source."""
    errs = atlas_ir.validate_ir(ir_doc)
    if errs:
        raise ValueError(f"invalid Atlas IR: {errs[0]}")

    all_nodes = ir_doc.get("nodes", [])
    nodes_by_id: dict[str, dict[str, Any]] = {n["id"]: n for n in all_nodes}

    if parent_id is not None:
        if parent_id not in nodes_by_id:
            raise ValueError(f"parent URI not found: {parent_id!r}")
        selected_nodes = [n for n in all_nodes if n.get("parent") == parent_id]
        if not selected_nodes:
            raise ValueError(f"no child nodes under parent {parent_id!r}")
        selected_ids = {n["id"] for n in selected_nodes}
    else:
        selected_nodes = list(all_nodes)
        selected_ids = {n["id"] for n in selected_nodes}

    # Group children by parent among selected nodes
    children_by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for n in selected_nodes:
        p = n.get("parent")
        if p not in selected_ids:
            p = None
        children_by_parent.setdefault(p, []).append(n)

    lines: list[str] = [
        "# Canonical Atlas Graph IR v1 -> D2 projection",
        D2_CLASSES_BLOCK,
    ]

    def emit_tree(p_id: str | None, indent: str) -> None:
        children = sorted(children_by_parent.get(p_id, []), key=lambda x: str(x.get("id", "")))
        for node in children:
            nid = node["id"]
            classes, badges = _node_classes_and_badges(node)
            label_text = str(node.get("label") or nid)
            if badges:
                label_text = f"{label_text} {' '.join(badges)}"

            has_children = nid in children_by_parent and bool(children_by_parent[nid])
            summary = node.get("summary")
            prov = node.get("provenance") or []

            lines.append(f"{indent}{escape_d2_id(nid)}: {{")
            lines.append(f"{indent}  label: {escape_d2_str(label_text)}")
            if summary:
                lines.append(f"{indent}  tooltip: {escape_d2_str(summary)}")
            if prov and isinstance(prov, list) and isinstance(prov[0], dict):
                p_path = prov[0].get("path")
                if p_path and atlas_ir.is_safe_relpath(p_path):
                    lines.append(f"{indent}  link: {escape_d2_str(p_path)}")
            if classes:
                if len(classes) == 1:
                    lines.append(f"{indent}  class: {classes[0]}")
                else:
                    lines.append(f"{indent}  class: [{'; '.join(classes)}]")

            if has_children:
                emit_tree(nid, indent + "  ")

            lines.append(f"{indent}}}")

    # Emit root level nodes
    emit_tree(None, "")

    # Emit edges
    all_edges = ir_doc.get("edges", [])
    valid_edges = [
        e for e in all_edges if e.get("source") in selected_ids and e.get("target") in selected_ids
    ]
    sorted_edges = sorted(
        valid_edges,
        key=lambda e: (str(e.get("source")), str(e.get("target")), str(e.get("relation", ""))),
    )

    if sorted_edges:
        lines.append("")
        for edge in sorted_edges:
            src_p = _d2_path(edge["source"], nodes_by_id)
            dst_p = _d2_path(edge["target"], nodes_by_id)
            lbl = edge.get("label") or edge.get("relation") or ""
            is_dashed = bool(edge.get("inferred") or edge.get("relation") in ("remembers", "governs"))

            edge_header = f"{src_p} -> {dst_p}"
            if lbl and not is_dashed:
                lines.append(f"{edge_header}: {escape_d2_str(lbl)}")
            elif is_dashed:
                lines.append(f"{edge_header}: {{")
                if lbl:
                    lines.append(f"  label: {escape_d2_str(lbl)}")
                lines.append("  style.stroke-dash: 3")
                lines.append("}")
            else:
                lines.append(edge_header)

    # Multi-layer drill-downs when multiple layers exist and not zoomed to a single parent
    if parent_id is None:
        distinct_layers = sorted({n.get("layer", 0) for n in all_nodes})
        if len(distinct_layers) > 1:
            lines.append("")
            lines.append("layers: {")
            for lay in distinct_layers:
                lay_nodes = [n for n in all_nodes if n.get("layer", 0) <= lay]
                lay_ids = {n["id"] for n in lay_nodes}
                lay_edges = [
                    e for e in all_edges if e.get("source") in lay_ids and e.get("target") in lay_ids
                ]
                lines.append(f"  l{lay}: {{")
                for ln in sorted(lay_nodes, key=lambda x: str(x.get("id", ""))):
                    l_cls, l_bdg = _node_classes_and_badges(ln)
                    l_lbl = str(ln.get("label") or ln["id"])
                    if l_bdg:
                        l_lbl = f"{l_lbl} {' '.join(l_bdg)}"
                    lines.append(f"    {escape_d2_id(ln['id'])}: {{")
                    lines.append(f"      label: {escape_d2_str(l_lbl)}")
                    if l_cls:
                        if len(l_cls) == 1:
                            lines.append(f"      class: {l_cls[0]}")
                        else:
                            lines.append(f"      class: [{'; '.join(l_cls)}]")
                    lines.append("    }")
                for le in sorted(
                    lay_edges,
                    key=lambda e: (str(e.get("source")), str(e.get("target")), str(e.get("relation", ""))),
                ):
                    s = escape_d2_id(le["source"])
                    t = escape_d2_id(le["target"])
                    r = le.get("label") or le.get("relation") or ""
                    if r:
                        lines.append(f"    {s} -> {t}: {escape_d2_str(r)}")
                    else:
                        lines.append(f"    {s} -> {t}")
                lines.append("  }")
            lines.append("}")

    return "\n".join(lines) + "\n"


# Alias for spec consistency
ir_to_d2 = project_ir_to_d2


def _atomic_write_file(path: Path, content: str, mode: int = 0o644) -> None:
    """Atomically write content to path, refusing symlinks."""
    _check_no_symlink_components(path)
    if path.is_symlink():
        raise SafetyError(f"refusing to overwrite symlink: {path}")
    parent_dir = path.parent
    _check_no_symlink_components(parent_dir)
    if parent_dir.is_symlink():
        raise SafetyError(f"refusing symlink directory: {parent_dir}")
    parent_dir.mkdir(parents=True, exist_ok=True)

    fd, tmp_name = tempfile.mkstemp(prefix=".d2export-", suffix=".tmp", dir=str(parent_dir))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, mode)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        tmp_path.replace(path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def export_docs(
    ir_doc: dict[str, Any],
    docs_dir: Path | str,
    slug: str = "atlas",
    overwrite: bool = False,
) -> tuple[Path, Path]:
    """Export Atlas IR into docs/diagrams/_generated/<slug>.d2 and curated docs/diagrams/<slug>.d2.

    Atomically refreshes _generated/<slug>.d2 from IR.
    Writes curated <slug>.d2 with spread @import only when absent or overwrite=True,
    preserving human edits.
    """
    if not isinstance(slug, str) or not SLUG_RE.match(slug):
        raise ValueError(f"invalid slug: {slug!r}")

    raw_dir = Path(docs_dir)
    _check_no_symlink_components(raw_dir)

    gen_dir = raw_dir / "_generated"
    _check_no_symlink_components(gen_dir)

    gen_file = gen_dir / f"{slug}.d2"
    curated_file = raw_dir / f"{slug}.d2"
    _check_no_symlink_components(gen_file)
    _check_no_symlink_components(curated_file)

    d_dir = raw_dir.resolve()
    if d_dir.is_symlink():
        raise SafetyError(f"docs_dir is a symlink: {d_dir}")
    _check_no_symlink_components(d_dir)

    d_gen_dir = d_dir / "_generated"
    if d_gen_dir.is_symlink():
        raise SafetyError(f"generated dir is a symlink: {d_gen_dir}")
    _check_no_symlink_components(d_gen_dir)

    d_gen_file = d_gen_dir / f"{slug}.d2"
    d_curated_file = d_dir / f"{slug}.d2"

    if d_gen_file.is_symlink():
        raise SafetyError(f"target generated file is a symlink: {d_gen_file}")
    if d_curated_file.is_symlink():
        raise SafetyError(f"target curated file is a symlink: {d_curated_file}")
    _check_no_symlink_components(d_gen_file)
    _check_no_symlink_components(d_curated_file)

    d2_source = project_ir_to_d2(ir_doc)
    _atomic_write_file(d_gen_file, d2_source)

    if not d_curated_file.exists() or overwrite:
        curated_template = f"""# Curated diagram: {slug}
# Generated nodes and edges are imported below.
# Add human curation, manual annotations, notes, and custom styling in this file.

...@_generated/{slug}.d2
"""
        _atomic_write_file(d_curated_file, curated_template)

    return d_gen_file, d_curated_file
