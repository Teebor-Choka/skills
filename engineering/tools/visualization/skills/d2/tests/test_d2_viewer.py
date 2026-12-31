"""Tests for d2_viewer: D2-aware SVG sanitizer and zero-network offline HTML viewer."""

from pathlib import Path
import json
import os
import shutil
import subprocess
import sys

import pytest

# Ensure scripts/ is on sys.path
HERE = Path(__file__).resolve().parent
SCRIPTS_DIR = HERE.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from d2_viewer import (
    BoardBundle,
    BoardItem,
    CSP_HEADER,
    SAFE_SVG_TAGS,
    ViewerError,
    render_viewer_html,
    sanitize_d2_svg,
    write_html_atomic,
)


# === Fixtures ===

SAMPLE_WOFF_BASE64 = (
    "d09GRgABAAAAAA/oAA4AAAAAGhgAAQKPAAAAAAAAAAAAAAAAAAAAAAAAAABPUy8yAAABRAAAAFwAAABg"
    "Y8E/zmNtYXAAAAGgAAAARgAAAE4A+wExY3Z0IAAAAegAAAAyAAAASgVEEfRmcGdtAAACHAAABxAAAA4MYi79"
)

SAMPLE_PNG_BASE64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

SAMPLE_SVG_BASE64 = "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciPjxyZWN0IHdpZHRoPSIxMCIgaGVpZ2h0PSIxMCIvPjwvc3ZnPg=="


# === Positive Verification Tests ===


def test_csp_header_constant() -> None:
    """CSP_HEADER must match the locked contract exactly."""
    expected = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src data:; font-src data:;"
    )
    assert CSP_HEADER == expected


def test_safe_svg_tags_constant() -> None:
    """SAFE_SVG_TAGS must include safe SVG elements plus 'a', 'image', and 'mask'."""
    assert "svg" in SAFE_SVG_TAGS
    assert "a" in SAFE_SVG_TAGS
    assert "image" in SAFE_SVG_TAGS
    assert "mask" in SAFE_SVG_TAGS
    assert "script" not in SAFE_SVG_TAGS
    assert "foreignobject" not in SAFE_SVG_TAGS
    assert "iframe" not in SAFE_SVG_TAGS


def test_d2_edge_label_mask_preserved_and_sanitized() -> None:
    """D2 emits <mask> knockout rects so arrows do not strike through edge labels."""
    svg_in = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 100">
  <g>
    <path d="M 10 50 L 390 50" stroke="#0D32B2" fill="none" mask="url(#d2-12345)"/>
    <text x="200" y="55" text-anchor="middle">SPIFFE mTLS</text>
  </g>
  <mask id="d2-12345" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="100">
    <rect x="0" y="0" width="400" height="100" fill="white"/>
    <rect x="150" y="38" width="100" height="24" fill="black"/>
    <script>alert(1)</script>
  </mask>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)
    assert "<mask" in sanitized
    assert 'id="d2-12345"' in sanitized
    assert 'mask="url(#d2-12345)"' in sanitized
    assert 'fill="black"' in sanitized
    assert "<script" not in sanitized
    assert "alert(" not in sanitized


def test_sketch_fonts_and_local_icons_preserved() -> None:
    """AV-3: WOFF @font-face data URIs and local data:image/* icons survive sanitization."""
    svg_in = f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 100 100">
  <defs>
    <style type="text/css"><![CDATA[
      @font-face {{
        font-family: 'd2-sketch-font';
        src: url("data:application/font-woff;base64,{SAMPLE_WOFF_BASE64}");
      }}
      .label {{ font-family: 'd2-sketch-font'; fill: #111; }}
    ]]></style>
  </defs>
  <rect width="100" height="100" fill="#fff"/>
  <image href="data:image/svg+xml;base64,{SAMPLE_SVG_BASE64}" x="10" y="10" width="30" height="30"/>
  <image xlink:href="data:image/png;base64,{SAMPLE_PNG_BASE64}" x="50" y="10" width="30" height="30"/>
  <text x="10" y="80" class="label">Sketch Text</text>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)

    # WOFF data URI is retained
    assert SAMPLE_WOFF_BASE64 in sanitized
    assert "@font-face" in sanitized
    assert "data:application/font-woff;base64," in sanitized

    # Local data URI images are retained
    assert "data:image/svg+xml;base64," in sanitized
    assert "data:image/png;base64," in sanitized
    assert "<image" in sanitized

    # HTML embedding retains CSP with font-src data:; and img-src data:;
    bundle = BoardBundle(
        schema_version=1,
        source_d2="x: hello",
        style="sketch",
        layout="elk",
        boards=[BoardItem(id="root", label="Root", kind="root", svg=sanitized)],
    )
    html = render_viewer_html(bundle, title="Sketch Test")
    assert CSP_HEADER in html
    assert "font-src data:;" in html
    assert "img-src data:;" in html


def test_safe_clickable_links_preserved() -> None:
    """Safe web, relative, and fragment links survive with rel='noopener noreferrer'."""
    svg_in = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 100">
  <a href="https://example.com/adr">
    <text x="10" y="20">Remote ADR</text>
  </a>
  <a href="http://docs.example.org/spec.html">
    <text x="10" y="40">HTTP Spec</text>
  </a>
  <a href="decisions/adr-1.md">
    <text x="10" y="60">Local ADR</text>
  </a>
  <a href="#layer-detail">
    <text x="10" y="80">Fragment Link</text>
  </a>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)

    assert 'href="https://example.com/adr"' in sanitized
    assert 'href="http://docs.example.org/spec.html"' in sanitized
    assert 'href="decisions/adr-1.md"' in sanitized
    assert 'href="#layer-detail"' in sanitized

    # Verify rel="noopener noreferrer" was injected on <a> tags
    assert 'rel="noopener noreferrer"' in sanitized


def test_multi_board_html_viewer() -> None:
    """A 3-board bundle renders board switcher tabs, controls, and source payload."""
    boards = [
        BoardItem(
            id="root",
            label="Root Architecture",
            kind="root",
            svg='<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>',
        ),
        BoardItem(
            id="layer-storage",
            label="Storage Layer",
            kind="layer",
            svg='<svg xmlns="http://www.w3.org/2000/svg"><circle r="5"/></svg>',
        ),
        BoardItem(
            id="step-deploy",
            label="Deploy Step",
            kind="step",
            svg='<svg xmlns="http://www.w3.org/2000/svg"><line x1="0" y1="0" x2="1" y2="1"/></svg>',
        ),
    ]
    bundle = BoardBundle(
        schema_version=1,
        source_d2="root -> storage\nstorage -> deploy",
        style="sketch",
        layout="elk",
        boards=boards,
    )

    html = render_viewer_html(bundle, title="Multi Board Test")

    # CSP meta tag
    assert f'<meta http-equiv="Content-Security-Policy" content="{CSP_HEADER}">' in html

    # Board switcher tabs for all 3 boards
    assert "Root Architecture" in html
    assert "Storage Layer" in html
    assert "Deploy Step" in html
    assert 'data-board-id="root"' in html
    assert 'data-board-id="layer-storage"' in html
    assert 'data-board-id="step-deploy"' in html

    # Pan/zoom and stage elements
    assert 'id="viewport"' in html
    assert 'id="stage"' in html
    assert "zoom-in" in html or "Zoom In" in html or "+" in html
    assert "zoom-out" in html or "Zoom Out" in html or "-" in html
    assert "reset" in html or "Reset" in html

    # Theme toggle
    assert "theme-toggle" in html or "data-theme" in html or "Theme" in html

    # Copy and download controls
    assert "copy" in html.lower()
    assert "download" in html.lower()

    # Source payload embedded
    assert "root -> storage" in html


def test_single_board_html_viewer() -> None:
    """Single-board bundle renders viewer without multi-board tab overhead."""
    bundle_dict = {
        "schema_version": 1,
        "source_d2": "a -> b",
        "style": "clean",
        "layout": "dagre",
        "boards": [
            {
                "id": "root",
                "label": "Single Board",
                "kind": "root",
                "svg": '<svg xmlns="http://www.w3.org/2000/svg"><rect width="20" height="20"/></svg>',
            }
        ],
    }

    html = render_viewer_html(bundle_dict, title="Single Board")
    assert "<title>Single Board</title>" in html
    assert CSP_HEADER in html
    assert "a -&gt; b" in html or "a -> b" in html


def test_atomic_private_write(tmp_path: Path) -> None:
    """AV-7: write_html_atomic writes file mode 0600 atomically with zero leftover temp files."""
    target_file = tmp_path / "diagram.html"
    content = "<!DOCTYPE html><html><head></head><body>D2 Viewer</body></html>"

    res_path = write_html_atomic(target_file, content)
    assert res_path == target_file
    assert target_file.is_file()
    assert target_file.read_text(encoding="utf-8") == content

    # Mode 0600 check (owner read/write only)
    file_mode = target_file.stat().st_mode & 0o777
    assert file_mode == 0o600, f"Expected 0600, got {oct(file_mode)}"

    # Ensure zero leftover temporary files
    files = list(tmp_path.iterdir())
    assert len(files) == 1
    assert files[0] == target_file


def test_atomic_write_creates_parent_dir_mode_0700(tmp_path: Path) -> None:
    """write_html_atomic creates missing parent directory with mode 0700."""
    nested_dir = tmp_path / "nested" / "viewer"
    target_file = nested_dir / "view.html"

    write_html_atomic(target_file, "<h1>Hello</h1>")
    assert target_file.is_file()
    assert (nested_dir.stat().st_mode & 0o777) == 0o700


# === Adversarial (Negative) Tests ===


def test_xss_and_foreignobject_stripped() -> None:
    """AV-3: <script>, on* event handlers, and <foreignObject> are stripped."""
    svg_in = """<svg xmlns="http://www.w3.org/2000/svg">
  <script>alert('xss')</script>
  <rect x="0" y="0" width="10" height="10" onclick="alert(1)" onload="alert(2)" onmouseover="alert(3)"/>
  <foreignObject width="100" height="100">
    <body xmlns="http://www.w3.org/1999/xhtml">
      <img src="x" onerror="alert(4)"/>
    </body>
  </foreignObject>
  <iframe src="https://evil.example"></iframe>
  <object data="evil.swf"></object>
  <embed src="evil.swf"/>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)

    assert "script" not in sanitized.lower()
    assert "foreignobject" not in sanitized.lower()
    assert "onclick" not in sanitized.lower()
    assert "onload" not in sanitized.lower()
    assert "onmouseover" not in sanitized.lower()
    assert "onerror" not in sanitized.lower()
    assert "iframe" not in sanitized.lower()
    assert "object" not in sanitized.lower()
    assert "embed" not in sanitized.lower()
    assert "alert" not in sanitized


def test_unsafe_uri_schemes_blocked() -> None:
    """AV-3: javascript:, file:, data:text/html, path traversal, and remote images blocked."""
    svg_in = """<svg xmlns="http://www.w3.org/2000/svg">
  <a href="javascript:alert(1)"><text>JS Link</text></a>
  <a href="file:///etc/passwd"><text>File Link</text></a>
  <a href="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=="><text>Data HTML</text></a>
  <a href="/etc/passwd"><text>Root Absolute</text></a>
  <a href="../secret.md"><text>Parent Traversal</text></a>
  <a href="sub/../../escape.md"><text>Nested Traversal</text></a>
  <a href="//evil.example/phish"><text>Protocol Relative</text></a>
  <a href="vbscript:msgbox(1)"><text>VBScript</text></a>
  <image href="https://evil.example/a.png" width="10" height="10"/>
  <image href="file:///tmp/leak.png" width="10" height="10"/>
  <image href="data:text/html;base64,PHNjcmlwdD4=" width="10" height="10"/>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)

    # Check unsafe links have href stripped
    assert "javascript:" not in sanitized.lower()
    assert "file:" not in sanitized.lower()
    assert "data:text/html" not in sanitized.lower()
    assert "etc/passwd" not in sanitized
    assert "secret.md" not in sanitized
    assert "escape.md" not in sanitized
    assert "evil.example" not in sanitized
    assert "vbscript:" not in sanitized.lower()

    # External or non-image data URI <image> tags are completely removed
    assert "<image" not in sanitized


def test_external_css_url_and_import_stripped() -> None:
    """AV-3: External CSS url() and @import are stripped; safe font WOFF survives."""
    svg_in = f"""<svg xmlns="http://www.w3.org/2000/svg">
  <defs>
    <style type="text/css"><![CDATA[
      @import url("https://evil.example/a.css");
      @import 'https://evil.example/b.css';
      .x {{ background: url("https://evil.example/t.png"); }}
      .y {{ behavior: expression(alert(1)); }}
      .z {{ color: javascript:alert(2); }}
      @font-face {{
        font-family: 'SafeFont';
        src: url("data:application/font-woff;base64,{SAMPLE_WOFF_BASE64}");
      }}
      .clip {{ clip-path: url(#my-clip); }}
    ]]></style>
  </defs>
</svg>"""

    sanitized = sanitize_d2_svg(svg_in)

    assert "@import" not in sanitized
    assert "evil.example" not in sanitized
    assert "expression" not in sanitized.lower()
    assert "javascript:" not in sanitized.lower()

    # Legitimate data font and fragment URL survive
    assert SAMPLE_WOFF_BASE64 in sanitized
    assert "url(#my-clip)" in sanitized or "url('#my-clip')" in sanitized or 'url("#my-clip")' in sanitized


def test_symlink_overwrite_refused(tmp_path: Path) -> None:
    """AV-7: write_html_atomic raises ViewerError if target path is a symlink."""
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("precious data", encoding="utf-8")

    link_target = tmp_path / "symlink.html"
    os.symlink(secret_file, link_target)

    with pytest.raises(ViewerError, match="symlink"):
        write_html_atomic(link_target, "<p>overwritten</p>")

    # The target of the symlink must be untouched
    assert secret_file.read_text(encoding="utf-8") == "precious data"


def test_symlink_parent_dir_refused(tmp_path: Path) -> None:
    """AV-7: write_html_atomic raises ViewerError if target directory is a symlink."""
    real_dir = tmp_path / "real_dir"
    real_dir.mkdir(mode=0o700)

    sym_dir = tmp_path / "sym_dir"
    os.symlink(real_dir, sym_dir)

    target_file = sym_dir / "test.html"

    with pytest.raises(ViewerError, match="symlink"):
        write_html_atomic(target_file, "<p>content</p>")


def test_script_breakout_injection_in_source_d2() -> None:
    """Hostile source_d2 containing </script> breakout cannot inject into HTML."""
    hostile_d2 = 'x: "</script><script>alert(\'pwned\')</script>"'
    bundle = BoardBundle(
        schema_version=1,
        source_d2=hostile_d2,
        style="sketch",
        layout="elk",
        boards=[BoardItem(id="root", label="Root", kind="root", svg='<svg xmlns="http://www.w3.org/2000/svg"/>')],
    )

    html = render_viewer_html(bundle, title="Hostile Source")

    # Raw unescaped </script><script> must NOT appear inside <script> tags
    # If JSON is used, it should escape '<' as \u003c
    assert "</script><script>alert('pwned')</script>" not in html

    # The payload can be parsed back losslessly by searching for JSON data script
    start_tag = 'id="d2-source-data" type="application/json">'
    assert start_tag in html
    payload_raw = html.split(start_tag, 1)[1].split("</script>", 1)[0]
    data = json.loads(payload_raw)
    assert data["source"] == hostile_d2


def test_script_breakout_injection_in_board_labels_and_title() -> None:
    """Hostile board label and title containing script tags are safely HTML-escaped."""
    hostile_label = '"><script>alert("label-xss")</script>'
    hostile_title = '<script>alert("title-xss")</script>'

    bundle = BoardBundle(
        schema_version=1,
        source_d2="a -> b",
        style="sketch",
        layout="elk",
        boards=[
            BoardItem(id="root", label=hostile_label, kind="root", svg='<svg xmlns="http://www.w3.org/2000/svg"/>'),
            BoardItem(id="layer", label="Layer", kind="layer", svg='<svg xmlns="http://www.w3.org/2000/svg"/>'),
        ],
    )

    html = render_viewer_html(bundle, title=hostile_title)

    # Executable scripts are not injected
    assert '<script>alert("label-xss")</script>' not in html
    assert '<script>alert("title-xss")</script>' not in html
    # They are properly escaped
    assert "&lt;script&gt;alert(&quot;label-xss&quot;)&lt;/script&gt;" in html
    assert "&lt;script&gt;alert(&quot;title-xss&quot;)&lt;/script&gt;" in html


def test_invalid_svg_raises_viewer_error() -> None:
    """sanitize_d2_svg raises ViewerError on malformed XML or non-SVG root element."""
    with pytest.raises(ViewerError, match="XML"):
        sanitize_d2_svg("not xml at all")

    with pytest.raises(ViewerError, match="XML"):
        sanitize_d2_svg("<svg><unclosed></svg>")

    with pytest.raises(ViewerError, match=r"(?i)root"):
        sanitize_d2_svg('<?xml version="1.0"?><div xmlns="http://www.w3.org/1999/xhtml">hello</div>')


def test_atomic_private_write_with_string_path_and_overwrite(tmp_path: Path) -> None:
    """write_html_atomic accepts string paths and safely overwrites existing regular files."""
    target_str = str(tmp_path / "overwrite.html")
    write_html_atomic(target_str, "<p>Initial</p>")
    assert Path(target_str).read_text(encoding="utf-8") == "<p>Initial</p>"

    # Overwrite
    write_html_atomic(target_str, "<p>Updated</p>")
    assert Path(target_str).read_text(encoding="utf-8") == "<p>Updated</p>"
    assert (Path(target_str).stat().st_mode & 0o777) == 0o600


def test_case_insensitive_tag_and_attribute_sanitization() -> None:
    """Sanitizer handles mixed-case prohibited tags and event attributes."""
    svg_in = """<svg xmlns="http://www.w3.org/2000/svg">
  <SCRIPT>alert(1)</SCRIPT>
  <FOREIGNObject width="10"><BODY><IMG SRC="x" ONERROR="alert(2)"/></BODY></FOREIGNObject>
  <rect width="10" height="10" ONCLICK="alert(3)" ONLOAD="alert(4)"/>
  <defs>
    <STYLE type="text/css"><![CDATA[
      @IMPORT url("https://evil.example/a.css");
      .cls { behavior: EXPRESSION(alert(5)); color: JAVASCRIPT:alert(6); }
    ]]></STYLE>
  </defs>
</svg>"""
    sanitized = sanitize_d2_svg(svg_in)
    assert "script" not in sanitized.lower()
    assert "foreignobject" not in sanitized.lower()
    assert "onclick" not in sanitized.lower()
    assert "onload" not in sanitized.lower()
    assert "onerror" not in sanitized.lower()
    assert "import" not in sanitized.lower()
    assert "expression" not in sanitized.lower()
    assert "javascript" not in sanitized.lower()


def test_case_insensitive_href_and_style_sanitization() -> None:
    """Case-variant HREF/XLINK:HREF on <a>, ONCLICK, and STYLE on <rect> are sanitized."""
    # 1. <a HREF="javascript:alert(1)"><text>x</text></a> -> stripped
    svg_a_href = '<svg xmlns="http://www.w3.org/2000/svg"><a HREF="javascript:alert(1)"><text>x</text></a></svg>'
    sanitized_a = sanitize_d2_svg(svg_a_href)
    assert "javascript" not in sanitized_a.lower()
    assert "href" not in sanitized_a.lower()
    assert "<text>x</text>" in sanitized_a

    # 2. <a XLINK:HREF="javascript:alert(2)"><text>x</text></a> -> stripped
    svg_xlink = (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        'xmlns:XLINK="http://www.w3.org/1999/xlink"><a XLINK:HREF="javascript:alert(2)"><text>x</text></a></svg>'
    )
    sanitized_xlink = sanitize_d2_svg(svg_xlink)
    assert "javascript" not in sanitized_xlink.lower()
    assert "alert(2)" not in sanitized_xlink
    assert "href" not in sanitized_xlink.lower()

    # 3. <a HrEf="https://example.com/doc"><text>ok</text></a> -> canonical lowercase href + rel="noopener noreferrer"
    svg_href_ok = '<svg xmlns="http://www.w3.org/2000/svg"><a HrEf="https://example.com/doc"><text>ok</text></a></svg>'
    sanitized_ok = sanitize_d2_svg(svg_href_ok)
    assert 'href="https://example.com/doc"' in sanitized_ok
    assert 'rel="noopener noreferrer"' in sanitized_ok
    assert "HrEf" not in sanitized_ok

    # 4. <rect ONCLICK="alert(1)" STYLE="background:url(https://evil.example/x.png)"/> -> stripped
    svg_rect = (
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<rect ONCLICK="alert(1)" STYLE="background:url(https://evil.example/x.png)"/>'
        '</svg>'
    )
    sanitized_rect = sanitize_d2_svg(svg_rect)
    assert "onclick" not in sanitized_rect.lower()
    assert "alert" not in sanitized_rect
    assert "evil.example" not in sanitized_rect
    assert "style" not in sanitized_rect.lower()


def test_empty_bundle_raises_viewer_error() -> None:
    """render_viewer_html raises ViewerError when bundle has no boards."""
    bundle = BoardBundle(
        schema_version=1,
        source_d2="x",
        style="sketch",
        layout="elk",
        boards=[],
    )
    with pytest.raises(ViewerError, match="at least one board"):
        render_viewer_html(bundle)


# === Live real-D2 optional fixture test ===


@pytest.mark.skipif(
    shutil.which("d2") is None and shutil.which("nix") is None,
    reason="Neither d2 nor nix is available for live compilation test",
)
def test_real_d2_sketch_bundle_preservation() -> None:
    """Compile real D2 sketch diagram with --bundle and verify fonts survive sanitizer."""
    d2_cmd = [shutil.which("d2")] if shutil.which("d2") else ["nix", "run", "nixpkgs#d2", "--"]
    compile_cmd = d2_cmd + ["--sketch", "--bundle", "--theme", "0", "--dark-theme", "200", "-", "-"]

    proc = subprocess.run(
        compile_cmd,
        input="user -> app: authenticate\napp -> db: query",
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert proc.returncode == 0, f"d2 compile failed: {proc.stderr}"
    raw_svg = proc.stdout

    # Sanitize SVG
    sanitized = sanitize_d2_svg(raw_svg)

    # Verify WOFF font survives
    assert "data:application/font-woff" in sanitized or "data:font/" in sanitized
    assert "@font-face" in sanitized
    assert "<svg" in sanitized
    assert "</svg>" in sanitized
