#!/usr/bin/env python3
"""Render a compact graph JSON or SVG into a sanitized offline pan/zoom HTML view in a private /tmp dir.

Standard library only (Python 3.11+). Makes zero network requests, strips unsafe SVG elements and
event handlers, defaults to a randomized per-repo and per-branch mode 0700 directory under $TMPDIR
(or /tmp), writes files atomically with mode 0600 without following symlinks, and prints a
clickable file:// URI on stdout.

Usage:
    render_view.py --graph GRAPH.json [--slug NAME] [--out-dir DIR] [--json]
    render_view.py --svg FILE.svg [--title TITLE] [--slug NAME] [--out-dir DIR] [--json]
    render_view.py --check-width [--max-cols 68] [FILE]
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.parse import quote

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import ir_to_d2  # noqa: E402

DEFAULT_MAX_COLS = 68
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

ET.register_namespace("", "http://www.w3.org/2000/svg")
SVG_NS = "http://www.w3.org/2000/svg"

SAFE_SVG_TAGS = frozenset({
    "circle", "clippath", "defs", "desc", "ellipse", "g", "line",
    "lineargradient", "marker", "mask", "path", "polygon", "polyline",
    "radialgradient", "rect", "stop", "style", "svg", "text", "title", "tspan",
})
URL_ATTRS = frozenset({"href", "xlink:href", "src", "data", "action", "formaction"})
DANGEROUS_CSS_RE = re.compile(r"@import|expression\s*\(|javascript:|url\s*\(\s*['\"]?(?!#)", re.IGNORECASE)

BADGE_COLORS = {
    "added": ("#15803d", "#dcfce7", "+"),
    "modified": ("#b45309", "#fef3c7", "~"),
    "removed": ("#b91c1c", "#fee2e2", "-"),
    "risk": ("#b91c1c", "#fee2e2", "!"),
    "gate": ("#92400e", "#fef3c7", "LOCK"),
    "floor": ("#1d4ed8", "#dbeafe", "FLOOR"),
    "stale": ("#6b21a8", "#f3e8ff", "STALE"),
    "proposed": ("#0369a1", "#e0f2fe", "PROP"),
}


class RenderError(Exception):
    """Input or safety error (exit 2)."""


def clean_slug(raw: str) -> str:
    if not isinstance(raw, str) or "/" in raw or "\\" in raw or ".." in raw:
        raise RenderError(f"invalid slug: {raw!r}")
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw.strip().lower()).strip("-.")
    if not slug or not SLUG_RE.match(slug):
        raise RenderError(f"invalid slug: {raw!r}")
    return slug


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    return tag.lower()


def _local_attr(attr: str) -> str:
    if "}" in attr:
        return attr.rsplit("}", 1)[1].lower()
    return attr.lower()


def sanitize_svg(svg_text: str) -> str:
    """Parse SVG XML and strip disallowed elements, event handlers, and external URLs."""
    try:
        root = ET.fromstring(svg_text.strip())
    except ET.ParseError as exc:
        raise RenderError(f"invalid SVG XML: {exc}") from exc

    if _local_tag(root.tag) != "svg":
        raise RenderError(f"root element must be <svg>, got <{_local_tag(root.tag)}>")

    def clean_elem(elem: ET.Element) -> None:
        # Remove disallowed children first
        for child in list(elem):
            if _local_tag(child.tag) not in SAFE_SVG_TAGS:
                elem.remove(child)
            else:
                clean_elem(child)

        # Strip unsafe attributes
        for attr in list(elem.attrib):
            lname = _local_attr(attr)
            val = elem.attrib[attr].strip()
            if lname.startswith("on"):
                del elem.attrib[attr]
                continue
            if lname in URL_ATTRS or attr.lower() in URL_ATTRS:
                if not val.startswith("#"):
                    del elem.attrib[attr]
                continue
            if "javascript:" in val.lower() or "data:text/html" in val.lower():
                del elem.attrib[attr]
                continue
            if lname == "style" and DANGEROUS_CSS_RE.search(val):
                del elem.attrib[attr]

        if _local_tag(elem.tag) == "style" and elem.text and DANGEROUS_CSS_RE.search(elem.text):
            elem.text = ""

    clean_elem(root)
    return ET.tostring(root, encoding="unicode")


def _wrap_text(text: str, max_chars: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        if len(cur) + 1 + len(word) <= max_chars:
            cur += " " + word
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines[:3]


def render_graph_svg(data: dict) -> tuple[str, str]:
    """Deterministically lay out a simple JSON graph into a layered SVG.

    Expected shape:
      {
        "title": "Optional title",
        "subtitle": "Optional subtitle",
        "nodes": [{"id": "a", "label": "Node A", "detail": "...", "group": "Layer 1", "badge": "modified"}],
        "edges": [{"from": "a", "to": "b", "label": "calls", "style": "dashed"}]
      }
    """
    if not isinstance(data, dict):
        raise RenderError("graph JSON must be an object")
    nodes = data.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise RenderError("graph JSON requires a non-empty 'nodes' list")
    edges = data.get("edges") or []
    if not isinstance(edges, list):
        raise RenderError("'edges' must be a list")

    title = str(data.get("title") or "Atlas Schematic")
    subtitle = str(data.get("subtitle") or "")

    # Validate nodes and compute topological layer (Kahn-like depth with cycle safety)
    node_map: dict[str, dict] = {}
    order: list[str] = []
    for raw in nodes:
        if not isinstance(raw, dict) or not isinstance(raw.get("id"), str) or not raw["id"].strip():
            raise RenderError("every node must have a non-empty string 'id'")
        nid = raw["id"].strip()
        if nid in node_map:
            raise RenderError(f"duplicate node id: {nid!r}")
        node_map[nid] = {
            "id": nid,
            "label": str(raw.get("label") or nid),
            "detail": str(raw.get("detail") or ""),
            "group": str(raw.get("group") or ""),
            "badge": str(raw.get("badge") or "").lower(),
        }
        order.append(nid)

    norm_edges: list[dict] = []
    incoming: dict[str, list[str]] = {nid: [] for nid in order}
    outgoing: dict[str, list[str]] = {nid: [] for nid in order}
    for raw in edges:
        if not isinstance(raw, dict):
            raise RenderError("every edge must be an object")
        src = raw.get("from") or raw.get("source")
        dst = raw.get("to") or raw.get("target")
        if src not in node_map or dst not in node_map:
            raise RenderError(f"edge references unknown node: {src!r} -> {dst!r}")
        norm_edges.append({
            "from": src,
            "to": dst,
            "label": str(raw.get("label") or ""),
            "style": str(raw.get("style") or "solid"),
        })
        outgoing[src].append(dst)
        incoming[dst].append(src)

    # Assign ranks: use explicit group order if groups are present, else DAG depth
    groups_in_order: list[str] = []
    for nid in order:
        g = node_map[nid]["group"]
        if g and g not in groups_in_order:
            groups_in_order.append(g)

    ranks: dict[str, int] = {}
    if groups_in_order:
        g_idx = {g: i for i, g in enumerate(groups_in_order)}
        fallback_rank = len(groups_in_order)
        for nid in order:
            g = node_map[nid]["group"]
            ranks[nid] = g_idx[g] if g else fallback_rank
    else:
        for nid in order:
            ranks[nid] = 0
        # Relax up to len(order) steps; cap to break cycles deterministically
        for _ in range(len(order)):
            changed = False
            for e in norm_edges:
                if e["from"] == e["to"]:
                    continue
                candidate = ranks[e["from"]] + 1
                if candidate > ranks[e["to"]] and candidate < len(order):
                    ranks[e["to"]] = candidate
                    changed = True
            if not changed:
                break

    layers: dict[int, list[str]] = {}
    for nid in order:
        layers.setdefault(ranks[nid], []).append(nid)
    sorted_ranks = sorted(layers)

    node_w, node_h = 220, 74
    col_gap, row_gap = 44, 72
    pad_x, pad_top, pad_bottom = 48, 84 if subtitle else 62, 48
    max_per_row = max(len(layers[r]) for r in sorted_ranks)
    canvas_w = max(640, pad_x * 2 + max_per_row * node_w + (max_per_row - 1) * col_gap)
    canvas_h = pad_top + len(sorted_ranks) * node_h + max(0, len(sorted_ranks) - 1) * row_gap + pad_bottom

    coords: dict[str, tuple[float, float]] = {}
    for row_idx, r in enumerate(sorted_ranks):
        row_nodes = layers[r]
        row_w = len(row_nodes) * node_w + (len(row_nodes) - 1) * col_gap
        start_x = (canvas_w - row_w) / 2.0
        y = pad_top + row_idx * (node_h + row_gap)
        for col_idx, nid in enumerate(row_nodes):
            coords[nid] = (start_x + col_idx * (node_w + col_gap), y)

    parts: list[str] = [
        f'<svg xmlns="{SVG_NS}" viewBox="0 0 {canvas_w:.0f} {canvas_h:.0f}" '
        f'width="{canvas_w:.0f}" height="{canvas_h:.0f}" role="img" aria-label="{html.escape(title)}">',
        "<defs>",
        '  <marker id="atlas-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse">',
        '    <path d="M 0 1 L 10 5 L 0 9 z" class="arrow-head"/>',
        "  </marker>",
        "</defs>",
        f'<text x="28" y="34" class="title">{html.escape(title)}</text>',
    ]
    if subtitle:
        parts.append(f'<text x="28" y="54" class="subtitle">{html.escape(subtitle)}</text>')

    # Group lane frames when groups are used
    if groups_in_order:
        for row_idx, r in enumerate(sorted_ranks):
            row_nodes = layers[r]
            glabel = node_map[row_nodes[0]]["group"]
            if not glabel:
                continue
            xs = [coords[nid][0] for nid in row_nodes]
            y = coords[row_nodes[0]][1]
            gx = min(xs) - 18
            gw = (max(xs) + node_w) - min(xs) + 36
            parts.append(
                f'<rect x="{gx:.1f}" y="{y - 24:.1f}" width="{gw:.1f}" height="{node_h + 36:.1f}" '
                f'rx="10" class="group-box"/>'
            )
            parts.append(
                f'<text x="{gx + 10:.1f}" y="{y - 8:.1f}" class="group-label">{html.escape(glabel)}</text>'
            )

    # Edges
    for e in norm_edges:
        sx, sy = coords[e["from"]]
        tx, ty = coords[e["to"]]
        if abs(sy - ty) < 1:
            # Same row: route smoothly over the top or horizontally
            if tx > sx:
                x1, y1 = sx + node_w, sy + node_h / 2
                x2, y2 = tx, ty + node_h / 2
                d = f"M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}"
                lx, ly = (x1 + x2) / 2, y1 - 8
            else:
                x1, y1 = sx, sy + node_h / 2
                x2, y2 = tx + node_w, ty + node_h / 2
                d = f"M {x1:.1f} {y1:.1f} L {x2:.1f} {y2:.1f}"
                lx, ly = (x1 + x2) / 2, y1 - 8
        elif ty > sy:
            x1, y1 = sx + node_w / 2, sy + node_h
            x2, y2 = tx + node_w / 2, ty
            mid_y = (y1 + y2) / 2
            d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {mid_y:.1f}, {x2:.1f} {mid_y:.1f}, {x2:.1f} {y2:.1f}"
            lx, ly = (x1 + x2) / 2, mid_y - 6
        else:
            x1, y1 = sx + node_w / 2, sy
            x2, y2 = tx + node_w / 2, ty + node_h
            mid_y = (y1 + y2) / 2
            d = f"M {x1:.1f} {y1:.1f} C {x1:.1f} {mid_y:.1f}, {x2:.1f} {mid_y:.1f}, {x2:.1f} {y2:.1f}"
            lx, ly = (x1 + x2) / 2, mid_y - 6

        dash = ' stroke-dasharray="6 4"' if e["style"] == "dashed" else ""
        parts.append(f'<path d="{d}" class="edge"{dash} marker-end="url(#atlas-arrow)"/>')
        if e["label"]:
            parts.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" class="edge-label">'
                f"{html.escape(e['label'])}</text>"
            )

    # Nodes
    for nid in order:
        n = node_map[nid]
        x, y = coords[nid]
        badge = n["badge"]
        extra_cls = f" badge-{re.sub(r'[^a-z0-9-]', '', badge)}" if badge else ""
        parts.append(f'<g class="node{extra_cls}" data-node-id="{html.escape(nid)}">')
        parts.append(f'  <rect x="{x:.1f}" y="{y:.1f}" width="{node_w}" height="{node_h}" rx="8" class="node-box"/>')

        label_lines = _wrap_text(n["label"], 26)
        detail_lines = _wrap_text(n["detail"], 30) if n["detail"] else []
        ty_start = y + (24 if detail_lines else 34)
        for i, line in enumerate(label_lines[:2]):
            parts.append(
                f'  <text x="{x + 12:.1f}" y="{ty_start + i * 16:.1f}" class="node-label">'
                f"{html.escape(line)}</text>"
            )
        if detail_lines:
            dy = ty_start + len(label_lines[:2]) * 16 + 4
            parts.append(
                f'  <text x="{x + 12:.1f}" y="{dy:.1f}" class="node-detail">'
                f"{html.escape(detail_lines[0])}</text>"
            )

        if badge in BADGE_COLORS:
            fg, bg, tag = BADGE_COLORS[badge]
            bw = max(26, len(tag) * 7 + 12)
            bx = x + node_w - bw - 8
            by = y + 8
            parts.append(
                f'  <rect x="{bx:.1f}" y="{by:.1f}" width="{bw}" height="18" rx="9" '
                f'fill="{bg}" stroke="{fg}" stroke-width="1"/>'
            )
            parts.append(
                f'  <text x="{bx + bw / 2:.1f}" y="{by + 12.5:.1f}" text-anchor="middle" '
                f'font-size="10" font-weight="700" fill="{fg}">{html.escape(tag)}</text>'
            )
        parts.append("</g>")

    parts.append("</svg>")
    return title, "\n".join(parts)


def build_html(title: str, svg_markup: str) -> str:
    safe_title = html.escape(title)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<meta name="color-scheme" content="light dark" />
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:;" />
<title>{safe_title}</title>
<style>
  :root {{
    --bg: #f8fafc; --fg: #0f172a; --muted: #475569; --card: #ffffff;
    --border: #cbd5e1; --edge: #475569; --group-bg: rgba(148,163,184,0.10);
    --btn-bg: #e2e8f0; --btn-fg: #0f172a;
  }}
  @media (prefers-color-scheme: dark) {{
    :root:not([data-theme="light"]) {{
      --bg: #0f172a; --fg: #f1f5f9; --muted: #94a3b8; --card: #1e293b;
      --border: #475569; --edge: #94a3b8; --group-bg: rgba(148,163,184,0.08);
      --btn-bg: #334155; --btn-fg: #f1f5f9;
    }}
  }}
  :root[data-theme="dark"] {{
    --bg: #0f172a; --fg: #f1f5f9; --muted: #94a3b8; --card: #1e293b;
    --border: #475569; --edge: #94a3b8; --group-bg: rgba(148,163,184,0.08);
    --btn-bg: #334155; --btn-fg: #f1f5f9;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; height: 100vh; display: flex; flex-direction: column;
    background: var(--bg); color: var(--fg);
    font: 14px/1.4 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  header {{
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    padding: 10px 16px; border-bottom: 1px solid var(--border); background: var(--card);
  }}
  header h1 {{ margin: 0; font-size: 15px; font-weight: 600; }}
  .controls {{ display: flex; gap: 8px; flex-wrap: wrap; }}
  button {{
    border: 1px solid var(--border); background: var(--btn-bg); color: var(--btn-fg);
    border-radius: 6px; padding: 4px 10px; font-size: 12px; cursor: pointer;
  }}
  #stage {{
    flex: 1; overflow: hidden; position: relative; cursor: grab;
    display: flex; align-items: center; justify-content: center;
  }}
  #stage:active {{ cursor: grabbing; }}
  #canvas {{ transform-origin: center center; transition: transform 40ms linear; }}
  svg .title {{ fill: var(--fg); font-size: 18px; font-weight: 700; }}
  svg .subtitle {{ fill: var(--muted); font-size: 12px; }}
  svg .group-box {{ fill: var(--group-bg); stroke: var(--border); stroke-dasharray: 5 4; stroke-width: 1.2; }}
  svg .group-label {{ fill: var(--muted); font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }}
  svg .node-box {{ fill: var(--card); stroke: var(--border); stroke-width: 1.5; }}
  svg .node-label {{ fill: var(--fg); font-size: 13px; font-weight: 600; }}
  svg .node-detail {{ fill: var(--muted); font-size: 11px; }}
  svg .edge {{ fill: none; stroke: var(--edge); stroke-width: 1.6; }}
  svg .arrow-head {{ fill: var(--edge); }}
  svg .edge-label {{ fill: var(--muted); font-size: 11px; paint-order: stroke; stroke: var(--bg); stroke-width: 5px; stroke-linejoin: round; }}
</style>
</head>
<body>
<header>
  <h1>{safe_title}</h1>
  <div class="controls">
    <button type="button" id="zoom-in">Zoom +</button>
    <button type="button" id="zoom-out">Zoom -</button>
    <button type="button" id="zoom-reset">Reset</button>
    <button type="button" id="theme-btn">Theme</button>
    <button type="button" id="copy-btn">Copy SVG</button>
  </div>
</header>
<main id="stage">
  <div id="canvas">{svg_markup}</div>
</main>
<script>
(function() {{
  var scale = 1, dx = 0, dy = 0, dragging = false, sx = 0, sy = 0;
  var stage = document.getElementById("stage");
  var canvas = document.getElementById("canvas");
  function apply() {{ canvas.style.transform = "translate(" + dx + "px," + dy + "px) scale(" + scale + ")"; }}
  document.getElementById("zoom-in").addEventListener("click", function() {{ scale = Math.min(4, scale * 1.2); apply(); }});
  document.getElementById("zoom-out").addEventListener("click", function() {{ scale = Math.max(0.25, scale / 1.2); apply(); }});
  document.getElementById("zoom-reset").addEventListener("click", function() {{ scale = 1; dx = 0; dy = 0; apply(); }});
  stage.addEventListener("wheel", function(e) {{
    e.preventDefault();
    scale = Math.min(4, Math.max(0.25, scale * (e.deltaY < 0 ? 1.1 : 0.9)));
    apply();
  }}, {{ passive: false }});
  stage.addEventListener("mousedown", function(e) {{ dragging = true; sx = e.clientX - dx; sy = e.clientY - dy; }});
  window.addEventListener("mousemove", function(e) {{ if (!dragging) return; dx = e.clientX - sx; dy = e.clientY - sy; apply(); }});
  window.addEventListener("mouseup", function() {{ dragging = false; }});
  document.getElementById("theme-btn").addEventListener("click", function() {{
    var cur = document.documentElement.getAttribute("data-theme");
    document.documentElement.setAttribute("data-theme", cur === "dark" ? "light" : "dark");
  }});
  document.getElementById("copy-btn").addEventListener("click", function() {{
    if (navigator.clipboard) navigator.clipboard.writeText(canvas.innerHTML);
  }});
}})();
</script>
</body>
</html>
"""


def _token(raw: str, fallback: str, max_len: int = 24) -> str:
    cleaned = re.sub(r"[^a-z0-9._-]+", "-", raw.strip().lower()).strip("-.")
    return cleaned[:max_len].strip("-.") or fallback


def detect_repo_branch(cwd: Path | None = None) -> tuple[str, str]:
    """Return sanitized (repo, branch) tokens from git, falling back to cwd name and 'nogit'."""
    here = (cwd or Path.cwd()).resolve()
    repo_fallback = _token(here.name, "workspace")
    try:
        top = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        if top.returncode != 0 or not top.stdout.strip():
            return repo_fallback, "nogit"
        repo = _token(Path(top.stdout.strip()).name, repo_fallback)
        br = subprocess.run(
            ["git", "-C", str(here), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        branch_raw = br.stdout.strip() if br.returncode == 0 else ""
        if branch_raw == "HEAD":
            sha = subprocess.run(
                ["git", "-C", str(here), "rev-parse", "--short", "HEAD"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            branch_raw = f"detached-{sha.stdout.strip()}" if sha.returncode == 0 and sha.stdout.strip() else "detached"
        branch = _token(branch_raw, "nogit")
        return repo, branch
    except (OSError, subprocess.SubprocessError):
        return repo_fallback, "nogit"


def make_scoped_tmp_dir(repo: str, branch: str, base_dir: Path | None = None) -> Path:
    """Create a fresh randomized mode 0700 directory scoped to repo and branch under $TMPDIR or /tmp."""
    root = base_dir if base_dir is not None else Path(os.environ.get("TMPDIR") or "/tmp")
    if root.is_symlink():
        raise RenderError(f"refusing symlink temp root: {root}")
    root.mkdir(parents=True, exist_ok=True)
    prefix = f"atlas-{_token(repo, 'workspace')}-{_token(branch, 'nogit')}-"
    created = Path(tempfile.mkdtemp(prefix=prefix, dir=str(root)))
    os.chmod(created, 0o700)
    return created


def write_private_atomic(out_dir: Path, filename: str, content: str) -> Path:
    """Create out_dir (mode 0700, no symlink) and atomically write file with mode 0600."""
    if out_dir.is_symlink():
        raise RenderError(f"refusing symlink output directory: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    target = out_dir / filename
    if target.is_symlink():
        raise RenderError(f"refusing to overwrite symlink: {target}")

    fd, tmp_name = tempfile.mkstemp(prefix=".atlas-", suffix=".tmp", dir=str(out_dir))
    tmp_path = Path(tmp_name)
    try:
        os.chmod(tmp_path, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return target


def _badge_from_ir_node(node: dict) -> str:
    ov = node.get("overlays") or {}
    risk = ov.get("risk") or {}
    diff = ov.get("diff") or {}
    live = ov.get("live") or {}
    mem = ov.get("memory") or {}
    if risk.get("hard_stop") or risk.get("tier") == "T3":
        return "risk"
    if risk.get("floor"):
        return "floor"
    if live.get("state") in ("waiting-gate", "escalated"):
        return "gate"
    diff_st = diff.get("status")
    if diff_st in ("added", "modified", "removed", "stale"):
        return diff_st
    if diff_st in ("replaced", "api-changed"):
        return "risk" if diff_st == "replaced" else "modified"
    if mem.get("conflict") or mem.get("stale"):
        return "stale"
    if node.get("proposed"):
        return "proposed"
    return ""


def ir_to_graph(ir_doc: dict, parent_id: str | None = None) -> dict:
    """Validate Canonical Atlas Graph IR v1 and project one zoom frame into a renderable graph."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import atlas_ir  # noqa: E402

    errs = atlas_ir.validate_ir(ir_doc)
    if errs:
        raise RenderError(f"invalid Atlas IR: {errs[0]}")

    all_nodes = ir_doc.get("nodes", [])
    if parent_id is not None:
        selected = [n for n in all_nodes if n.get("parent") == parent_id]
        if not selected:
            raise RenderError(f"no child nodes under parent {parent_id!r}")
    else:
        top = [n for n in all_nodes if not n.get("parent")]
        selected = top or all_nodes

    selected_ids = {n["id"] for n in selected}
    ws = ir_doc.get("workspace") or {}
    title = f"{ws.get('name', 'Atlas')} — {parent_id}" if parent_id else f"{ws.get('name', 'Atlas')} Atlas"
    lenses = ", ".join(ir_doc.get("lenses", []))
    subtitle = f"lenses: {lenses}" if lenses else ""

    g_nodes = [
        {
            "id": n["id"],
            "label": n["label"],
            "detail": n["summary"],
            "group": f"L{n.get('layer', 0)} {n.get('lens', '')}".strip(),
            "badge": _badge_from_ir_node(n),
        }
        for n in selected
    ]
    g_edges = [
        {
            "from": e["source"],
            "to": e["target"],
            "label": e.get("label") or e.get("relation", ""),
            "style": "dashed" if e.get("inferred") or e.get("relation") in ("remembers", "governs") else "solid",
        }
        for e in ir_doc.get("edges", [])
        if e.get("source") in selected_ids and e.get("target") in selected_ids
    ]
    return {"title": title, "subtitle": subtitle, "nodes": g_nodes, "edges": g_edges}


def check_width(text: str, max_cols: int) -> list[tuple[int, int]]:
    """Return list of (1-based line number, length) for lines exceeding max_cols."""
    bad: list[tuple[int, int]] = []
    for idx, line in enumerate(text.splitlines(), 1):
        if len(line) > max_cols:
            bad.append((idx, len(line)))
    return bad


def load_atlas_config(workspace_dir: Path | None = None) -> dict[str, Any]:
    """Load optional .agents/atlas/config.yaml or config.json from workspace."""
    root = workspace_dir or Path.cwd()
    candidates = [
        root / ".agents/atlas/config.yaml",
        root / ".agents/atlas/config.yml",
        root / ".agents/atlas/config.json",
    ]
    for c in candidates:
        if c.is_file():
            try:
                text = c.read_text(encoding="utf-8")
                if c.suffix == ".json":
                    return json.loads(text)
                try:
                    import yaml
                    return yaml.safe_load(text) or {}
                except ImportError:
                    return _parse_simple_yaml(text)
            except Exception:
                pass
    return {}


def _parse_simple_yaml(text: str) -> dict[str, Any]:
    """Fallback parser for flat key: value YAML config without PyYAML."""
    res: dict[str, Any] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip().strip("\"'")
            if v.lower() == "true":
                res[k] = True
            elif v.lower() == "false":
                res[k] = False
            else:
                res[k] = v
    return res


def resolve_backend(cli_backend: str | None = None, workspace_dir: Path | None = None) -> str:
    """Resolve viewer backend: CLI flag > ATLAS_HTML_BACKEND env > config.yaml > d2."""
    if cli_backend:
        return cli_backend.lower()
    env_backend = os.environ.get("ATLAS_HTML_BACKEND")
    if env_backend:
        return env_backend.strip().lower()
    cfg = load_atlas_config(workspace_dir)
    cfg_backend = cfg.get("html_backend")
    if cfg_backend:
        return str(cfg_backend).strip().lower()
    return "d2"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render sanitized offline pan/zoom HTML views in a randomized per-repo/branch /tmp directory"
    )
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--graph", type=Path, help="Input graph JSON file")
    src.add_argument("--ir", type=Path, help="Canonical Atlas Graph IR v1 JSON file")
    src.add_argument("--svg", type=Path, help="Existing SVG file to sanitize and wrap")
    src.add_argument("--check-width", action="store_true", help="Check inline diagram width from FILE or stdin")
    parser.add_argument("file", nargs="?", type=Path, help="Optional file for --check-width (defaults to stdin)")
    parser.add_argument("--parent", default=None, help="Zoom into direct children of this parent URI (with --ir)")
    parser.add_argument("--max-cols", type=int, default=DEFAULT_MAX_COLS, help="Column limit for --check-width")
    parser.add_argument("--title", default="", help="Override view title")
    parser.add_argument("--slug", default="view", help="Filename slug (lowercase alphanumeric, -, _, .)")
    parser.add_argument(
        "--backend",
        choices=["d2", "d2-clean", "svg", "mermaid"],
        default=None,
        help="HTML viewer backend (default: d2 for --ir, svg for --graph)",
    )
    parser.add_argument("--repo", default="", help="Override detected repo name for randomized /tmp directory")
    parser.add_argument("--branch", default="", help="Override detected branch name for randomized /tmp directory")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Explicit output directory (defaults to a fresh randomized per-repo/branch dir in $TMPDIR or /tmp)",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON metadata on stdout")
    args = parser.parse_args(argv)

    try:
        if args.check_width:
            text = args.file.read_text(encoding="utf-8") if args.file else sys.stdin.read()
            bad = check_width(text, args.max_cols)
            if bad:
                for lineno, length in bad:
                    print(f"line {lineno}: {length} cols > {args.max_cols}", file=sys.stderr)
                return 1
            return 0

        slug = clean_slug(args.slug)
        cfg = load_atlas_config()

        if args.out_dir is not None:
            target_dir = args.out_dir
            if target_dir.is_symlink():
                raise RenderError(f"refusing symlink output directory: {target_dir}")
            target_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(target_dir, 0o700)
        else:
            detected_repo, detected_branch = detect_repo_branch()
            target_dir = make_scoped_tmp_dir(args.repo or detected_repo, args.branch or detected_branch)

        if args.graph:
            try:
                raw = json.loads(args.graph.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise RenderError(f"cannot read graph JSON {args.graph}: {exc}") from exc
            inferred_title, svg = render_graph_svg(raw)
            title = args.title or inferred_title
            clean_svg = sanitize_svg(svg)
            page = build_html(title, clean_svg)
        elif args.ir:
            backend = resolve_backend(args.backend)
            try:
                raw_ir = json.loads(args.ir.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise RenderError(f"cannot read Atlas IR JSON {args.ir}: {exc}") from exc

            if backend in ("d2", "d2-clean"):
                d2_cli, d2_viewer = ir_to_d2.load_d2_modules()
                if d2_cli is None or d2_viewer is None:
                    print("warning: d2 unavailable; fell back to legacy SVG", file=sys.stderr)
                    inferred_title, svg = render_graph_svg(ir_to_graph(raw_ir, parent_id=args.parent))
                    title = args.title or inferred_title
                    clean_svg = sanitize_svg(svg)
                    page = build_html(title, clean_svg)
                else:
                    try:
                        d2_source = ir_to_d2.project_ir_to_d2(raw_ir, parent_id=args.parent)
                        sketch = (backend == "d2")
                        layout = str(cfg.get("d2_layout", "elk"))
                        opts = d2_cli.CompileOptions(layout=layout, sketch=sketch)
                        bundle = d2_cli.compile_boards(d2_source, target_dir, options=opts)
                        ws_name = (
                            raw_ir.get("workspace", {}).get("name", "Atlas")
                            if isinstance(raw_ir, dict)
                            else "Atlas"
                        )
                        title = args.title or (
                            f"{ws_name} — {args.parent}" if args.parent else f"{ws_name} Atlas"
                        )
                        page = d2_viewer.render_viewer_html(bundle, title=title)
                    except d2_cli.D2Unavailable:
                        print("warning: d2 unavailable; fell back to legacy SVG", file=sys.stderr)
                        inferred_title, svg = render_graph_svg(ir_to_graph(raw_ir, parent_id=args.parent))
                        title = args.title or inferred_title
                        clean_svg = sanitize_svg(svg)
                        page = build_html(title, clean_svg)
            else:
                inferred_title, svg = render_graph_svg(ir_to_graph(raw_ir, parent_id=args.parent))
                title = args.title or inferred_title
                clean_svg = sanitize_svg(svg)
                page = build_html(title, clean_svg)
        else:
            try:
                raw_svg = args.svg.read_text(encoding="utf-8")
            except OSError as exc:
                raise RenderError(f"cannot read SVG {args.svg}: {exc}") from exc
            svg = sanitize_svg(raw_svg)
            title = args.title or args.svg.stem
            clean_svg = sanitize_svg(svg)
            page = build_html(title, clean_svg)

        digest = hashlib.sha256(page.encode("utf-8")).hexdigest()[:8]
        out_path = write_private_atomic(target_dir, f"{slug}-{digest}.html", page)
        uri = "file://" + quote(str(out_path.resolve()), safe="/:")

        if args.json:
            print(json.dumps({"path": str(out_path.resolve()), "uri": uri, "title": title, "sha256_8": digest}))
        else:
            print(uri)
        return 0
    except RenderError as exc:
        print(f"render_view: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
