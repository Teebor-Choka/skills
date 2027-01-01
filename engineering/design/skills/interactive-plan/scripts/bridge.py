#!/usr/bin/env python3
"""Loopback bridge for interactive-plan: serve a plan page, keep review threads, live-reload.

Python 3 standard library only. One file.

  bridge.py init DIR                         copy the sample content to DIR/plan.json
  bridge.py serve --content FILE             serve the page; prints one JSON line with the URL
  bridge.py events  [--run RUN] [--since N] [--wait S] [--kinds a,b] [--source page|agent]
  bridge.py watch   [--run RUN] [--since N] [--idle S]   one JSON line per page event; ends when no page is open
  bridge.py threads [--run RUN]              every review thread (the sidecar document)
  bridge.py state   [--run RUN]              latest pointer, selection, mode and typing flag
  bridge.py reply   [--run RUN] --to eN [--done] TEXT
  bridge.py suggest [--run RUN] --pid /json/pointer --find OLD --ins NEW [--nth N] [--text WHY]
  bridge.py status  [--run RUN] --state working|idle|error [TEXT]

Security model: binds 127.0.0.1 (random port, then the same port on restart so the page keeps
its saved drafts); two random per-run tokens (page, agent); Host and Origin checks; JSON bodies
capped; no outbound requests. Protocol and schemas: references/protocol.md.
"""
import argparse
import collections
import copy
import hashlib
import hmac
import http.cookies
import http.server
import importlib.util
import json
import os
import pathlib
import re
import secrets
import shutil
import signal
import socketserver
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

SCHEMA_VERSION = 1
THREADS_SCHEMA = "interactive-plan/threads/1"
MAX_BODY = 16 * 1024
RING = 1000
EPHEMERAL = ("pointer", "selection", "presence")
DURABLE = ("comment", "suggest", "reply", "resolve", "decide", "status")
ROLE_KINDS = {
    "page": ("comment", "suggest", "reply", "resolve", "decide", "pointer", "selection", "presence"),
    "agent": ("reply", "suggest", "status"),
}
ALL_KINDS = tuple(dict.fromkeys(ROLE_KINDS["page"] + ROLE_KINDS["agent"]))
AUTHOR = {"page": "user", "agent": "agent"}
MIN_EPHEMERAL_GAP = 0.05  # seconds between events of one ephemeral kind: 20 per second
TYPING_TTL = 10.0  # a typing flag the page stops refreshing expires after this many seconds
SKILL_DIR = pathlib.Path(__file__).resolve().parent.parent

SECTION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
THREAD_ID_RE = re.compile(r"^e[0-9]{1,12}$")
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
MAX_OFFSET = 1_000_000

CSP = ("default-src 'none'; script-src 'unsafe-inline'; "
       "style-src 'unsafe-inline' https://fonts.googleapis.com; "
       "font-src https://fonts.gstatic.com; connect-src 'self'; img-src data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Refused(Exception):
    """An event that is well formed but cannot be applied. Carries an HTTP status."""

    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


# ---- event validation -------------------------------------------------------------

def _text(value, lo, hi, name):
    if not isinstance(value, str):
        return f"{name} must be a string"
    if not lo <= len(value) <= hi:
        return f"{name} must be {lo}-{hi} characters"
    if CONTROL_RE.search(value):
        return f"{name} has control characters"
    return None


def _exact_keys(obj, required, name):
    extra = set(obj) - set(required)
    missing = set(required) - set(obj)
    if extra:
        return f"unknown field in {name}: {sorted(extra)[0]}"
    if missing:
        return f"missing field in {name}: {sorted(missing)[0]}"
    return None


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _anchor(anchor, suggestion):
    """Validate an anchor. Return (error, clean)."""
    if not isinstance(anchor, dict):
        return "anchor must be an object", None
    extra = set(anchor) - {"section", "pid", "quote", "start", "end"}
    if extra:
        return f"unknown field in anchor: {sorted(extra)[0]}", None
    section = anchor.get("section")
    if not isinstance(section, str) or not SECTION_RE.match(section):
        return "anchor.section must match [A-Za-z0-9_.-]{1,64}", None
    clean = {"section": section}
    if "pid" in anchor:
        err = _text(anchor["pid"], 1, 200, "anchor.pid")
        if err:
            return err, None
        if not anchor["pid"].startswith("/"):
            return "anchor.pid must be a JSON pointer starting with /", None
        clean["pid"] = anchor["pid"]
    if "quote" in anchor:
        err = _text(anchor["quote"], 0, 500, "anchor.quote")
        if err:
            return err, None
        clean["quote"] = anchor["quote"]
    has_range = "start" in anchor or "end" in anchor
    if has_range:
        s, e = anchor.get("start"), anchor.get("end")
        if "pid" not in anchor or not _is_int(s) or not _is_int(e):
            return "a range needs pid, start and end as integers", None
        if not 0 <= s <= e <= MAX_OFFSET:
            return "range must satisfy 0 <= start <= end", None
        clean["start"], clean["end"] = s, e
    if suggestion:
        if not (has_range and "quote" in anchor):
            return "a suggestion anchor needs pid, quote, start and end", None
        if len(clean["quote"]) != clean["end"] - clean["start"]:
            return "quote length must equal end - start", None
    return None, clean


def validate_event(obj, role):
    """Return (ok, error, clean). `clean` holds only validated fields."""
    if not isinstance(obj, dict):
        return False, "event must be a JSON object", None
    if obj.get("v") != SCHEMA_VERSION or isinstance(obj.get("v"), bool):
        return False, f"v must be {SCHEMA_VERSION}", None
    kind = obj.get("kind")
    if kind not in ALL_KINDS:
        return False, "unknown kind", None
    if role not in ROLE_KINDS or kind not in ROLE_KINDS[role]:
        return False, f"role {role} may not send {kind}", None

    def fail(msg):
        return False, msg, None

    if kind == "comment":
        err = _exact_keys(obj, ("v", "kind", "text", "anchor"), "comment")
        if err:
            return fail(err)
        err = _text(obj["text"], 1, 2000, "text")
        if err:
            return fail(err)
        err, anchor = _anchor(obj["anchor"], False)
        if err:
            return fail(err)
        return True, None, {"v": 1, "kind": kind, "text": obj["text"], "anchor": anchor}

    if kind == "suggest":
        extra = set(obj) - {"v", "kind", "anchor", "ins", "text"}
        if extra:
            return fail(f"unknown field in suggest: {sorted(extra)[0]}")
        if "anchor" not in obj or "ins" not in obj:
            return fail("suggest needs anchor and ins")
        err, anchor = _anchor(obj["anchor"], True)
        if err:
            return fail(err)
        err = _text(obj["ins"], 0, 2000, "ins")
        if err:
            return fail(err)
        if obj["ins"] == anchor["quote"]:
            return fail("the suggestion changes nothing")
        clean = {"v": 1, "kind": kind, "anchor": anchor, "ins": obj["ins"]}
        if "text" in obj:
            err = _text(obj["text"], 1, 2000, "text")
            if err:
                return fail(err)
            clean["text"] = obj["text"]
        return True, None, clean

    if kind == "reply":
        err = _exact_keys(obj, ("v", "kind", "to", "text"), "reply")
        if err:
            return fail(err)
        if not isinstance(obj["to"], str) or not THREAD_ID_RE.match(obj["to"]):
            return fail("to must be a thread id like e12")
        err = _text(obj["text"], 1, 4000, "text")
        if err:
            return fail(err)
        return True, None, {k: obj[k] for k in ("v", "kind", "to", "text")}

    if kind == "resolve":
        err = _exact_keys(obj, ("v", "kind", "to", "resolved"), "resolve")
        if err:
            return fail(err)
        if not isinstance(obj["to"], str) or not THREAD_ID_RE.match(obj["to"]):
            return fail("to must be a thread id like e12")
        if not isinstance(obj["resolved"], bool):
            return fail("resolved must be a boolean")
        return True, None, {k: obj[k] for k in ("v", "kind", "to", "resolved")}

    if kind == "decide":
        err = _exact_keys(obj, ("v", "kind", "to", "decision"), "decide")
        if err:
            return fail(err)
        if not isinstance(obj["to"], str) or not THREAD_ID_RE.match(obj["to"]):
            return fail("to must be a thread id like e12")
        if obj["decision"] not in ("accept", "reject"):
            return fail("decision must be accept or reject")
        return True, None, {k: obj[k] for k in ("v", "kind", "to", "decision")}

    if kind == "pointer":
        err = _exact_keys(obj, ("v", "kind", "target"), "pointer")
        if err:
            return fail(err)
        target = obj["target"]
        if not isinstance(target, dict):
            return fail("target must be an object")
        err = _exact_keys(target, ("section", "pid", "excerpt"), "target")
        if err:
            return fail(err)
        for key, hi in (("section", 64), ("pid", 200), ("excerpt", 160)):
            err = _text(target[key], 0, hi, f"target.{key}")
            if err:
                return fail(err)
        return True, None, {"v": 1, "kind": kind, "target": dict(target)}

    if kind == "selection":
        err = _exact_keys(obj, ("v", "kind", "section", "pid", "text"), "selection")
        if err:
            return fail(err)
        for key, hi in (("section", 64), ("pid", 200), ("text", 500)):
            err = _text(obj[key], 0, hi, key)
            if err:
                return fail(err)
        return True, None, {k: obj[k] for k in ("v", "kind", "section", "pid", "text")}

    if kind == "presence":
        err = _exact_keys(obj, ("v", "kind", "sharing", "visible", "typing", "mode"), "presence")
        if err:
            return fail(err)
        sharing = obj["sharing"]
        if not isinstance(sharing, dict):
            return fail("sharing must be an object")
        err = _exact_keys(sharing, ("pointer", "selection"), "sharing")
        if err:
            return fail(err)
        flags = [sharing["pointer"], sharing["selection"], obj["visible"], obj["typing"]]
        if not all(isinstance(f, bool) for f in flags):
            return fail("sharing flags, visible and typing must be booleans")
        if obj["mode"] not in ("editing", "suggesting"):
            return fail("mode must be editing or suggesting")
        return True, None, {"v": 1, "kind": kind, "sharing": dict(sharing), "visible": obj["visible"],
                            "typing": obj["typing"], "mode": obj["mode"]}

    err = _exact_keys(obj, ("v", "kind", "state", "text"), "status")
    if err:
        return fail(err)
    if obj["state"] not in ("working", "idle", "error"):
        return fail("state must be working, idle or error")
    err = _text(obj["text"], 0, 200, "text")
    if err:
        return fail(err)
    return True, None, {k: obj[k] for k in ("v", "kind", "state", "text")}


def _load_sibling(name):
    spec = importlib.util.spec_from_file_location(
        f"_plan_{name}", pathlib.Path(__file__).resolve().parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _pointer(obj, pid):
    """Resolve a JSON pointer to (container, key). Raise KeyError when it does not exist."""
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pid.split("/")[1:]]
    if not parts:
        raise KeyError(pid)
    node = obj
    for p in parts[:-1]:
        node = node[int(p)] if isinstance(node, list) else node[p]
    last = parts[-1]
    key = int(last) if isinstance(node, list) else last
    node[key]  # raises when absent
    return node, key


# ---- the bridge ---------------------------------------------------------------------

class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Bridge:
    def __init__(self, content_path, template_path=None, state_dir=None, host="127.0.0.1",
                 port=0, max_body=MAX_BODY, poll_interval=0.2):
        self.content_path = pathlib.Path(content_path).resolve()
        self.threads_path = self.content_path.with_name(self.content_path.stem + ".threads.json")
        self.template_path = pathlib.Path(template_path or SKILL_DIR / "assets" / "template.html")
        self.state_dir = pathlib.Path(state_dir or self.content_path.parent / ".plan-run")
        self.host = host
        self._want_port = port
        self.max_body = max_body
        self.poll_interval = poll_interval
        self.typing_ttl = TYPING_TTL
        self.page_token = secrets.token_urlsafe(32)
        self.agent_token = secrets.token_urlsafe(32)
        self.port = None
        self.cond = threading.Condition(threading.RLock())
        self.ring = collections.deque(maxlen=RING)
        self.seq = 0
        self.stopping = False
        self.rev = None
        self.content = None
        self.threads = []
        self.state = {"pointer": None, "selection": None, "presence": None}
        self._presence_at = 0.0
        self._page_seen = time.monotonic()   # last request with the page token (or start-up)
        self._page_conns = 0                 # open page event streams
        self._state_dirty = False
        self._last_ephemeral = {}
        self._lint = _load_sibling("lint")
        self._httpd = None
        self._threads = []

    # lifecycle
    def start(self):
        self.state_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        # Stat before the first read, here and not in the watcher thread: an edit made after this read but before
        # the thread's first tick would otherwise look like the baseline and never be noticed.
        self._start_sig = self._signature()
        err = self._read_content()
        if err:
            raise ValueError(f"content is not valid: {err}")
        self._load_threads()
        self._restore_log()
        self._httpd = self._bind()
        self.port = self._httpd.server_address[1]
        self._write_private(self.state_dir / "port", str(self.port))
        self._write_private(self.state_dir / "run.json", json.dumps({
            "v": SCHEMA_VERSION, "url": self.url, "host": self.host, "port": self.port,
            "page_token": self.page_token, "agent_token": self.agent_token,
            "content": str(self.content_path), "threads_file": str(self.threads_path),
            "events_log": str(self.state_dir / "events.jsonl"),
            "state_file": str(self.state_dir / "state.json"), "pid": os.getpid(),
        }))
        for target in (self._httpd.serve_forever, self._watch):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def _bind(self):
        handler = _make_handler(self)
        if self._want_port == 0:
            try:  # reuse the last port so the page keeps its origin, and so its saved drafts
                last = int((self.state_dir / "port").read_text(encoding="utf-8").strip())
                if last > 1023:
                    return _Server((self.host, last), handler)
            except (OSError, ValueError):
                pass
        return _Server((self.host, self._want_port), handler)

    def stop(self):
        with self.cond:
            self.stopping = True
            self.cond.notify_all()
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()
        for t in self._threads:
            t.join(2)
        try:
            (self.state_dir / "run.json").unlink()
        except FileNotFoundError:
            pass

    @property
    def url(self):
        return f"http://{self.host}:{self.port}/?t={self.page_token}"

    @staticmethod
    def _write_private(path, text):
        path = pathlib.Path(path)
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)

    # events
    def emit(self, body, source):
        """Assign id, seq, ts and source; log durable kinds; wake waiters."""
        with self.cond:
            self.seq += 1
            ev = {"v": SCHEMA_VERSION, "id": f"e{self.seq}", "seq": self.seq,
                  "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": source}
            ev.update(body)
            self.ring.append(ev)
            if ev["kind"] in DURABLE:
                with open(self.state_dir / "events.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(ev, separators=(",", ":")) + "\n")
            if ev["kind"] in EPHEMERAL:
                self.state[ev["kind"]] = ev
                self._state_dirty = True
                if ev["kind"] == "presence":
                    self._presence_at = time.monotonic()
            self.cond.notify_all()
            return ev

    def allow_ephemeral(self, kind):
        now = time.monotonic()
        with self.cond:
            if now - self._last_ephemeral.get(kind, 0.0) < MIN_EPHEMERAL_GAP:
                return False
            self._last_ephemeral[kind] = now
            return True

    def wait_events(self, since, kinds, wait, source=None):
        deadline = time.monotonic() + wait
        with self.cond:
            while True:
                evs = [e for e in self.ring if e["seq"] > since and e["kind"] in kinds
                       and (source is None or e.get("source") == source)]
                if evs or wait <= 0 or self.stopping:
                    return evs, self.seq
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], self.seq
                self.cond.wait(min(remaining, 1.0))

    def touch_page(self, delta=0):
        with self.cond:
            self._page_seen = time.monotonic()
            self._page_conns += delta

    def snapshot(self):
        with self.cond:
            presence = self.state["presence"]
            fresh = presence is not None and time.monotonic() - self._presence_at < self.typing_ttl
            return {"v": SCHEMA_VERSION, "rev": self.rev, "seq": self.seq,
                    "pointer": self.state["pointer"], "selection": self.state["selection"],
                    "presence": presence,
                    "mode": presence["mode"] if presence else "editing",
                    "typing": bool(presence and presence["typing"] and fresh),
                    "page_connections": self._page_conns,
                    "page_idle_s": 0.0 if self._page_conns else round(time.monotonic() - self._page_seen, 1)}

    def _restore_log(self):
        path = self.state_dir / "events.jsonl"
        if not path.exists():
            return
        for line in path.read_text(encoding="utf-8").splitlines()[-RING:]:
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            self.ring.append(ev)
            self.seq = max(self.seq, int(ev.get("seq", 0)))

    # threads (the sidecar)
    def threads_doc(self):
        with self.cond:
            return {"schema": THREADS_SCHEMA, "threads": copy.deepcopy(self.threads)}

    def _load_threads(self):
        if not self.threads_path.exists():
            return
        try:
            doc = json.loads(self.threads_path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise ValueError(f"{self.threads_path.name} is not valid JSON: {e}")
        problems = self._lint.lint_threads(doc)
        if problems:
            raise ValueError(f"{self.threads_path.name} is not valid: {'; '.join(problems[:3])}")
        self.threads = doc["threads"]
        for t in self.threads:
            self.seq = max(self.seq, int(t["id"][1:]))

    def _save_threads(self):
        self._write_private(self.threads_path, json.dumps(
            {"schema": THREADS_SCHEMA, "threads": self.threads}, indent=2, ensure_ascii=False) + "\n")

    def _thread(self, tid):
        for t in self.threads:
            if t["id"] == tid:
                return t
        raise Refused(404, f"unknown thread {tid}")

    def handle(self, clean, role):
        """Apply one validated event. Return the stored event. Raise Refused on a bad request."""
        kind = clean["kind"]
        author = AUTHOR[role]
        with self.cond:
            if kind in ("comment", "suggest"):
                ev = self.emit(clean, role)
                msg_text = clean.get("text", "")
                thread = {"id": ev["id"], "type": "comment" if kind == "comment" else "suggestion",
                          "status": "open", "created": ev["ts"], "anchor": clean["anchor"],
                          "messages": [{"id": ev["id"], "author": author, "ts": ev["ts"], "text": msg_text}]}
                if kind == "suggest":
                    thread["suggestion"] = {"del": clean["anchor"]["quote"], "ins": clean["ins"],
                                            "state": "pending"}
                self.threads.append(thread)
                self._save_threads()
                return ev
            if kind == "reply":
                thread = self._thread(clean["to"])
                ev = self.emit(clean, role)
                thread["messages"].append({"id": ev["id"], "author": author, "ts": ev["ts"],
                                           "text": clean["text"]})
                self._save_threads()
                return ev
            if kind == "resolve":
                thread = self._thread(clean["to"])
                thread["status"] = "resolved" if clean["resolved"] else "open"
                ev = self.emit(clean, role)
                self._save_threads()
                return ev
            if kind == "decide":
                return self._decide(clean, role)
            return self.emit(clean, role)

    def _decide(self, clean, role):
        thread = self._thread(clean["to"])
        sg = thread.get("suggestion")
        if not sg or sg["state"] != "pending":
            raise Refused(409, "that thread has no pending suggestion")
        if clean["decision"] == "accept":
            try:
                delta = self._apply_to_content(thread)
            except Refused:
                sg["state"] = "conflict"
                self._save_threads()
                raise
            self._shift_others(thread, delta)
            sg["state"] = "accepted"
        else:
            sg["state"] = "rejected"
        thread["status"] = "resolved"  # the user decided, so the user's action closes the thread
        ev = self.emit(clean, role)
        self._save_threads()
        return ev

    def _apply_to_content(self, thread):
        a, sg = thread["anchor"], thread["suggestion"]
        try:
            obj = json.loads(self.content_path.read_text(encoding="utf-8"))
            container, key = _pointer(obj, a["pid"])
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            raise Refused(409, "the text this suggestion points at no longer exists")
        s = container[key]
        if not isinstance(s, str) or s[a["start"]:a["end"]] != sg["del"]:
            raise Refused(409, "the text changed since this suggestion was made")
        container[key] = s[:a["start"]] + sg["ins"] + s[a["end"]:]
        problems = self._lint.lint_content(obj)
        if problems:
            raise Refused(409, f"the edit would make the content invalid: {problems[0]}")
        tmp = self.content_path.with_name(self.content_path.name + ".tmp")
        tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        os.replace(tmp, self.content_path)
        return len(sg["ins"]) - (a["end"] - a["start"])

    def _shift_others(self, done, delta):
        a = done["anchor"]
        for t in self.threads:
            b = t["anchor"]
            if t is done or not b or b.get("pid") != a["pid"] or "start" not in b:
                continue
            if b["end"] <= a["start"] and not (b["start"] == b["end"] == a["start"]):
                continue  # entirely before the edit
            if b["start"] >= a["end"]:
                b["start"] += delta
                b["end"] += delta
            elif t.get("suggestion") and t["suggestion"]["state"] == "pending":
                t["suggestion"]["state"] = "conflict"

    # content and live reload
    def _read_content(self):
        """Load and lint the content file. Return an error string, or None on success."""
        try:
            raw = self.content_path.read_bytes()
        except OSError as e:
            return f"cannot read content: {e.strerror}"
        try:
            obj = json.loads(raw)
        except ValueError as e:
            return f"invalid JSON: {e}"
        problems = self._lint.lint_content(obj)
        if problems:
            return "; ".join(problems[:5])
        self.content = obj
        self.rev = hashlib.sha256(raw).hexdigest()[:12]
        return None

    def _template_sig(self):
        try:
            st = self.template_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _watch(self):
        last_sig = self._start_sig
        tpl_sig = self._template_sig()
        bad_sig, bad_seen, reported = None, 0, None
        while not self.stopping:
            time.sleep(self.poll_interval)
            if self._state_dirty:
                self._state_dirty = False
                self._write_private(self.state_dir / "state.json", json.dumps(self.snapshot()))
            now_tpl = self._template_sig()
            if now_tpl != tpl_sig and now_tpl is not None:
                tpl_sig = now_tpl
                try:
                    rev = hashlib.sha256(self.template_path.read_bytes()).hexdigest()[:12]
                except OSError:
                    rev = None
                if rev:
                    self.emit({"kind": "template", "rev": rev}, "bridge")
            sig = self._signature()
            if sig == last_sig and bad_sig is None:
                continue
            old_rev = self.rev
            err = self._read_content()
            if err is None:
                last_sig, bad_sig, bad_seen, reported = sig, None, 0, None
                if self.rev != old_rev:
                    self.emit({"kind": "content", "rev": self.rev}, "bridge")
                continue
            # A half-written file looks invalid for a moment: report only if it stays that way.
            if sig != bad_sig:
                bad_sig, bad_seen = sig, 1
                continue
            bad_seen += 1
            if bad_seen >= 2 and reported != sig:
                reported = sig
                last_sig = sig
                self.emit({"kind": "content_error", "message": err[:400]}, "bridge")

    def _signature(self):
        try:
            st = self.content_path.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None


def _make_handler(bridge):
    class Handler(http.server.BaseHTTPRequestHandler):
        server_version = "plan-bridge"
        sys_version = ""

        def log_message(self, *args):  # silence: request lines carry the page token
            pass

        # ---- helpers
        def _headers_common(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")

        def _send(self, status, body=b"", ctype="application/json", extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self._headers_common()
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status, obj):
            self._send(status, json.dumps(obj, separators=(",", ":")).encode())

        def _fail(self, status, message):
            self._json(status, {"error": message})

        @property
        def _cookie_name(self):
            # Browsers share cookies across ports on one host, so the port is part of the name.
            return f"plan_t_{bridge.port}"

        def _cookie_token(self):
            raw = self.headers.get("Cookie")
            if not raw:
                return ""
            try:
                jar = http.cookies.SimpleCookie()
                jar.load(raw)
            except http.cookies.CookieError:
                return ""
            morsel = jar.get(self._cookie_name)
            return morsel.value if morsel else ""

        def _gate(self):
            """Host, Origin and token checks. Return (role, (path, query)) or (None, None).

            The token comes from the X-Plan-Token header or ?t=. A bare reload carries neither, so the
            page role also accepts the cookie set on the first visit. The cookie holds the page token
            only, so it can never grant the agent role."""
            allowed = {f"127.0.0.1:{bridge.port}", f"localhost:{bridge.port}"}
            self._via_cookie = False
            self._query_token_ok = False
            if self.headers.get("Host") not in allowed:
                self._fail(403, "bad host")
                return None, None
            origin = self.headers.get("Origin")
            if origin is not None and origin not in {f"http://{h}" for h in allowed}:
                self._fail(403, "bad origin")
                return None, None
            url = urllib.parse.urlsplit(self.path)
            query = urllib.parse.parse_qs(url.query)
            from_query = (query.get("t") or [""])[0]
            token = self.headers.get("X-Plan-Token") or from_query
            role = None
            if token and hmac.compare_digest(token, bridge.page_token):
                role = "page"
                self._query_token_ok = bool(from_query) and hmac.compare_digest(from_query, bridge.page_token)
            elif token and hmac.compare_digest(token, bridge.agent_token):
                role = "agent"
            if role is None:
                cookie = self._cookie_token()
                if cookie and hmac.compare_digest(cookie, bridge.page_token):
                    role, self._via_cookie = "page", True
            if role is None:
                self._fail(401, "missing or wrong token")
                return None, None
            if role == "page":
                bridge.touch_page()
            return role, (url.path, query)

        # ---- routes
        def do_GET(self):
            role, route = self._gate()
            if role is None:
                return
            path, query = route
            if path in ("/", "/index.html"):
                if role != "page":
                    return self._fail(403, "page token required")
                try:
                    body = bridge.template_path.read_bytes()
                except OSError:
                    return self._fail(500, "template unreadable")
                extra = {"Content-Security-Policy": CSP}
                if self._query_token_ok:
                    extra["Set-Cookie"] = f"{self._cookie_name}={bridge.page_token}; HttpOnly; SameSite=Strict; Path=/"
                return self._send(200, body, "text/html; charset=utf-8", extra)
            if path == "/content":
                return self._json(200, {"rev": bridge.rev, "content": bridge.content})
            if path == "/state":
                return self._json(200, bridge.snapshot())
            if path == "/threads":
                return self._json(200, bridge.threads_doc())
            if path == "/poll":
                return self._poll(query)
            if path == "/events":
                return self._sse(query, role)
            self._fail(404, "not found")

        def do_POST(self):
            role, route = self._gate()
            if role is None:
                return
            if route[0] not in ("/event", "/reply"):
                return self._fail(404, "not found")
            if self._via_cookie and self.headers.get("Origin") is None:
                return self._fail(403, "a cookie-authenticated request needs a same-origin Origin header")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return self._fail(415, "content type must be application/json")
            length = self.headers.get("Content-Length")
            if length is None or not length.isdigit():
                return self._fail(411, "content length required")
            if int(length) > bridge.max_body:
                return self._fail(413, f"body over {bridge.max_body} bytes")
            try:
                obj = json.loads(self.rfile.read(int(length)))
            except ValueError:
                return self._fail(400, "invalid JSON")
            if route[0] == "/reply":  # short form: {"threadId": "e3", "text": "..."}
                if not isinstance(obj, dict) or set(obj) != {"threadId", "text"}:
                    return self._fail(400, "body must be exactly threadId and text")
                obj = {"v": 1, "kind": "reply", "to": obj["threadId"], "text": obj["text"]}
            kind = obj.get("kind") if isinstance(obj, dict) else None
            if kind in ALL_KINDS and kind not in ROLE_KINDS[role]:
                return self._fail(403, f"{role} token may not send {kind}")
            ok, err, clean = validate_event(obj, role)
            if not ok:
                return self._fail(400, err)
            if clean["kind"] in EPHEMERAL and not bridge.allow_ephemeral(clean["kind"]):
                return self._send(429, b'{"error":"slow down"}', extra={"Retry-After": "1"})
            try:
                self._json(200, bridge.handle(clean, role))
            except Refused as e:
                self._fail(e.status, str(e))

        def _kinds(self, query, default):
            raw = (query.get("kinds") or [""])[0]
            return set(k for k in raw.split(",") if k) or set(default)

        def _poll(self, query):
            try:
                since = int((query.get("since") or ["0"])[0])
                wait = min(float((query.get("wait") or ["0"])[0]), 30.0)
            except ValueError:
                return self._fail(400, "since and wait must be numbers")
            source = (query.get("source") or [None])[0]
            evs, nxt = bridge.wait_events(since, self._kinds(query, DURABLE), max(wait, 0.0), source)
            self._json(200, {"events": evs, "next": nxt})

        def _sse(self, query, role):
            kinds = self._kinds(query, ALL_KINDS + ("content", "content_error", "template"))
            last = bridge.seq
            raw_last = self.headers.get("Last-Event-ID") or (query.get("since") or [""])[0]
            if raw_last.isdigit():
                last = int(raw_last)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self._headers_common()
            self.send_header("Connection", "close")
            self.end_headers()
            counted = role == "page"   # an open page stream means a tab is looking at the plan
            if counted:
                bridge.touch_page(+1)
            try:
                self.wfile.write(b": ok\n\n")
                self.wfile.flush()
                while not bridge.stopping:
                    evs, _ = bridge.wait_events(last, kinds, 5.0)   # short: a write to a closed tab fails within two beats
                    if not evs:
                        self.wfile.write(b": keepalive\n\n")
                    for ev in evs:
                        data = json.dumps(ev, separators=(",", ":"))
                        self.wfile.write(f"id: {ev['seq']}\nevent: {ev['kind']}\ndata: {data}\n\n".encode())
                        last = ev["seq"]
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return
            finally:
                if counted:
                    bridge.touch_page(-1)

    return Handler


# ---- command line --------------------------------------------------------------------

def _run_info(arg):
    candidates = [arg] if arg else [os.environ.get("PLAN_RUN"), ".plan-run"]
    for c in candidates:
        if not c:
            continue
        p = pathlib.Path(c)
        if p.is_dir():
            p = p / "run.json"
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8"))
    sys.exit("no run.json found: pass --run DIR or set PLAN_RUN")


def _http(info, method, path, body=None, wait=0):
    req = urllib.request.Request(
        f"http://{info['host']}:{info['port']}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"X-Plan-Token": info["agent_token"], "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=wait + 10) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        sys.exit(f"bridge answered {e.code}: {e.read().decode(errors='replace')}")
    except urllib.error.URLError as e:
        sys.exit(f"bridge unreachable: {e.reason}")


def _suggest_event(info, a):
    """Build a suggest event from --pid and --find by reading the content file."""
    content = json.loads(pathlib.Path(info["content"]).read_text(encoding="utf-8"))
    try:
        container, key = _pointer(content, a.pid)
    except (KeyError, IndexError, ValueError, TypeError):
        sys.exit(f"no text at {a.pid}")
    s = container[key]
    if not isinstance(s, str):
        sys.exit(f"{a.pid} is not a text field")
    hits = [m.start() for m in re.finditer(re.escape(a.find), s)] if a.find else []
    if not hits:
        sys.exit(f"{a.find!r} not found in {a.pid}")
    if len(hits) > 1 and a.nth is None:
        sys.exit(f"{a.find!r} appears more than once in {a.pid}; pass --nth N (0-based) or a longer --find")
    start = hits[a.nth or 0] if (a.nth or 0) < len(hits) else sys.exit(f"--nth {a.nth} out of range")
    sec = re.match(r"^/sections/(\d+)/", a.pid)
    section = content["sections"][int(sec.group(1))]["id"] if sec else "_page"
    ev = {"v": 1, "kind": "suggest", "ins": a.ins,
          "anchor": {"section": section, "pid": a.pid, "quote": a.find,
                     "start": start, "end": start + len(a.find)}}
    if a.text:
        ev["text"] = a.text
    return ev


def _watch(info, since, idle):
    """Print each page event as one JSON line; end when nobody has requested the page for `idle` s.

    Meant to run as a background task whose stdout lines wake the agent. The last line says why it ended."""
    while True:
        out = _http(info, "GET", f"/poll?since={since}&wait=25&source=page", wait=25)
        since = out["next"]
        for ev in out["events"]:
            print(json.dumps(ev, separators=(",", ":")), flush=True)
        st = _http(info, "GET", "/state")
        if st.get("page_idle_s", 0.0) >= idle:   # an older bridge has no field: never ends
            print(json.dumps({"watch": "ended", "reason": f"no page request for {idle:g}s", "next": since}),
                  flush=True)
            return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("init")
    p.add_argument("dir")
    p.add_argument("--force", action="store_true")

    p = sub.add_parser("serve")
    p.add_argument("--content", required=True)
    p.add_argument("--template")
    p.add_argument("--state-dir")
    p.add_argument("--port", type=int, default=0)

    for name in ("events", "watch", "threads", "state", "reply", "suggest", "status"):
        p = sub.add_parser(name)
        p.add_argument("--run")
        if name == "events":
            p.add_argument("--since", type=int, default=0)
            p.add_argument("--wait", type=float, default=0)
            p.add_argument("--kinds", default="")
            p.add_argument("--source", choices=("page", "agent"))
        if name == "watch":
            p.add_argument("--since", type=int, default=0)
            p.add_argument("--idle", type=float, default=90,
                           help="end after this many seconds with no page request and no open page stream")
        if name == "reply":
            p.add_argument("--to", required=True)
            p.add_argument("--done", action="store_true", help='prefix the text with "done: "')
            p.add_argument("text")
        if name == "suggest":
            p.add_argument("--pid", required=True)
            p.add_argument("--find", required=True)
            p.add_argument("--ins", required=True)
            p.add_argument("--nth", type=int)
            p.add_argument("--text")
        if name == "status":
            p.add_argument("--state", required=True, choices=("working", "idle", "error"))
            p.add_argument("text", nargs="?", default="")

    a = ap.parse_args(argv)

    if a.cmd == "init":
        dest = pathlib.Path(a.dir)
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / "plan.json"
        if target.exists() and not a.force:
            sys.exit(f"{target} exists; pass --force to overwrite")
        shutil.copyfile(SKILL_DIR / "assets" / "content.sample.json", target)
        print(target)
        return 0

    if a.cmd == "serve":
        b = Bridge(a.content, a.template, a.state_dir, port=a.port).start()
        print(json.dumps({"url": b.url, "run": str(b.state_dir / "run.json"),
                          "events_log": str(b.state_dir / "events.jsonl"),
                          "threads_file": str(b.threads_path)}), flush=True)
        done = threading.Event()   # the URL is only printed: the bridge never opens a browser or a tab
        for sig in (signal.SIGINT, signal.SIGTERM):
            signal.signal(sig, lambda *_: done.set())
        done.wait()
        b.stop()
        return 0

    info = _run_info(a.run)
    if a.cmd == "events":
        q = f"/poll?since={a.since}&wait={a.wait}"
        q += f"&kinds={a.kinds}" if a.kinds else ""
        q += f"&source={a.source}" if a.source else ""
        out = _http(info, "GET", q, wait=a.wait)
    elif a.cmd == "watch":
        return _watch(info, a.since, a.idle)
    elif a.cmd == "threads":
        out = _http(info, "GET", "/threads")
    elif a.cmd == "state":
        out = _http(info, "GET", "/state")
    elif a.cmd == "reply":
        text = ("done: " + a.text) if a.done else a.text
        out = _http(info, "POST", "/event", {"v": 1, "kind": "reply", "to": a.to, "text": text})
    elif a.cmd == "suggest":
        out = _http(info, "POST", "/event", _suggest_event(info, a))
    else:
        out = _http(info, "POST", "/event", {"v": 1, "kind": "status", "state": a.state, "text": a.text})
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
