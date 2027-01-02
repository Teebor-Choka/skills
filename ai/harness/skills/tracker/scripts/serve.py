#!/usr/bin/env python3
"""Serve the build map on loopback and reload it when the state file changes.

usage: serve.py [--state FILE] [--port N]

The state file is JSON: {"asof", "lead", "foot", "units": [...], "target": {...}}. The unit and
target fields are the ones in SKILL.md. The server fills the template's data block from the file on
every request, so the template is never edited. The served page polls /version every 3 seconds and
reloads when the state changes. It keeps the selected unit and the scroll position across reloads.
Python 3 standard library only. It binds 127.0.0.1 and reads no other file than the template and the
state file.
"""
import argparse
import hashlib
import http.server
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "assets", "tracker.html")

INJECT = """<script>(function () {
  var V = %s, K = "tracker-sel", S = "tracker-scroll";
  function unitOf(g) {
    var t = g.querySelectorAll("text");
    for (var i = 0; i < t.length; i++) if (/^[A-Za-z0-9]{1,4}$/.test(t[i].textContent)) return t[i].textContent;
    return null;
  }
  document.addEventListener("click", function (e) {
    var g = e.target.closest && e.target.closest("svg g[tabindex]");
    try {
      if (g) sessionStorage.setItem(K, unitOf(g) || "");
      else if (e.target.closest && e.target.closest("svg")) sessionStorage.removeItem(K);
    } catch (x) {}
  }, true);
  window.addEventListener("scroll", function () {
    try { sessionStorage.setItem(S, JSON.stringify([scrollX, scrollY])); } catch (x) {}
  }, { passive: true });
  window.addEventListener("load", function () {
    try {
      var id = sessionStorage.getItem(K);
      if (id) document.querySelectorAll("svg g[tabindex]").forEach(function (g) {
        if (unitOf(g) === id) g.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      });
      var s = JSON.parse(sessionStorage.getItem(S) || "null");
      if (s) scrollTo(s[0], s[1]);
    } catch (x) {}
  });
  setInterval(function () {
    fetch("/version", { cache: "no-store" }).then(function (r) { return r.text(); })
      .then(function (v) { if (v && v !== V) location.reload(); }).catch(function () {});
  }, 3000);
})();</script>"""


def js(value):
    return json.dumps(value, ensure_ascii=False, indent=2).replace("\n", "\n  ")


def tidy(units, target):
    """Make the map readable without changing its meaning: drop a dependency that another
    dependency of the same unit already implies (transitive reduction), then order the units inside
    each wave by the average position of what they depend on, to cut crossing lines."""
    by = {u["id"]: u for u in units}
    reach = {}

    def up(i):
        if i not in reach:
            reach[i] = set()
            for d in by[i].get("dep", []):
                reach[i] |= {d} | up(d)
        return reach[i]

    for u in units + [target]:
        deps = u.get("dep", [])
        u["dep"] = [d for d in deps if not any(d != o and d in up(o) for o in deps)]
    waves = {}
    for u in units:
        waves.setdefault(u["w"], []).append(u)
    order = sorted(waves)
    kids = {u["id"]: [] for u in units}
    for u in units:
        for d in u["dep"]:
            kids[d].append(u["id"])
    tgt = target["id"]
    pos = {}

    def settle():
        for w in order:
            for i, u in enumerate(waves[w]):
                pos[u["id"]] = (i + 0.5) / len(waves[w])
        pos[tgt] = 0.5

    def bary(ids, fallback):
        vals = [pos[i] for i in ids if i in pos]
        return sum(vals) / len(vals) if vals else fallback

    def y_at(p, q, x):
        return pos[p] + (pos[q] - pos[p]) * (x - col_of[p]) / (col_of[q] - col_of[p])

    def crossings():
        col = col_of
        edges = [(d, u["id"]) for u in units + [target] for d in u["dep"]]
        n = 0
        for i, (a1, b1) in enumerate(edges):
            for a2, b2 in edges[i + 1:]:
                lo, hi = max(col[a1], col[a2]), min(col[b1], col[b2])
                if lo > hi:
                    continue

                def y(p, q, x):
                    return pos[p] + (pos[q] - pos[p]) * (x - col[p]) / (col[q] - col[p])

                if (y(a1, b1, lo) - y(a2, b2, lo)) * (y(a1, b1, hi) - y(a2, b2, hi)) < 0:
                    n += 1
        for a1, b1 in edges:  # a line through the middle waves must keep clear of their units
            for x in range(col[a1] + 1, col[b1]):
                for u in waves.get(x, []):
                    gap = 0.5 / len(waves[x])
                    if abs(y_at(a1, b1, x) - pos[u["id"]]) < gap * 0.9:
                        n += 3
        return n

    col_of = {u["id"]: u["w"] for u in units}
    col_of[tgt] = order[-1] + 1
    settle()
    for w in order:  # start: by what each unit depends on
        waves[w].sort(key=lambda u: (bary(u["dep"], 0.5), u["id"]))
        settle()
    best, best_n = {w: list(waves[w]) for w in order}, crossings()
    for _ in range(8):  # sweep down on dependencies, then up on dependents
        for w in order:
            waves[w].sort(key=lambda u: (bary(u["dep"], pos[u["id"]]), u["id"]))
            settle()
        for w in reversed(order):
            waves[w].sort(key=lambda u: (bary(kids[u["id"]] + ([tgt] if tgt in [] else []), pos[u["id"]]), u["id"]))
            settle()
        n = crossings()
        if n < best_n:
            best, best_n = {w: list(waves[w]) for w in order}, n
    waves = best
    settle()
    improved = True
    while improved:  # swap neighbours while that removes crossings
        improved = False
        for w in order:
            col = waves[w]
            for i in range(len(col) - 1):
                before = crossings()
                col[i], col[i + 1] = col[i + 1], col[i]
                settle()
                if crossings() < before:
                    improved = True
                else:
                    col[i], col[i + 1] = col[i + 1], col[i]
                    settle()
    return [u for w in sorted(waves) for u in waves[w]], target


def render(state_path):
    with open(state_path) as f:
        st = json.load(f)
    st["units"], st["target"] = tidy(st["units"], st["target"])
    block = "  var ASOF = %s;\n  var LEAD =\n    %s;\n  var FOOT =\n    %s;\n  var U = %s;\n  var TARGET = %s;\n" % (
        json.dumps(st["asof"]), json.dumps(st["lead"]), json.dumps(st["foot"]), js(st["units"]), js(st["target"]))
    with open(TEMPLATE) as f:
        lines = f.read().split("\n")
    a = next(i for i, l in enumerate(lines) if l.startswith("  var ASOF"))
    b = next(i for i, l in enumerate(lines) if l.startswith("  var LABEL"))
    html = "\n".join(lines[:a]) + "\n" + block + "\n".join(lines[b:])
    version = hashlib.sha1(json.dumps(st, sort_keys=True).encode()).hexdigest()[:12]
    script = INJECT % json.dumps(version)
    html = html.replace("</body>", script + "</body>") if "</body>" in html else html + "\n" + script + "\n"
    return html, version


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--state", default="build-map.json")
    p.add_argument("--port", type=int, default=8766)
    args = p.parse_args()
    state = os.path.abspath(args.state)

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            try:
                html, version = render(state)
                body, kind = (version, "text/plain") if self.path.startswith("/version") else (html, "text/html; charset=utf-8")
                data = body.encode()
                self.send_response(200)
            except Exception as e:  # a bad state file shows as an error, the server stays up
                data, kind = ("state error: %s" % e).encode(), "text/plain"
                self.send_response(500)
            self.send_header("Content-Type", kind)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    print("build map: http://127.0.0.1:%d/ (state %s)" % (args.port, state), flush=True)
    http.server.ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
