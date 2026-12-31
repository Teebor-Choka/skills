#!/usr/bin/env python3
"""Lint for interactive-plan: the page template, a content file, a threads sidecar.

  lint.py template [FILE]   default: assets/template.html
  lint.py content FILE
  lint.py threads FILE
  lint.py all               the shipped template, sample content and every example

Prints one problem per line and exits 1 when there are any. Python 3 standard library only.
"""
import json
import pathlib
import re
import sys

SKILL = pathlib.Path(__file__).resolve().parent.parent

CONTENT_SCHEMA = "interactive-plan/content/1"
THREADS_SCHEMA = "interactive-plan/threads/1"
SECTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
TONES = {"t1", "t2", "t3", "warn", "ok", "deny"}

# ---- template -------------------------------------------------------------------------------

ALLOWED_HOSTS = {"fonts.googleapis.com", "fonts.gstatic.com", "www.w3.org"}
NEUTRAL = re.compile(r"claude|anthropic|codex|opencode|openai", re.I)
SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-[A-Za-z0-9]{20,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"),
]
BANNED_JS = ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function(")
TOKEN_RE = re.compile(r"(--[a-z0-9-]+)\s*:\s*([^;]+);")


def _blocks(text):
    light = re.search(r":root\s*\{([^}]*)\}", text)
    media = re.search(
        r'prefers-color-scheme:\s*dark\)\s*\{\s*:root:not\(\[data-theme="light"\]\)\s*\{([^}]*)\}', text)
    explicit = re.search(r':root\[data-theme="dark"\]\s*\{([^}]*)\}', text)
    return (light.group(1) if light else None, media.group(1) if media else None,
            explicit.group(1) if explicit else None)


def lint_template(text):
    errs = []
    for m in re.finditer(r"https?://([A-Za-z0-9.-]+)", text):
        host = m.group(1).lower()
        if host not in ALLOWED_HOSTS:
            errs.append(f"external host not allowed: {host}")
    if re.search(r"<script[^>]*\ssrc\s*=", text, re.I):
        errs.append("external script: inline every script")
    for m in re.finditer(r"<link\b[^>]*>", text, re.I):
        if "fonts.googleapis.com" not in m.group(0):
            errs.append(f"link other than Google Fonts: {m.group(0)[:60]}")
    for word in BANNED_JS:
        if word in text:
            errs.append(f"banned construct: {word}")
    for rx in SECRETS:
        if rx.search(text):
            errs.append("secret-like string in template")
    hit = NEUTRAL.search(text)
    if hit:
        errs.append(f"agent-neutral rule: template names a specific harness ({hit.group(0)})")

    light, media, explicit = _blocks(text)
    if light is None or media is None or explicit is None:
        errs.append("theme: need :root, the prefers-color-scheme dark block and :root[data-theme=\"dark\"]")
    else:
        light_tokens = dict(TOKEN_RE.findall(light))
        for name, block in (("media dark block", media), ("explicit dark block", explicit)):
            dark_tokens = dict(TOKEN_RE.findall(block))
            for tok in dark_tokens:
                if tok not in light_tokens:
                    errs.append(f"theme token {tok} is only defined in the {name}")
            for tok, val in light_tokens.items():
                if re.match(r"\s*(#|rgb|hsl)", val) and tok not in dark_tokens:
                    errs.append(f"theme token {tok} has no value in the {name}")
            if "color-scheme: dark" not in block:
                errs.append(f"{name} lacks color-scheme: dark")
    body = re.search(r"body\s*\{[^}]*?background:\s*([^;]+);", text)
    if not body or not body.group(1).strip().startswith("var("):
        errs.append("body background must come from a theme token")
    if "<title>" not in text:
        errs.append("missing <title>")
    if 'name="viewport"' not in text:
        errs.append("missing viewport meta")
    if "prefers-reduced-motion" not in text:
        errs.append("missing prefers-reduced-motion rule")
    if 'name="referrer"' not in text:
        errs.append("missing referrer meta")
    return errs


# ---- content --------------------------------------------------------------------------------

BLOCK_KEYS = {
    "p": {"text"},
    "list": {"items", "ordered"},
    "cards": {"items"},
    "table": {"columns", "rows", "idColumn", "groups"},
    "diagram": {"svg", "caption", "label"},
    "note": {"text", "tone"},
    "callout": {"kind", "title", "items"},
}
COMMON_BLOCK_KEYS = {"type", "id", "heading"}
CARD_KEYS = {"title", "subtitle", "tone", "bullets"}
LINK_RE = re.compile(r"\]\(([^)]*)\)")
UNSAFE_SVG = [
    (re.compile(r"<\s*(script|foreignObject|style|image|use|a|iframe|object|embed|animate|set)\b", re.I),
     "svg element not allowed"),
    (re.compile(r"\son[a-z]+\s*=", re.I), "svg event handler"),
    (re.compile(r"javascript:", re.I), "svg javascript: url"),
    (re.compile(r"href\s*=", re.I), "svg href"),
    (re.compile(r"data:", re.I), "svg data: url"),
]


def _str(v, hi, name, errs, lo=0):
    if not isinstance(v, str):
        errs.append(f"{name} must be a string")
        return False
    if not lo <= len(v) <= hi:
        errs.append(f"{name} must be {lo}-{hi} characters")
        return False
    for link in LINK_RE.findall(v):
        if not link.startswith("https://"):
            errs.append(f"{name} has a link that is not https: {link[:40]}")
    return True


def _tone(v, name, errs):
    if v is not None and v not in TONES:
        errs.append(f"{name}: unknown tone {v!r}")


def _keys(obj, allowed, name, errs):
    for k in obj:
        if k not in allowed:
            errs.append(f"{name}: unknown key {k!r}")


def _lint_block(b, where, errs):
    if not isinstance(b, dict):
        errs.append(f"{where}: block must be an object")
        return
    t = b.get("type")
    if t not in BLOCK_KEYS:
        errs.append(f"{where}: unknown block type {t!r}")
        return
    _keys(b, COMMON_BLOCK_KEYS | BLOCK_KEYS[t], where, errs)
    if "id" in b and not (isinstance(b["id"], str) and SECTION_RE.match(b["id"])):
        errs.append(f"{where}: bad block id")
    if "heading" in b:
        _str(b["heading"], 120, f"{where}.heading", errs, 1)

    if t in ("p", "note"):
        _str(b.get("text"), 4000, f"{where}.text", errs, 1)
        if t == "note":
            _tone(b.get("tone"), where, errs)
    elif t == "list":
        items = b.get("items")
        if not isinstance(items, list) or not items:
            errs.append(f"{where}.items must be a non-empty list")
        else:
            for i, it in enumerate(items):
                _str(it, 1000, f"{where}.items[{i}]", errs, 1)
        if "ordered" in b and not isinstance(b["ordered"], bool):
            errs.append(f"{where}.ordered must be a boolean")
    elif t == "callout":
        if b.get("kind") not in ("decided", "open"):
            errs.append(f"{where}.kind must be decided or open")
        _str(b.get("title"), 120, f"{where}.title", errs, 1)
        items = b.get("items")
        if not isinstance(items, list) or not items:
            errs.append(f"{where}.items must be a non-empty list")
        else:
            for i, it in enumerate(items):
                _str(it, 1000, f"{where}.items[{i}]", errs, 1)
    elif t == "cards":
        items = b.get("items")
        if not isinstance(items, list) or not items:
            errs.append(f"{where}.items must be a non-empty list")
            return
        for i, c in enumerate(items):
            w = f"{where}.items[{i}]"
            if not isinstance(c, dict):
                errs.append(f"{w} must be an object")
                continue
            _keys(c, CARD_KEYS, w, errs)
            _str(c.get("title"), 120, f"{w}.title", errs, 1)
            if "subtitle" in c:
                _str(c["subtitle"], 200, f"{w}.subtitle", errs)
            _tone(c.get("tone"), w, errs)
            for j, bl in enumerate(c.get("bullets", [])):
                _str(bl, 500, f"{w}.bullets[{j}]", errs, 1)
    elif t == "table":
        cols, rows = b.get("columns"), b.get("rows")
        if not isinstance(cols, list) or not cols:
            errs.append(f"{where}.columns must be a non-empty list")
            return
        for i, c in enumerate(cols):
            _str(c, 80, f"{where}.columns[{i}]", errs, 1)
        groups = b.get("groups", {})
        if not isinstance(groups, dict):
            errs.append(f"{where}.groups must be an object")
            groups = {}
        if not isinstance(rows, list) or not rows:
            errs.append(f"{where}.rows must be a non-empty list")
            return
        for i, r in enumerate(rows):
            w = f"{where}.rows[{i}]"
            if not isinstance(r, dict):
                errs.append(f"{w} must be an object")
                continue
            _keys(r, {"cells", "group"}, w, errs)
            cells = r.get("cells")
            if not isinstance(cells, list) or len(cells) != len(cols):
                errs.append(f"{w}: needs {len(cols)} cells")
            else:
                for j, cell in enumerate(cells):
                    _str(cell, 500, f"{w}.cells[{j}]", errs)
            if "group" in r and r["group"] not in groups:
                errs.append(f"{w}: group {r['group']!r} is not declared in groups")
    elif t == "diagram":
        svg = b.get("svg")
        if not isinstance(svg, str) or not svg.lstrip().startswith("<svg"):
            errs.append(f"{where}.svg must be an inline <svg> string")
        else:
            if len(svg) > 60000:
                errs.append(f"{where}.svg is over 60000 characters")
            if not re.search(r"<svg\b[^>]*\sviewBox=", svg):
                errs.append(f"{where}.svg needs a viewBox (attribute names are case sensitive), or it renders clipped")
            for rx, msg in UNSAFE_SVG:
                if rx.search(svg):
                    errs.append(f"{where}: {msg}")
        for k in ("caption", "label"):
            if k in b:
                _str(b[k], 500, f"{where}.{k}", errs)


def lint_content(obj):
    errs = []
    if not isinstance(obj, dict):
        return ["content must be a JSON object"]
    _keys(obj, {"schema", "title", "subtitle", "status", "sections"}, "content", errs)
    if obj.get("schema") != CONTENT_SCHEMA:
        errs.append(f"schema must be {CONTENT_SCHEMA}")
    _str(obj.get("title"), 160, "title", errs, 1)
    if "subtitle" in obj:
        _str(obj["subtitle"], 600, "subtitle", errs)
    st = obj.get("status")
    if st is not None:
        if not isinstance(st, dict):
            errs.append("status must be an object")
        else:
            _keys(st, {"label", "tone"}, "status", errs)
            _str(st.get("label"), 80, "status.label", errs, 1)
            _tone(st.get("tone"), "status", errs)
    sections = obj.get("sections")
    if not isinstance(sections, list) or not sections:
        errs.append("sections must be a non-empty list")
        return errs
    seen = set()
    for i, s in enumerate(sections):
        w = f"sections[{i}]"
        if not isinstance(s, dict):
            errs.append(f"{w} must be an object")
            continue
        _keys(s, {"id", "title", "blocks"}, w, errs)
        sid = s.get("id")
        if not isinstance(sid, str) or not SECTION_RE.match(sid) or sid.startswith("_"):
            errs.append(f"{w}: id must match [A-Za-z0-9_.-]{{1,64}} and not start with _")
        elif sid in seen:
            errs.append(f"{w}: duplicate section id {sid}")
        else:
            seen.add(sid)
        _str(s.get("title"), 120, f"{w}.title", errs, 1)
        blocks = s.get("blocks")
        if not isinstance(blocks, list):
            errs.append(f"{w}.blocks must be a list")
            continue
        for j, b in enumerate(blocks):
            _lint_block(b, f"{w}.blocks[{j}]", errs)
    return errs


# ---- threads sidecar --------------------------------------------------------------------------

THREAD_KEYS = {"id", "type", "status", "created", "anchor", "messages", "suggestion"}
ANCHOR_KEYS = {"section", "pid", "quote", "start", "end"}


def lint_threads(obj):
    errs = []
    if not isinstance(obj, dict):
        return ["threads file must be a JSON object"]
    if obj.get("schema") != THREADS_SCHEMA:
        errs.append(f"schema must be {THREADS_SCHEMA}")
    threads = obj.get("threads")
    if not isinstance(threads, list):
        return errs + ["threads must be a list"]
    seen = set()
    for i, t in enumerate(threads):
        w = f"threads[{i}]"
        if not isinstance(t, dict):
            errs.append(f"{w} must be an object")
            continue
        _keys(t, THREAD_KEYS, w, errs)
        tid = t.get("id")
        if not isinstance(tid, str) or not re.match(r"^e[0-9]{1,12}$", tid):
            errs.append(f"{w}: bad id")
        elif tid in seen:
            errs.append(f"{w}: duplicate id {tid}")
        else:
            seen.add(tid)
        if t.get("type") not in ("comment", "suggestion"):
            errs.append(f"{w}: type must be comment or suggestion")
        if t.get("status") not in ("open", "resolved"):
            errs.append(f"{w}: status must be open or resolved")
        anchor = t.get("anchor")
        if not isinstance(anchor, dict):
            errs.append(f"{w}: anchor must be an object")
        else:
            _keys(anchor, ANCHOR_KEYS, f"{w}.anchor", errs)
        msgs = t.get("messages")
        if not isinstance(msgs, list) or not msgs:
            errs.append(f"{w}: messages must be a non-empty list")
        else:
            for j, m in enumerate(msgs):
                if not isinstance(m, dict) or m.get("author") not in ("user", "agent"):
                    errs.append(f"{w}.messages[{j}]: author must be user or agent")
                elif not isinstance(m.get("text"), str):
                    errs.append(f"{w}.messages[{j}]: text must be a string")
        sg = t.get("suggestion")
        if t.get("type") == "suggestion":
            if not isinstance(sg, dict):
                errs.append(f"{w}: a suggestion thread needs a suggestion object")
            else:
                _keys(sg, {"del", "ins", "state"}, f"{w}.suggestion", errs)
                if sg.get("state") not in ("pending", "accepted", "rejected", "conflict"):
                    errs.append(f"{w}.suggestion: bad state")
        elif sg is not None:
            errs.append(f"{w}: only a suggestion thread may carry a suggestion")
    return errs


# ---- command line --------------------------------------------------------------------------------

def _report(label, errs):
    for e in errs:
        print(f"{label}: {e}")
    return 1 if errs else 0


def main(argv):
    if not argv or argv[0] not in ("template", "content", "threads", "all"):
        print(__doc__)
        return 2
    cmd = argv[0]
    rc = 0
    if cmd in ("template", "all"):
        path = pathlib.Path(argv[1]) if len(argv) > 1 and cmd == "template" else SKILL / "assets" / "template.html"
        rc |= _report(str(path), lint_template(path.read_text(encoding="utf-8")))
    if cmd == "content":
        rc |= _report(argv[1], lint_content(json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8"))))
    if cmd == "threads":
        rc |= _report(argv[1], lint_threads(json.loads(pathlib.Path(argv[1]).read_text(encoding="utf-8"))))
    if cmd == "all":
        for p in sorted((SKILL / "assets").rglob("*.json")):
            if p.name.endswith(".schema.json"):
                continue
            if p.name.endswith(".threads.json"):
                rc |= _report(str(p), lint_threads(json.loads(p.read_text(encoding="utf-8"))))
            elif p.name == "content.sample.json":
                rc |= _report(str(p), lint_content(json.loads(p.read_text(encoding="utf-8"))))
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
