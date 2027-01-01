"""D2-aware SVG sanitizer and zero-network offline HTML viewer.

Pure Python 3.13 standard library implementation enforcing SVG allowlist,
strict CSP, and atomic mode 0600 file writes.
"""

from dataclasses import dataclass
import html
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any
import urllib.parse
import xml.etree.ElementTree as ET


class ViewerError(Exception):
    """Raised on SVG sanitization or viewer HTML rendering error."""


SAFE_SVG_TAGS: frozenset[str] = frozenset(
    {
        "svg",
        "g",
        "path",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "text",
        "tspan",
        "defs",
        "style",
        "marker",
        "mask",
        "clippath",
        "lineargradient",
        "radialgradient",
        "stop",
        "use",
        "title",
        "desc",
        "a",
        "image",
    }
)

CSP_HEADER: str = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
    "img-src data:; font-src data:;"
)


@dataclass(frozen=True)
class BoardItem:
    id: str  # pattern ^(?!.*\.\.)[a-z0-9][a-z0-9._/-]{0,127}$
    label: str
    kind: str  # "root" | "layer" | "scenario" | "step"
    svg: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "kind": self.kind,
            "svg": self.svg,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BoardItem":
        return cls(
            id=data["id"],
            label=data["label"],
            kind=data["kind"],
            svg=data["svg"],
        )


@dataclass(frozen=True)
class BoardBundle:
    schema_version: int  # 1
    source_d2: str
    style: str  # "sketch" | "clean"
    layout: str  # "elk" | "dagre"
    boards: list[BoardItem]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "source_d2": self.source_d2,
            "style": self.style,
            "layout": self.layout,
            "boards": [
                b.to_dict() if hasattr(b, "to_dict") else dict(b) for b in self.boards
            ],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BoardBundle":
        boards_raw = data.get("boards", [])
        boards = [
            b if isinstance(b, BoardItem) else BoardItem.from_dict(b)
            for b in boards_raw
        ]
        return cls(
            schema_version=data["schema_version"],
            source_d2=data["source_d2"],
            style=data["style"],
            layout=data["layout"],
            boards=boards,
        )


# Allowlisted data URI regexes
DATA_FONT_RE = re.compile(
    r"^data:(application/(font-woff2?|x-font-(woff2?|ttf|otf))|font/(woff2?|ttf|otf))"
    r"(;[a-zA-Z0-9_-]+=[a-zA-Z0-9_-]+)*;base64,[A-Za-z0-9+/=\s]+$",
    re.IGNORECASE,
)

DATA_IMAGE_RE = re.compile(
    r"^data:image/(png|jpeg|webp|svg\+xml)"
    r"(;[a-zA-Z0-9_-]+=[a-zA-Z0-9_-]+)*;base64,[A-Za-z0-9+/=\s]+$",
    re.IGNORECASE,
)

URL_CALL_RE = re.compile(r"url\s*\(\s*([^)]+?)\s*\)", re.IGNORECASE)
IMPORT_RE = re.compile(r"@import\s+[^;]+;?", re.IGNORECASE)
EXPRESSION_RE = re.compile(r"expression\s*\([^)]*\)", re.IGNORECASE)
JAVASCRIPT_RE = re.compile(r"javascript:", re.IGNORECASE)


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1].lower()
    if ":" in tag:
        return tag.rsplit(":", 1)[1].lower()
    return tag.lower()


def _local_attr(attr: str) -> str:
    if "}" in attr:
        return attr.rsplit("}", 1)[1].lower()
    if ":" in attr:
        return attr.rsplit(":", 1)[1].lower()
    return attr.lower()


def _is_safe_link(val: str) -> bool:
    """Validate link href against allowed schemes and repo-relative paths."""
    if not val or not isinstance(val, str):
        return False
    val = val.strip()
    if not val:
        return False
    if val.startswith("#"):
        return True
    if any(c in val for c in "\x00\r\n\t"):
        return False
    # Prohibit protocol-relative or root-absolute filesystem paths
    if val.startswith("/") or val.startswith("\\"):
        return False
    # Prohibit directory traversal
    if ".." in val.replace("\\", "/").split("/"):
        return False
    if ".." in val:
        return False

    try:
        parts = urllib.parse.urlsplit(val)
    except Exception:
        return False

    scheme = parts.scheme.lower()
    if scheme in ("http", "https"):
        return bool(parts.netloc)
    if scheme == "":
        # Safe relative path: ensure no colon in first segment (which could be an unsafe scheme)
        first_segment = val.split("/")[0]
        if ":" in first_segment:
            return False
        return True
    return False


_is_safe_a_href = _is_safe_link


def _sanitize_css_text(css: str) -> str:
    """Strip @import, expression(), javascript:, and external url() from CSS."""
    # Strip @import statements
    css = IMPORT_RE.sub("", css)
    # Strip expression()
    css = EXPRESSION_RE.sub("", css)
    # Strip javascript:
    css = JAVASCRIPT_RE.sub("", css)

    def _replace_url(match: re.Match[str]) -> str:
        raw_target = match.group(1).strip()
        if (raw_target.startswith('"') and raw_target.endswith('"')) or (
            raw_target.startswith("'") and raw_target.endswith("'")
        ):
            raw_target = raw_target[1:-1].strip()

        # Preserve #fragment
        if raw_target.startswith("#"):
            return match.group(0)
        # Preserve allowlisted font data URIs
        if DATA_FONT_RE.match(raw_target):
            return match.group(0)
        # Strip external or unsafe URLs
        return ""

    return URL_CALL_RE.sub(_replace_url, css)


def sanitize_d2_svg(svg_text: str) -> str:
    """Sanitize D2 SVG: enforce tag allowlist, strip scripts/foreignObject, preserve fonts/icons."""
    if not isinstance(svg_text, str) or not svg_text.strip():
        raise ViewerError("SVG text must be a non-empty string")

    ET.register_namespace("", "http://www.w3.org/2000/svg")
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")

    try:
        root = ET.fromstring(svg_text.strip())
    except ET.ParseError as exc:
        raise ViewerError(f"Invalid SVG XML: {exc}") from exc

    if _local_tag(root.tag) != "svg":
        raise ViewerError(f"Root element must be <svg>, got <{_local_tag(root.tag)}>")

    def clean_elem(elem: ET.Element) -> None:
        children = list(elem)
        for child in children:
            ltag = _local_tag(child.tag)
            if ltag not in SAFE_SVG_TAGS:
                # Remove prohibited tags (including script, foreignobject, iframe, etc.)
                if child.tail:
                    idx = list(elem).index(child)
                    if idx > 0:
                        prev = elem[idx - 1]
                        prev.tail = (prev.tail or "") + child.tail
                    else:
                        elem.text = (elem.text or "") + child.tail
                elem.remove(child)
            elif ltag == "image":
                # Validate image href (case- and namespace-insensitive)
                href_candidates: list[str] = []
                for k, v in list(child.attrib.items()):
                    if _local_attr(k).lower() == "href":
                        val = v.strip()
                        if val:
                            href_candidates.append(val)
                        del child.attrib[k]

                if not href_candidates or not all(DATA_IMAGE_RE.match(h) for h in href_candidates):
                    # Disallowed or external image -> remove element completely
                    if child.tail:
                        idx = list(elem).index(child)
                        if idx > 0:
                            prev = elem[idx - 1]
                            prev.tail = (prev.tail or "") + child.tail
                        else:
                            elem.text = (elem.text or "") + child.tail
                    elem.remove(child)
                else:
                    child.attrib["href"] = href_candidates[0]
                    clean_elem(child)
            else:
                clean_elem(child)

        # Clean element attributes
        ltag = _local_tag(elem.tag)
        for attr, raw_val in list(elem.attrib.items()):
            lattr = _local_attr(attr).lower()
            val = raw_val.strip()

            # Event handlers (e.g. onclick, onload, onerror)
            if lattr.startswith("on") or attr.lower().startswith("on"):
                del elem.attrib[attr]
                continue

            # Dangerous navigation/form target attributes
            if lattr in ("action", "formaction", "src", "data"):
                del elem.attrib[attr]
                continue

            # Inline style attribute: remove raw attribute and re-attach sanitized lowercase
            if lattr == "style":
                del elem.attrib[attr]
                sanitized_style = _sanitize_css_text(val).strip()
                cleaned_style = re.sub(
                    r"[\w\-]+\s*:\s*(?:;|\s*$)", "", sanitized_style
                ).strip().strip(";")
                if cleaned_style:
                    elem.attrib["style"] = cleaned_style
                continue

            # Disallow href on elements other than <a>, <image>, and <use>
            if lattr == "href" and ltag not in ("a", "image", "use"):
                del elem.attrib[attr]
                continue

        # Link safety on <a> tags
        if ltag == "a":
            href_candidates: list[str] = []
            for k, v in list(elem.attrib.items()):
                if _local_attr(k).lower() == "href":
                    val = v.strip()
                    if val:
                        href_candidates.append(val)
                    del elem.attrib[k]
                elif _local_attr(k).lower() == "rel":
                    del elem.attrib[k]

            if href_candidates:
                if all(_is_safe_link(h) for h in href_candidates):
                    elem.attrib["href"] = href_candidates[0]
                    elem.attrib["rel"] = "noopener noreferrer"

        # Reference safety on <use> tags
        if ltag == "use":
            use_candidates: list[str] = []
            for k, v in list(elem.attrib.items()):
                if _local_attr(k).lower() == "href":
                    val = v.strip()
                    if val:
                        use_candidates.append(val)
                    del elem.attrib[k]

            if use_candidates:
                if all(
                    u.startswith("#") and not any(c in u for c in "\x00\r\n\t <>\'\"")
                    for u in use_candidates
                ):
                    elem.attrib["href"] = use_candidates[0]

        # Style safety on <style> elements
        if ltag == "style" and elem.text:
            elem.text = _sanitize_css_text(elem.text)

    clean_elem(root)
    return ET.tostring(root, encoding="unicode")


def render_viewer_html(
    bundle: BoardBundle | dict[str, Any],
    title: str = "D2 Diagram",
) -> str:
    """Render self-contained offline HTML viewer with pan/zoom, theme toggle, and CSP."""
    if isinstance(bundle, dict):
        bundle_dict = bundle
    elif hasattr(bundle, "to_dict"):
        bundle_dict = bundle.to_dict()
    else:
        bundle_dict = {
            "schema_version": getattr(bundle, "schema_version", 1),
            "source_d2": getattr(bundle, "source_d2", ""),
            "style": getattr(bundle, "style", "sketch"),
            "layout": getattr(bundle, "layout", "elk"),
            "boards": getattr(bundle, "boards", []),
        }

    boards_raw = bundle_dict.get("boards") or []
    if not boards_raw:
        raise ViewerError("BoardBundle must contain at least one board")

    source_d2 = str(bundle_dict.get("source_d2") or "")
    escaped_title = html.escape(title, quote=True)

    # Process and sanitize boards
    boards: list[dict[str, str]] = []
    for b in boards_raw:
        if isinstance(b, dict):
            b_id = str(b.get("id") or "")
            b_label = str(b.get("label") or b_id)
            b_kind = str(b.get("kind") or "root")
            b_svg = str(b.get("svg") or "")
        else:
            b_id = str(getattr(b, "id", ""))
            b_label = str(getattr(b, "label", b_id))
            b_kind = str(getattr(b, "kind", "root"))
            b_svg = str(getattr(b, "svg", ""))

        sanitized_svg = sanitize_d2_svg(b_svg)
        boards.append(
            {
                "id": b_id,
                "label": b_label,
                "kind": b_kind,
                "svg": sanitized_svg,
            }
        )

    # Multi-board tabs markup
    tabs_html = ""
    if len(boards) > 1:
        tab_buttons = []
        for i, board in enumerate(boards):
            active_cls = " active" if i == 0 else ""
            b_id_esc = html.escape(board["id"], quote=True)
            b_label_esc = html.escape(board["label"], quote=True)
            tab_buttons.append(
                f'<button class="tab-btn{active_cls}" data-board-id="{b_id_esc}">{b_label_esc}</button>'
            )
        tabs_html = '<nav class="board-tabs" aria-label="Diagram Boards">' + "".join(tab_buttons) + "</nav>"

    # Board containers
    board_containers = []
    for i, board in enumerate(boards):
        display_style = "block" if i == 0 else "none"
        b_id_esc = html.escape(board["id"], quote=True)
        board_containers.append(
            f'<div class="board-container" id="board-{b_id_esc}" style="display: {display_style};">\n'
            f'{board["svg"]}\n'
            f"</div>"
        )
    boards_html = "\n".join(board_containers)

    # Secure JSON embedding preventing </script> breakout:
    # replace '<' with unicode escape \u003c
    json_payload = json.dumps({"source": source_d2}).replace("<", "\\u003c")

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <meta http-equiv="Content-Security-Policy" content="{CSP_HEADER}">
  <title>{escaped_title}</title>
  <style>
    :root {{
      --bg-color: #ffffff;
      --text-color: #1a1a24;
      --bar-bg: #f3f4f6;
      --border-color: #e5e7eb;
      --btn-bg: #ffffff;
      --btn-hover: #f9fafb;
      --active-tab-bg: #2563eb;
      --active-tab-text: #ffffff;
    }}
    :root[data-theme="dark"], body[data-theme="dark"] {{
      --bg-color: #1a1a24;
      --text-color: #f3f4f6;
      --bar-bg: #222330;
      --border-color: #374151;
      --btn-bg: #2a2b3c;
      --btn-hover: #37384e;
      --active-tab-bg: #3b82f6;
      --active-tab-text: #ffffff;
    }}
    * {{
      box-sizing: border-box;
      margin: 0;
      padding: 0;
    }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      background-color: var(--bg-color);
      color: var(--text-color);
      display: flex;
      flex-direction: column;
      height: 100vh;
      overflow: hidden;
      user-select: none;
    }}
    header {{
      display: flex;
      align-items: center;
      justify-content: space-between;
      padding: 8px 16px;
      background-color: var(--bar-bg);
      border-bottom: 1px solid var(--border-color);
      gap: 12px;
      z-index: 10;
    }}
    .header-left {{
      display: flex;
      align-items: center;
      gap: 12px;
      overflow-x: auto;
    }}
    .title {{
      font-size: 14px;
      font-weight: 600;
      white-space: nowrap;
    }}
    .board-tabs {{
      display: flex;
      gap: 6px;
    }}
    .tab-btn {{
      padding: 4px 10px;
      font-size: 12px;
      font-weight: 500;
      border: 1px solid var(--border-color);
      border-radius: 4px;
      background-color: var(--btn-bg);
      color: var(--text-color);
      cursor: pointer;
      white-space: nowrap;
    }}
    .tab-btn.active {{
      background-color: var(--active-tab-bg);
      color: var(--active-tab-text);
      border-color: var(--active-tab-bg);
    }}
    .toolbar {{
      display: flex;
      align-items: center;
      gap: 6px;
    }}
    .tool-btn {{
      padding: 4px 8px;
      font-size: 12px;
      font-weight: 500;
      border: 1px solid var(--border-color);
      border-radius: 4px;
      background-color: var(--btn-bg);
      color: var(--text-color);
      cursor: pointer;
    }}
    .tool-btn:hover, .tab-btn:hover {{
      background-color: var(--btn-hover);
    }}
    .tool-btn.active {{
      background-color: var(--active-tab-bg);
      color: var(--active-tab-text);
    }}
    #viewport {{
      flex: 1;
      position: relative;
      overflow: hidden;
      cursor: grab;
      display: flex;
      align-items: center;
      justify-content: center;
    }}
    #viewport.grabbing {{
      cursor: grabbing;
    }}
    #stage {{
      transform-origin: 0 0;
      transition: transform 0.02s linear;
      will-change: transform;
      display: inline-block;
    }}
    .board-container svg {{
      max-width: 100%;
      height: auto;
      display: block;
    }}
  </style>
</head>
<body>
  <header>
    <div class="header-left">
      <span class="title">{escaped_title}</span>
      {tabs_html}
    </div>
    <div class="toolbar">
      <button class="tool-btn" id="zoom-in" title="Zoom In" aria-label="Zoom In">+</button>
      <button class="tool-btn" id="zoom-out" title="Zoom Out" aria-label="Zoom Out">-</button>
      <button class="tool-btn" id="reset-view" title="Reset View" aria-label="Reset View">Reset</button>
      <button class="tool-btn" id="theme-toggle" title="Toggle Theme" aria-label="Toggle Theme">Theme</button>
      <button class="tool-btn" id="copy-btn" title="Copy .d2 source" aria-label="Copy .d2 source">Copy .d2</button>
      <button class="tool-btn" id="download-btn" title="Download .d2 source" aria-label="Download .d2 source">Download .d2</button>
    </div>
  </header>
  <main id="viewport" role="region" aria-label="Diagram Stage">
    <div id="stage">
      {boards_html}
    </div>
  </main>
  <script id="d2-source-data" type="application/json">{json_payload}</script>
  <script>
    (function() {{
      const viewport = document.getElementById("viewport");
      const stage = document.getElementById("stage");
      const zoomInBtn = document.getElementById("zoom-in");
      const zoomOutBtn = document.getElementById("zoom-out");
      const resetBtn = document.getElementById("reset-view");
      const themeBtn = document.getElementById("theme-toggle");
      const copyBtn = document.getElementById("copy-btn");
      const downloadBtn = document.getElementById("download-btn");

      let scale = 1.0;
      let translateX = 0;
      let translateY = 0;
      let isDragging = false;
      let startX = 0;
      let startY = 0;

      function applyTransform() {{
        stage.style.transform = "translate(" + translateX + "px, " + translateY + "px) scale(" + scale + ")";
      }}

      // Mouse drag pan
      viewport.addEventListener("mousedown", (e) => {{
        if (e.button !== 0) return;
        isDragging = true;
        startX = e.clientX - translateX;
        startY = e.clientY - translateY;
        viewport.classList.add("grabbing");
      }});

      window.addEventListener("mousemove", (e) => {{
        if (!isDragging) return;
        translateX = e.clientX - startX;
        translateY = e.clientY - startY;
        applyTransform();
      }});

      window.addEventListener("mouseup", () => {{
        if (isDragging) {{
          isDragging = false;
          viewport.classList.remove("grabbing");
        }}
      }});

      // Wheel zoom towards cursor
      viewport.addEventListener("wheel", (e) => {{
        e.preventDefault();
        const factor = e.deltaY < 0 ? 1.15 : 0.87;
        const newScale = Math.min(Math.max(scale * factor, 0.05), 20.0);
        const rect = viewport.getBoundingClientRect();
        const mx = e.clientX - rect.left;
        const my = e.clientY - rect.top;
        translateX = mx - (mx - translateX) * (newScale / scale);
        translateY = my - (my - translateY) * (newScale / scale);
        scale = newScale;
        applyTransform();
      }}, {{ passive: false }});

      // Zoom buttons
      zoomInBtn.addEventListener("click", () => {{
        scale = Math.min(scale * 1.25, 20.0);
        applyTransform();
      }});

      zoomOutBtn.addEventListener("click", () => {{
        scale = Math.max(scale / 1.25, 0.05);
        applyTransform();
      }});

      resetBtn.addEventListener("click", () => {{
        scale = 1.0;
        translateX = 0;
        translateY = 0;
        applyTransform();
      }});

      // Theme toggle
      themeBtn.addEventListener("click", () => {{
        const isDark = document.documentElement.getAttribute("data-theme") === "dark";
        const nextTheme = isDark ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", nextTheme);
        document.body.setAttribute("data-theme", nextTheme);
      }});

      // Board tabs
      const tabBtns = document.querySelectorAll(".tab-btn");
      tabBtns.forEach((btn) => {{
        btn.addEventListener("click", () => {{
          tabBtns.forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          const targetId = btn.getAttribute("data-board-id");
          document.querySelectorAll(".board-container").forEach((cont) => {{
            cont.style.display = cont.id === "board-" + targetId ? "block" : "none";
          }});
        }});
      }});

      // Source data parsing
      const sourcePayload = JSON.parse(document.getElementById("d2-source-data").textContent);
      const sourceText = sourcePayload.source || "";

      // Copy control
      copyBtn.addEventListener("click", () => {{
        if (navigator.clipboard && navigator.clipboard.writeText) {{
          navigator.clipboard.writeText(sourceText).then(() => {{
            copyBtn.textContent = "Copied!";
            setTimeout(() => {{ copyBtn.textContent = "Copy .d2"; }}, 2000);
          }}).catch(() => {{
            copyBtn.textContent = "Error";
          }});
        }}
      }});

      // Download control
      downloadBtn.addEventListener("click", () => {{
        const blob = new Blob([sourceText], {{ type: "text/plain;charset=utf-8" }});
        const url = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = url;
        a.download = "diagram.d2";
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
      }});
    }})();
  </script>
</body>
</html>"""


def write_html_atomic(
    target_path: Path | str,
    html_content: str,
    mode: int = 0o600,
) -> Path:
    """Atomically write HTML file with mode permissions, refusing symlinks."""
    path = Path(target_path)

    # Refuse symlink at target path (both valid and broken)
    if os.path.islink(path):
        raise ViewerError(f"Refusing to write through symlink target: {path}")

    parent = path.parent
    # Refuse symlink at parent directory
    if os.path.islink(parent):
        raise ViewerError(f"Refusing to write into symlink directory: {parent}")

    # Ensure parent directory exists with mode 0700
    if not parent.exists():
        parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(parent, 0o700)

    tmp_file: Path | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_d2_viewer_", dir=parent)
        tmp_file = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(html_content)
            f.flush()
            os.fsync(f.fileno())

        os.chmod(tmp_file, mode)

        # Refuse symlink check again before rename
        if os.path.islink(path):
            raise ViewerError(f"Refusing to write through symlink target: {path}")

        os.replace(tmp_file, path)
        return path
    except Exception:
        if tmp_file and tmp_file.exists():
            try:
                tmp_file.unlink()
            except OSError:
                pass
        raise
