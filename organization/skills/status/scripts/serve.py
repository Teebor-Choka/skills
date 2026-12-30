#!/usr/bin/env python3
"""Serve the organization site on http://127.0.0.1:8765/ (loopback only). Standard library, plus PyYAML for gen.py.

  python3 scripts/serve.py [--port N] [source options, see config.py]

GET /                 index.html
GET /<file>           a file under assets/ with a known extension; no listing, no dotfiles, no path outside assets/
GET /data/<name>      one of the generated files in <data-dir>/data (data.js and the *.json parts); nothing else
GET /api/refresh      regenerate the data (gen.py) unless it is under 25 s old; returns meta.json
GET /api/live         the live snapshot: runs read from the ledgers and state folders given
GET /api/events       server-sent events: one `run` message per new ledger entry, polled every 0.5 s, and a
                      `build` message after the ingest log grew and the data was generated again
POST /api/ingest      one unit state report (see ingest.py): JSON object, Content-Type application/json, at most
                      4096 bytes, same Host, Origin and Sec-Fetch-Site rules as GET, at most 30 a minute;
                      appended to <data-dir>/ingest/events.jsonl. 201 with the stored line, 400 bad record, 403
                      foreign request, 409 broken chain, 411 no length, 413 too large, 415 not JSON, 429 too many
"""
import argparse
import http.server
import json
import os
import queue
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import config  # noqa: E402
import ingest  # noqa: E402
import live  # noqa: E402

HOST, PORT = "127.0.0.1", 8765
FRESH = 25
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".json": "application/json", ".svg": "image/svg+xml", ".ttf": "font/ttf", ".woff2": "font/woff2",
         ".png": "image/png", ".txt": "text/plain; charset=utf-8"}
DATA_FILES = {"data.js", "org.json", "workflows.json", "build.json", "decisions.json", "language.json", "atlas.json", "live.json", "meta.json"}
MAX_ATLAS_BYTES = 10 * 1024 * 1024
RATE = (30, 60.0)  # ingest: at most 30 reports per 60 s, from every client together
MAX_STREAMS = 16  # open /api/events connections; more get 503
MAX_CONNECTIONS = 64  # open connections in all; more are closed at once
REBUILD_EVERY = 5.0  # seconds between rebuilds the ingest log triggers
TIMEOUT = 20  # seconds a socket read or write may block (a slow or silent client)


class Refresher:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.last_err = None

    def meta(self):
        try:
            return json.loads((self.cfg.out_dir / "meta.json").read_text())
        except (OSError, ValueError):
            return {}

    def age(self):
        return time.time() - float(self.meta().get("generated") or 0)

    def run(self, force=False):
        if not force and self.age() < FRESH and self.meta().get("ingest_seq", 0) >= ingest.read(self.cfg.ingest_log)["seq"]:
            return "fresh"
        if not self.lock.acquire(blocking=False):
            return "busy"  # another tab started it; the page fetches the data again later
        try:
            cmd = [sys.executable, str(HERE / "gen.py")] + config.to_argv(self.cfg)
            env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
            self.last_err = None if p.returncode == 0 else (p.stderr.strip().splitlines() or ["exit %d" % p.returncode])[-1][:300]
            return "ok" if p.returncode == 0 else "failed"
        except (OSError, subprocess.SubprocessError) as e:
            self.last_err = str(e)[:300]
            return "failed"
        finally:
            self.lock.release()


class Hub:
    """One poller thread for the ledgers; each event-stream client gets a queue."""

    def __init__(self, cfg, refresh):
        self.cfg, self.refresh = cfg, refresh
        self.live = live.Live({"state_dirs": cfg.state_dirs, "ledgers": cfg.ledgers, "org_root": str(cfg.org_root), "worktree_roots": cfg.worktree_roots})
        self.lock = threading.Lock()
        self.clients = []
        self.ingest_sig = self.sig()
        self.last_build = 0.0
        with self.lock:
            self.live.poll()
        threading.Thread(target=self.loop, daemon=True).start()
        threading.Thread(target=self.build_loop, daemon=True).start()

    def sig(self):
        try:
            st = self.cfg.ingest_log.stat()
            return (st.st_size, st.st_mtime)
        except OSError:
            return None

    def push(self, m):
        for q in list(self.clients):
            try:
                q.put_nowait(m)
            except queue.Full:
                pass

    def build_loop(self):
        """The ingest log grew (a POST, or emit.py writing the file directly): generate the data again, then tell the pages."""
        while True:
            time.sleep(0.5)
            sig = self.sig()
            if sig == self.ingest_sig or time.monotonic() - self.last_build < REBUILD_EVERY:
                continue
            self.last_build = time.monotonic()
            res = self.refresh.run(force=True)
            if res == "busy":
                continue  # a refresh is running; it may predate the new line, so try again
            self.ingest_sig = sig
            meta = self.refresh.meta()
            self.push({"build": {"seq": meta.get("ingest_seq"), "hash": meta.get("hash"), "refresh": res}})

    def loop(self):
        while True:
            time.sleep(0.5)
            try:
                with self.lock:
                    evs = self.live.poll()
                    runs = {r.id: r for r in self.live.runs.values()}
                    msgs = []
                    for ev in evs:
                        r = runs[ev["run"]]
                        m = {"event": ev, "run": r.snapshot(events=20) if r.workflow else None}
                        if ev.get("kind") == "org.metric":
                            m["metrics"] = self.live.metrics()
                        msgs.append(m)
            except Exception as e:  # noqa: BLE001  a bad ledger must not stop the stream
                msgs = [{"error": str(e)[:300]}]
            for m in msgs:
                self.push(m)

    def snapshot(self):
        with self.lock:
            return self.live.snapshot()


class Bucket:
    """Rate cap for POST /api/ingest: a token bucket shared by every client."""

    def __init__(self, n, per):
        self.n, self.per, self.tokens, self.t, self.lock = n, per, float(n), time.monotonic(), threading.Lock()

    def take(self):
        with self.lock:
            now = time.monotonic()
            self.tokens = min(self.n, self.tokens + (now - self.t) * self.n / self.per)
            self.t = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True


class App:
    """What the handler needs: the sources, the refresher, the live hub, the rate cap and the allowed hosts."""

    def __init__(self, cfg, port):
        self.cfg = cfg
        self.assets = config.ASSETS.resolve()
        self.hosts = {"127.0.0.1:%d" % port, "localhost:%d" % port}
        self.origins = {"http://" + h for h in self.hosts}
        self.refresh = Refresher(cfg)
        self.hub = Hub(cfg, self.refresh)
        self.bucket = Bucket(*RATE)
        self.streams = threading.BoundedSemaphore(MAX_STREAMS)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "orgsite"
    sys_version = ""
    timeout = TIMEOUT

    @property
    def app(self):
        return self.server.app

    def log_message(self, fmt, *args):
        if "/api/events" not in (self.path or ""):
            sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    def send(self, code, body, ctype="text/plain; charset=utf-8", extra=None):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(b)

    def do_HEAD(self):
        self.do_GET()

    def foreign(self):
        """Why this request is refused as coming from elsewhere, or None."""
        if self.headers.get("Host", "") not in self.app.hosts:
            return "forbidden: unknown Host header\n"
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return "forbidden: request from another site\n"  # stops a foreign page reading data.js or posting
        if self.headers.get("Origin") is not None and self.headers.get("Origin") not in self.app.origins:
            return "forbidden: foreign Origin\n"
        return None

    def do_POST(self):
        bad = self.foreign()
        if bad:
            return self.send(403, bad)
        path = urllib.parse.urlsplit(self.path).path
        if path not in ("/api/ingest", "/api/atlas/ask", "/api/atlas/pins", "/api/atlas/promote"):
            return self.send(404, "not found\n")
        if (self.headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            return self.send(415, "Content-Type must be application/json\n")  # a cross-site form cannot send it without a preflight
        try:
            n = int(self.headers.get("Content-Length") or "")
        except ValueError:
            return self.send(411, "Content-Length required\n")
        if n < 0 or n > ingest.MAX_BODY:
            self.close_connection = True
            return self.send(413, "body larger than %d bytes\n" % ingest.MAX_BODY)
        try:
            body = self.rfile.read(n)
        except TimeoutError:
            self.close_connection = True
            return self.send(408, "request body timed out\n")
        if not self.app.bucket.take():
            return self.send(429, "too many reports, at most %d per %d s\n" % RATE, extra={"Retry-After": "5"})
        try:
            rec = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            return self.send(400, "body is not JSON\n")
        if not isinstance(rec, dict):
            return self.send(400, "body must be a JSON object\n")
        if path == "/api/atlas/ask":
            return self.atlas_ask(rec)
        if path == "/api/atlas/pins":
            return self.atlas_pin_post(rec)
        if path == "/api/atlas/promote":
            return self.atlas_promote(rec)
        try:
            line = ingest.append(rec, "http", self.app.cfg.ingest_log)
        except ValueError as e:
            return self.send(400, "bad report: %s\n" % e)
        except ingest.ChainBroken:
            return self.send(409, "the ingest log chain is broken; move the log aside to start a new one\n")
        return self.send(201, json.dumps(line), "application/json")

    def do_GET(self):
        bad = self.foreign()
        if bad:
            return self.send(403, bad)
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == "/api/refresh":
            res = self.app.refresh.run()
            meta = self.app.refresh.meta()
            meta.update(refresh=res, error=self.app.refresh.last_err if res == "failed" else None)
            return self.send(200, json.dumps(meta), "application/json")
        if path == "/api/live":
            return self.send(200, json.dumps(self.app.hub.snapshot(), default=str), "application/json")
        if path == "/api/atlas":
            return self.atlas_ir_response()
        if path == "/api/atlas/pins":
            qs = urllib.parse.parse_qs(parsed.query)
            node_id = (qs.get("node_id") or [None])[0]
            return self.atlas_pins_get(node_id)
        if path == "/api/events":
            if self.command == "HEAD":
                return self.send(405, "the event stream takes GET only\n", extra={"Allow": "GET"})
            return self.events()
        return self.file(path)

    def _atlas_modules(self):
        atlas_scripts = HERE.parents[1] / "atlas" / "scripts"
        if atlas_scripts.is_dir() and str(atlas_scripts) not in sys.path:
            sys.path.insert(0, str(atlas_scripts))
        import atlas_build  # noqa: E402
        import atlas_ir  # noqa: E402
        import feedback_pins  # noqa: E402
        import llm_bridge  # noqa: E402
        import local_memory  # noqa: E402
        import memory_protocol  # noqa: E402
        return atlas_build, atlas_ir, feedback_pins, llm_bridge, local_memory, memory_protocol

    def _atlas_workspace(self):
        return self.app.cfg.atlas_workspace or self.app.cfg.org_root

    def _load_validated_atlas_ir(self):
        src = self.app.cfg.atlas_ir
        target = src if src is not None else (self.app.cfg.out_dir / "atlas.json")
        raw = self._read_regular_bounded(target, MAX_ATLAS_BYTES)
        doc = json.loads(raw.decode("utf-8"))
        _, atlas_ir, _, _, _, _ = self._atlas_modules()
        if atlas_ir.validate_ir(doc):
            raise ValueError("invalid atlas IR")
        return doc

    def atlas_pins_get(self, node_id=None):
        _, _, feedback_pins, _, _, _ = self._atlas_modules()
        try:
            state = feedback_pins.read_pins(feedback_pins.pins_path(self._atlas_workspace()), node_id=node_id)
        except (OSError, ValueError):
            return self.send(400, "unreadable pins log\n")
        return self.send(200, json.dumps(state), "application/json")

    def atlas_pin_post(self, rec):
        _, _, feedback_pins, _, _, _ = self._atlas_modules()
        try:
            pin = feedback_pins.append_pin(
                self._atlas_workspace(),
                node_id=str(rec.get("node_id") or ""),
                kind=str(rec.get("kind") or ""),
                note=str(rec.get("note") or ""),
                author=str(rec.get("author") or "owner"),
            )
        except ValueError as e:
            return self.send(400, "bad pin: %s\n" % e)
        except feedback_pins.PinChainBroken:
            return self.send(409, "feedback.jsonl hash chain is broken; move it aside to start a new log\n")
        return self.send(201, json.dumps(pin), "application/json")

    def atlas_promote(self, rec):
        _, _, _, _, local_memory, memory_protocol = self._atlas_modules()
        ws = self._atlas_workspace()
        hub = memory_protocol.MemoryHub()
        hub.register(local_memory.RepoADRsMemoryProvider(ws))
        hub.register(local_memory.LLMWikiMemoryProvider(ws))
        provider = str(rec.get("provider") or "repo-adrs")
        target_kind = str(rec.get("target_kind") or "adr")
        if target_kind not in ("adr", "wiki", "memory"):
            return self.send(400, "target_kind must be adr, wiki, or memory\n")
        title = str(rec.get("title") or "").strip()
        summary = str(rec.get("summary") or "").strip()
        if not title or not summary:
            return self.send(400, "title and summary are required\n")
        node_ids = [str(x) for x in (rec.get("node_ids") or ([rec["node_id"]] if rec.get("node_id") else []))]
        try:
            staged = hub.stage_promotion(
                provider,
                memory_protocol.PromotionDraft(target_kind=target_kind, title=title, summary=summary, node_ids=node_ids),
            )
        except (KeyError, PermissionError, ValueError) as e:
            return self.send(400, "promote error: %s\n" % e)
        return self.send(200, json.dumps(staged), "application/json")

    def atlas_ask(self, rec):
        atlas_build, atlas_ir, _, llm_bridge, local_memory, memory_protocol = self._atlas_modules()
        ws = self._atlas_workspace()
        node_id = str(rec.get("node_id") or "")
        if not atlas_ir.is_valid_uri(node_id):
            return self.send(400, "invalid node_id\n")
        try:
            ir_doc = self._load_validated_atlas_ir()
        except (OSError, OverflowError, ValueError):
            return self.send(422, "invalid atlas IR\n")
        mode = "deep" if str(rec.get("mode") or "fast") == "deep" else "fast"
        req = llm_bridge.AskRequest(
            node_id=node_id,
            question=str(rec.get("question") or ""),
            probe=str(rec.get("probe") or ""),
            mode=mode,
        )
        reg = atlas_build.default_registry()
        sl = reg.slice_node(ws, node_id)
        hub = memory_protocol.MemoryHub()
        hub.register(local_memory.RepoADRsMemoryProvider(ws))
        hub.register(local_memory.LLMWikiMemoryProvider(ws))
        hub.register(local_memory.OWSReflectionsMemoryProvider([Path(x) for x in self.app.cfg.ledgers]))
        llm_cfg = dict(getattr(self.app, "atlas_llm_config", None) or {})
        try:
            resp = llm_bridge.ask_node(req, ir_doc=ir_doc, workspace=ws, context_slice=sl, memory_hub=hub, llm_config=llm_cfg)
        except KeyError:
            return self.send(404, "unknown atlas node\n")
        except (RuntimeError, TimeoutError, PermissionError) as e:
            sys.stderr.write("atlas_ask error: %s\n" % e)
            return self.send(502, "supportive LLM unavailable\n")
        return self.send(200, json.dumps(resp.to_dict()), "application/json")

    def _read_regular_bounded(self, path, max_bytes):
        """Open without following symlinks (O_NOFOLLOW), check S_ISREG on the fd, and cap bytes read."""
        import stat as _stat
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags)
        try:
            st = os.fstat(fd)
            if not _stat.S_ISREG(st.st_mode):
                raise IsADirectoryError("not a regular file")
            if st.st_size > max_bytes:
                raise OverflowError("file exceeds limit")
            with os.fdopen(fd, "rb") as fh:
                fd = -1
                raw = fh.read(max_bytes + 1)
        finally:
            if fd >= 0:
                os.close(fd)
        if len(raw) > max_bytes:
            raise OverflowError("file exceeds limit")
        return raw

    def atlas_ir_response(self):
        src = self.app.cfg.atlas_ir
        if src is None:
            target = self.app.cfg.out_dir / "atlas.json"
            try:
                raw = self._read_regular_bounded(target, MAX_ATLAS_BYTES)
            except (OSError, OverflowError):
                empty = {
                    "schema_version": 1,
                    "workspace": {"name": self.app.cfg.org_root.name, "baseline": None, "head": None},
                    "lenses": [], "nodes": [], "edges": [], "decisions": [], "memory": [], "warnings": [],
                }
                return self.send(200, json.dumps(empty), "application/json")
            return self.send(200, raw, "application/json")
        try:
            raw = self._read_regular_bounded(src, MAX_ATLAS_BYTES)
        except OverflowError:
            return self.send(413, "atlas IR exceeds 10 MiB limit\n")
        except OSError:
            return self.send(404, "atlas IR not found\n")
        try:
            doc = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return self.send(422, "invalid atlas IR JSON\n")
        atlas_scripts = HERE.parents[1] / "atlas" / "scripts"
        if atlas_scripts.is_dir() and str(atlas_scripts) not in sys.path:
            sys.path.insert(0, str(atlas_scripts))
        try:
            import atlas_ir  # noqa: E402
            errs = atlas_ir.validate_ir(doc)
            if errs:
                return self.send(422, "invalid atlas IR\n")
        except ImportError:
            if not isinstance(doc, dict) or doc.get("schema_version") != 1:
                return self.send(422, "invalid atlas IR\n")
        return self.send(200, json.dumps(doc), "application/json")

    def file(self, path):
        rel = urllib.parse.unquote(path)
        if rel in ("", "/"):
            rel = "/index.html"
        if "\\" in rel or "\x00" in rel:
            return self.send(404, "not found\n")
        parts = [p for p in rel.split("/") if p]
        if not parts or any(p.startswith(".") for p in parts):
            return self.send(404, "not found\n")
        if parts[0] == "data":  # generated files: an allowlist of names, never a path
            if len(parts) != 2 or parts[1] not in DATA_FILES:
                return self.send(404, "not found\n")
            target = self.app.cfg.out_dir / parts[1]
            if target.is_symlink() or not target.is_file():
                return self.send(404, "not found\n")
        else:
            target = (self.app.assets / "/".join(parts)).resolve()
            if not target.is_relative_to(self.app.assets) or not target.is_file():
                return self.send(404, "not found\n")
        ctype = TYPES.get(target.suffix.lower())
        if not ctype:
            return self.send(404, "not found\n")
        return self.send(200, target.read_bytes(), ctype)

    def events(self):
        if not self.app.streams.acquire(blocking=False):
            return self.send(503, "too many event streams\n", extra={"Retry-After": "10"})
        q = queue.Queue(maxsize=500)
        hub = self.app.hub
        hub.clients.append(q)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b"retry: 2000\n\n")
            self.wfile.flush()
            while True:
                try:
                    m = q.get(timeout=15)
                    self.wfile.write(("data: %s\n\n" % json.dumps(m, default=str)).encode())
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
        except OSError:
            pass
        finally:
            hub.clients.remove(q)
            self.app.streams.release()


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):  # a flood of slow clients must not grow threads without bound
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def parse(argv=None):
    ap = argparse.ArgumentParser(description="Serve the organization site on loopback.")
    config.add_args(ap)
    ap.add_argument("--port", type=int, default=PORT, help="port on 127.0.0.1 (default: %d; 0 picks a free one)" % PORT)
    a = ap.parse_args(argv)
    try:
        a.cfg = config.resolve(a)
    except config.ConfigError as e:
        ap.error(str(e))
    if a.cfg.ingest:
        ap.error("--ingest is for gen.py simulations; the server writes <data-dir>/ingest/events.jsonl")
    if not 0 <= a.port <= 65535:
        ap.error("--port must be 0 to 65535")
    return a


def make_server(a):
    srv = Server((HOST, a.port), Handler)
    srv.app = App(a.cfg, srv.server_address[1])
    return srv


def main(argv=None):
    a = parse(argv)
    try:
        import yaml  # noqa: F401  gen.py reads the workflows with it
    except ImportError:
        sys.exit("serve.py: PyYAML is missing; start it with: uv run --with pyyaml python scripts/serve.py ...")
    try:
        srv = make_server(a)
    except OSError as e:
        sys.exit("serve.py: cannot listen on %s:%d (%s). Is another serve.py running?" % (HOST, a.port, e.strerror))
    if not (a.cfg.out_dir / "meta.json").exists():
        print("generating data first ...", srv.app.refresh.run(), srv.app.refresh.last_err or "")
    print("serving %s on http://%s:%d/ (Ctrl-C stops)" % (a.cfg.data_dir, HOST, srv.server_address[1]))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
