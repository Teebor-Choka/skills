"""Behaviour tests for the stuck-run watchdog. The clock is fake; state directories are built by hand."""
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))

import watchdog  # noqa: E402

T0 = 1_700_000_000.0
KEYS = {"ts", "reason", "kind", "run", "evidence", "age_minutes"}
SECRET = "s3cr3t-ledger-key-value-0123456789abcdef"


class Clock:
    def __init__(self):
        self.t = T0

    def now(self):
        return self.t

    def advance(self, minutes):
        self.t += minutes * 60


class World:
    def __init__(self, tmp):
        self.tmp = tmp
        self.state, self.inbox = tmp / "state", tmp / "inbox"
        (self.state / "ledgers").mkdir(parents=True)
        self.inbox.mkdir()
        (self.state / "ledger.key").write_text(SECRET)
        self.clock = Clock()
        self.pairs = {}
        self.sink = tmp / "sink.txt"
        self.cmd = self.script("ok.py", f"import sys\nopen({str(self.sink)!r}, 'a').write(sys.stdin.read() + '\\n--\\n')\n")

    def script(self, name, body):
        p = self.tmp / name
        p.write_text(body)
        return f"{sys.executable} {p}"

    def pair(self, name, state="starting", status=None, ledger=b"x" * 10, age=0.0):
        self.pairs[f"ev-{name}\nwf"] = {"state": state, "ledger": f"{name}.ledger", "run_id": name, "status": status}
        (self.state / "dispatcher.json").write_text(json.dumps({"pairs": self.pairs, "starts": {}, "refusals": []}))
        if ledger is not None:
            self.append(name, ledger, age, replace=True)

    def append(self, name, data, age=0.0, replace=False):
        path = self.state / "ledgers" / f"{name}.ledger"
        with open(path, "wb" if replace else "ab") as f:
            f.write(data)
        os.utime(path, (self.clock.t - age * 60, self.clock.t - age * 60))

    def lock(self, pid=None):
        (self.state / "serve.lock").write_text("" if pid is None else f"{pid}\n")

    def poll(self, *extra, cmd="default", **kw):
        argv = ["--state", str(self.state), "--once", *extra]
        if cmd == "default":
            cmd = self.cmd
        if cmd:
            argv += ["--notify-cmd", cmd]
        return watchdog.main(argv, now=self.clock.now, env=kw.pop("env", {}), **kw)

    def lines(self):
        p = self.state / "escalations.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def notified(self):
        return self.sink.read_text().count("--\n") if self.sink.exists() else 0


@pytest.fixture
def w(tmp_path):
    return World(tmp_path)


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_stale_run_escalates_once_not_twice(w):
    w.pair("a", age=31)
    assert w.poll() == 0
    w.poll()
    (line,) = w.lines()
    assert line["kind"] == "stale-run" and line["reason"] == "blocker" and line["run"] == "a.ledger"
    assert w.notified() == 1


def test_run_not_yet_stale_is_quiet(w):
    w.pair("a", age=29)
    w.poll()
    assert w.lines() == []


def test_progress_resets_the_escalation(w):
    w.pair("a", age=31)
    w.poll()
    w.append("a", b"more")
    w.poll()
    w.poll()
    assert len(w.lines()) == 1
    w.clock.advance(31)
    w.poll()
    assert [x["kind"] for x in w.lines()] == ["stale-run", "stale-run"]
    assert w.notified() == 2


def test_finished_run_never_escalates(w):
    w.pair("a", state="done", status="success", age=600)
    w.poll()
    assert w.lines() == []


def test_stale_minutes_option(w):
    w.pair("a", age=11)
    w.poll("--stale-minutes", "10")
    assert len(w.lines()) == 1


def test_dead_serve_pid_escalates(w):
    w.pair("a", age=1)
    w.lock(dead_pid())
    w.poll()
    (line,) = w.lines()
    assert line["kind"] == "dead-serve"


def test_live_serve_pid_does_not(w):
    w.pair("a", age=1)
    w.lock(os.getpid())
    w.poll()
    assert w.lines() == []


def test_dead_serve_without_starting_pair_is_quiet(w):
    w.pair("a", state="done", status="success")
    w.lock(dead_pid())
    w.poll()
    assert w.lines() == []


@pytest.mark.parametrize("status", ["refused", "error"])
def test_refused_pair_escalates_once(w, status):
    w.pair("a", state="done", status=status)
    w.poll()
    w.poll()
    (line,) = w.lines()
    assert line["kind"] == "refused-run" and status in line["evidence"]
    assert w.notified() == 1


def test_failed_to_start_pair_escalates(w):
    w.pair("a", state="failed-to-start", ledger=None)
    w.poll()
    assert [x["kind"] for x in w.lines()] == ["refused-run"]


def test_notify_failure_recorded_then_retried(w):
    bad = w.script("bad.py", "import sys\nsys.exit(3)\n")
    w.pair("a", age=31)
    w.poll(cmd=bad)
    (line,) = w.lines()
    assert line["notify_failed"] is True and w.notified() == 0
    w.poll(cmd=bad)  # the next poll retries
    assert w.notified() == 0
    for _ in range(3):  # then only every 5th poll
        w.poll()
        assert w.notified() == 0
    w.poll()
    assert w.notified() == 1 and len(w.lines()) == 1
    w.poll()
    assert w.notified() == 1


def test_notify_timeout_is_a_failure_not_a_crash(w, monkeypatch):
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("x", 10)

    monkeypatch.setattr(watchdog.subprocess, "run", boom)
    w.pair("a", age=31)
    assert w.poll() == 0
    assert w.lines()[0]["notify_failed"] is True


def test_notify_gets_text_on_stdin_and_no_shell(w):
    w.pair("a", age=31)
    marker = w.tmp / "pwned"
    w.poll(cmd=f"{w.cmd} ; touch {marker}")
    assert not marker.exists()  # the `;` reached the script as an argument, not a shell
    assert "stale-run" in w.sink.read_text()


def test_notify_command_from_environment(w):
    w.pair("a", age=31)
    w.poll(cmd=None, env={"ORG_NOTIFY_CMD": w.cmd})
    assert w.notified() == 1


def test_no_notify_command_still_writes_the_file(w, capsys):
    w.pair("a", age=31)
    w.poll(cmd=None)
    w.poll(cmd=None)
    assert len(w.lines()) == 1
    assert "stale-run" in capsys.readouterr().err
    assert "notify_failed" not in w.lines()[0]


def test_symlinked_dispatcher_state_is_refused(w):
    w.pair("a", age=31)
    real = w.tmp / "real.json"
    (w.state / "dispatcher.json").rename(real)
    (w.state / "dispatcher.json").symlink_to(real)
    assert w.poll() == 2
    assert w.lines() == []


def test_symlinked_ledger_is_refused(w):
    w.pair("a", age=31)
    path = w.state / "ledgers" / "a.ledger"
    real = w.tmp / "real.ledger"
    path.rename(real)
    path.symlink_to(real)
    assert w.poll() == 2
    assert w.lines() == []


def test_unhandled_event_with_no_serve_lock_escalates(w):
    ev = w.inbox / "e1.json"
    ev.write_text("{}")
    os.utime(ev, (T0 - 31 * 60, T0 - 31 * 60))
    (w.inbox / "young.json").write_text("{}")
    (w.inbox / "done.json.seen").write_text("{}")
    w.poll("--inbox", str(w.inbox))
    w.poll("--inbox", str(w.inbox))
    (line,) = w.lines()
    assert line["kind"] == "unhandled-event" and line["run"] == "e1.json"


def test_unhandled_event_is_quiet_when_serve_has_a_lock(w):
    ev = w.inbox / "e1.json"
    ev.write_text("{}")
    os.utime(ev, (T0 - 90 * 60, T0 - 90 * 60))
    w.lock()
    w.poll("--inbox", str(w.inbox))
    assert w.lines() == []


def test_escalation_lines_are_valid_json_with_the_listed_keys(w):
    w.pair("a", age=31)
    w.pair("b", state="done", status="refused")
    w.poll()
    lines = w.lines()
    assert len(lines) == 2
    for x in lines:
        assert KEYS <= set(x) and x["reason"] == "blocker" and isinstance(x["age_minutes"], (int, float))
        assert x["kind"] in {"stale-run", "dead-serve", "refused-run", "unhandled-event"}


def test_the_ledger_key_never_reaches_output_or_files(w, capsys):
    w.pair("a", age=31)
    w.poll(cmd=None)
    assert SECRET not in capsys.readouterr().err
    assert SECRET not in (w.state / "escalations.jsonl").read_text()
    assert SECRET not in (w.state / "watchdog.json").read_text()


def test_heartbeat_is_written_each_poll(w):
    w.poll()
    first = (w.state / "watchdog.heartbeat").read_text()
    w.clock.advance(1)
    w.poll()
    assert (w.state / "watchdog.heartbeat").read_text() != first


def test_serve_lock_is_neither_created_nor_changed(w):
    w.pair("a", age=31)
    w.poll()
    assert not (w.state / "serve.lock").exists()
    w.lock(os.getpid())
    before = (w.state / "serve.lock").read_bytes()
    w.poll()
    assert (w.state / "serve.lock").read_bytes() == before


# ---- notify channels -------------------------------------------------------------------------------------------

TOKEN = "tok-FAKE-9f8e7d6c5b4a-secret"
TOPIC = "topic-FAKE-zz91"
HOOK = "/hook/FAKE-path-secret-77"


class Server:
    """A local HTTP server on 127.0.0.1 that records every request and answers with `status`."""

    def __init__(self, status=200, delay=0.0):
        self.status, self.delay, self.seen = status, delay, []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                time.sleep(outer.delay)
                outer.seen.append({"path": self.path, "headers": dict(self.headers), "body": body.decode()})
                self.send_response(outer.status)
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def srv():
    made = []

    def make(**kw):
        made.append(Server(**kw))
        return made[-1]

    yield make
    for s in made:
        s.close()


def config(w, channels, raw=None):
    (w.state / "notify.json").write_text(raw if raw is not None else json.dumps({"channels": channels}))


def slow_cmd(w, name, seconds):
    out = w.tmp / f"{name}.out"
    body = f"import sys, time\ntime.sleep({seconds})\nopen({str(out)!r}, 'w').write(str(time.time()))\nsys.stdin.read()\n"
    p = w.tmp / f"{name}.py"
    p.write_text(body)
    return {"name": name, "type": "command", "argv": [sys.executable, str(p)]}, out


def sink_cmd(w, name, fail=False):
    out = w.tmp / f"{name}.sink"
    p = w.tmp / f"{name}.py"
    p.write_text(f"import sys\nopen({str(out)!r}, 'a').write(sys.stdin.read() + '\\n--\\n')\n"
                 + ("sys.exit(1)\n" if fail else ""))
    return {"name": name, "type": "command", "argv": [sys.executable, str(p)]}, out


def count(path):
    return path.read_text().count("--\n") if path.exists() else 0


def test_all_channels_fire_for_one_escalation(w, srv, tmp_path, monkeypatch):
    s = srv()
    shim = tmp_path / "bin"
    shim.mkdir()
    rec = tmp_path / "osa.json"
    (shim / "osascript").write_text(f"#!{sys.executable}\nimport json, sys\njson.dump(sys.argv[1:], open({str(rec)!r}, 'w'))\n")
    (shim / "osascript").chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim}{os.pathsep}{os.environ['PATH']}")
    cmd, out = sink_cmd(w, "x")
    config(w, [
        {"name": "mac", "type": "macos"},
        {"name": "phone", "type": "ntfy", "server": s.url, "topic_env": "T", "token_env": "TK"},
        {"name": "chat", "type": "webhook", "url_env": "U", "headers": {"X-Key": {"env": "TK"}}},
        cmd,
    ])
    w.pair("a", age=31)
    env = {"T": TOPIC, "TK": TOKEN, "U": s.url + HOOK}
    assert w.poll(cmd=None, env=env) == 0
    (line,) = w.lines()
    assert line["notified"] == {"mac": "ok", "phone": "ok", "chat": "ok", "x": "ok"}
    by_path = {r["path"]: r for r in s.seen}  # the channels run concurrently, so the arrival order is not fixed
    assert len(s.seen) == 2 and set(by_path) == {"/" + TOPIC, HOOK}
    ntfy, hook = by_path["/" + TOPIC], by_path[HOOK]
    assert "stale-run" in ntfy["body"]
    assert ntfy["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert json.loads(hook["body"])["text"].startswith("blocker: stale-run")
    assert hook["path"] == HOOK and hook["headers"]["X-Key"] == TOKEN
    argv = json.loads(rec.read_text())
    assert "stale-run" in argv[-1] and "stale-run" not in " ".join(argv[:-1])  # message is an argument, not script text
    assert count(out) == 1


def test_channels_run_concurrently(w):
    a, oa = slow_cmd(w, "a", 1.5)
    b, ob = slow_cmd(w, "b", 1.5)
    fast, of = sink_cmd(w, "fast")
    config(w, [a, b, fast])
    w.pair("p", age=31)
    t = time.time()
    w.poll(cmd=None)
    took = time.time() - t
    assert oa.exists() and ob.exists() and count(of) == 1
    assert took < 2.8  # serial would be 3 s plus start-up
    assert w.lines()[0]["notified"] == {"a": "ok", "b": "ok", "fast": "ok"}


def test_one_failing_channel_does_not_stop_the_others(w):
    bad, _ = sink_cmd(w, "bad", fail=True)
    good, og = sink_cmd(w, "good")
    config(w, [bad, good, {"name": "gone", "type": "command", "argv": ["/nonexistent/prog"]}])
    w.pair("a", age=31)
    assert w.poll(cmd=None) == 0
    n = w.lines()[0]["notified"]
    assert n["good"] == "ok" and n["bad"].startswith("failed") and n["gone"].startswith("failed")
    assert count(og) == 1


def test_failed_channel_is_retried_and_ok_channel_not_resent(w, srv):
    s = srv(status=500)
    good, og = sink_cmd(w, "good")
    config(w, [good, {"name": "chat", "type": "webhook", "url_env": "U"}])
    env = {"U": s.url + "/h"}
    w.pair("a", age=31)
    w.poll(cmd=None, env=env)
    assert w.lines()[0]["notified"]["chat"] == "failed: HTTP 500"
    s.status = 200
    w.poll(cmd=None, env=env)  # the next poll retries
    assert len(s.seen) == 2 and count(og) == 1
    w.poll(cmd=None, env=env)
    w.poll(cmd=None, env=env)
    assert len(s.seen) == 2 and count(og) == 1 and len(w.lines()) == 1


def test_misconfigured_channel_reported_while_others_fire(w, capsys):
    good, og = sink_cmd(w, "good")
    config(w, [{"name": "chat", "type": "webhook", "url_env": "NOPE_NOT_SET"}, good])
    w.pair("a", age=31)
    assert w.poll(cmd=None) == 0
    n = w.lines()[0]["notified"]
    assert n == {"chat": "misconfigured", "good": "ok"} and count(og) == 1
    err = capsys.readouterr().err
    assert "chat" in err and "misconfigured" in err and "NOPE_NOT_SET" in err


def test_secrets_never_reach_escalations_or_stderr(w, srv, capsys):
    s = srv(status=404)
    config(w, [
        {"name": "phone", "type": "ntfy", "server": s.url, "topic_env": "T", "token_env": "TK"},
        {"name": "chat", "type": "webhook", "url_env": "U", "headers": {"X-Key": {"env": "TK"}}},
    ])
    w.pair("a", age=31)
    w.poll(cmd=None, env={"T": TOPIC, "TK": TOKEN, "U": s.url + HOOK})
    w.poll(cmd=None, env={"T": TOPIC, "TK": TOKEN, "U": s.url + HOOK})
    seen = capsys.readouterr().err + (w.state / "escalations.jsonl").read_text() + (w.state / "watchdog.json").read_text()
    seen += (w.state / "watchdog.heartbeat").read_text()
    for secret in (TOKEN, TOPIC, HOOK, s.url):
        assert secret not in seen
    assert "HTTP 404" in seen


def test_webhook_body_template_escapes_message(w, srv, monkeypatch):
    s = srv()
    config(w, [{"name": "chat", "type": "webhook", "url_env": "U", "body": '{"text": ${message}, "n": 1}'}])
    msg = 'he said "hi"\nline2 \\ end'
    monkeypatch.setattr(watchdog, "_conditions", lambda *a: {("r", "stale-run"): (msg, 1.0)})
    w.poll(cmd=None, env={"U": s.url + "/h"})
    body = json.loads(s.seen[0]["body"])
    assert body["n"] == 1 and msg in body["text"]
    assert s.seen[0]["headers"]["Content-Type"].startswith("application/json")


def test_webhook_default_body(w, srv):
    s = srv()
    config(w, [{"name": "chat", "type": "webhook", "url_env": "U"}])
    w.pair("a", age=31)
    w.poll(cmd=None, env={"U": s.url + "/h"})
    assert list(json.loads(s.seen[0]["body"])) == ["text"]


def test_network_channels_require_https_unless_loopback(w, capsys):
    config(w, [{"name": "chat", "type": "webhook", "url_env": "U"}])
    w.pair("a", age=31)
    w.poll(cmd=None, env={"U": "http://example.com/h"})
    assert w.lines()[0]["notified"] == {"chat": "misconfigured"}
    config(w, [{"name": "phone", "type": "ntfy", "server": "http://ntfy.example.com", "topic_env": "T"}])
    assert w.poll(cmd=None, env={"T": "t"}) == 2
    assert "https" in capsys.readouterr().err


@pytest.mark.parametrize("raw", ["{not json", '{"channels": "x"}', '{"channels": [{"name": "a", "type": "carrier-pigeon"}]}',
                                 '{"channels": [{"name": "a", "type": "macos"}, {"name": "a", "type": "macos"}]}',
                                 '{"channels": [{"name": "a", "type": "webhook", "url": "https://x"}]}',
                                 '{"channels": [{"name": "a", "type": "command", "argv": "ls"}]}',
                                 '{"channels": [{"name": "a", "type": "macos", "timeout": 61}]}'])
def test_invalid_config_is_a_clear_error(w, raw, capsys):
    config(w, None, raw=raw)
    w.pair("a", age=31)
    assert w.poll(cmd=None) == 2
    assert "notify.json" in capsys.readouterr().err
    assert w.lines() == []


def test_symlinked_or_oversized_config_is_refused(w, capsys):
    real = w.tmp / "real.json"
    real.write_text('{"channels": []}')
    (w.state / "notify.json").symlink_to(real)
    assert w.poll(cmd=None) == 2
    (w.state / "notify.json").unlink()
    config(w, None, raw='{"channels": [], "pad": "' + "x" * 200_000 + '"}')
    assert w.poll(cmd=None) == 2


def test_legacy_notify_cmd_is_channel_cmd(w):
    w.pair("a", age=31)
    w.poll()
    assert w.lines()[0]["notified"] == {"cmd": "ok"} and w.notified() == 1
    assert watchdog.main(["--state", str(w.state), "--list-channels", "--notify-cmd", w.cmd], env={}) == 0


def test_legacy_cmd_joins_configured_channels(w):
    good, og = sink_cmd(w, "good")
    config(w, [good])
    w.pair("a", age=31)
    w.poll()
    assert w.lines()[0]["notified"] == {"good": "ok", "cmd": "ok"}


def test_list_channels_prints_names_and_types_only(w, capsys):
    config(w, [{"name": "phone", "type": "ntfy", "server": "https://ntfy.example.com", "topic_env": "T"},
               {"name": "mac", "type": "macos"}])
    assert watchdog.main(["--state", str(w.state), "--list-channels"], env={"T": TOKEN}) == 0
    out = capsys.readouterr().out.split("\n")
    assert out[:2] == ["phone ntfy", "mac macos"]
    assert "ntfy.example.com" not in "".join(out) and TOKEN not in "".join(out)


def test_test_notify_all_ok(w, capsys):
    good, og = sink_cmd(w, "good")
    config(w, [good])
    assert watchdog.main(["--state", str(w.state), "--test-notify"], env={}) == 0
    assert capsys.readouterr().out.splitlines() == ["good ok"]
    assert "test" in og.read_text().lower()
    assert w.lines() == []


def test_test_notify_failure_exit_1(w, srv, capsys):
    s = srv(status=404)
    good, _ = sink_cmd(w, "good")
    config(w, [good, {"name": "chat", "type": "webhook", "url_env": "U"}])
    assert watchdog.main(["--state", str(w.state), "--test-notify"], env={"U": s.url + "/h"}) == 1
    assert capsys.readouterr().out.splitlines() == ["good ok", "chat failed: HTTP 404"]


def test_test_notify_and_list_config_error_exit_2(w):
    config(w, None, raw="nope")
    assert watchdog.main(["--state", str(w.state), "--test-notify"], env={}) == 2
    assert watchdog.main(["--state", str(w.state), "--list-channels"], env={}) == 2


def heartbeat(w):
    return (w.state / "watchdog.heartbeat").read_text()


def test_heartbeat_degraded_when_no_channel_succeeds(w):
    bad, _ = sink_cmd(w, "bad", fail=True)
    config(w, [bad])
    w.pair("a", age=31)
    w.poll(cmd=None)
    assert "notify_health: degraded" in heartbeat(w)
    w.poll(cmd=None)
    assert "notify_health: degraded" in heartbeat(w)


def test_degraded_escalation_text_goes_to_stderr_every_poll(w, capsys):
    bad, _ = sink_cmd(w, "bad", fail=True)
    config(w, [bad])
    w.pair("a", age=31)
    for _ in range(3):
        w.poll(cmd=None)
        assert "stale-run" in capsys.readouterr().err


def test_zero_channels_is_degraded_and_loud(w, capsys):
    w.pair("a", age=31)
    w.poll(cmd=None)
    assert "notify_health: degraded" in heartbeat(w)
    assert "stale-run" in capsys.readouterr().err
    assert w.lines()[0]["notified"] == {}


def test_heartbeat_healthy_when_a_channel_succeeds(w):
    good, _ = sink_cmd(w, "good")
    bad, _ = sink_cmd(w, "bad", fail=True)
    config(w, [good, bad])
    w.pair("a", age=31)
    w.poll(cmd=None)
    assert "notify_health: ok" in heartbeat(w)
    assert heartbeat(w).splitlines()[0].endswith("Z")


def test_failed_channel_gives_up_after_the_attempt_cap(w):
    good, og = sink_cmd(w, "good")
    bad, ob = sink_cmd(w, "bad", fail=True)
    config(w, [good, bad])
    w.pair("a", age=31)
    for _ in range(120):
        w.poll(cmd=None)
    assert count(ob) == watchdog.MAX_ATTEMPTS == 20
    state = json.loads((w.state / "watchdog.json").read_text())
    (rec,) = state["active"].values()
    assert rec["channels"]["bad"]["s"] == "gave_up" and rec["channels"]["good"]["s"] == "ok"
    assert count(og) == 1


# ---------------------------------------------------------------- B2: the owner gets the typed reason and the page


def escalated(w, name, reason="ambiguity", detail="Decision: refuse an empty name?"):
    w.pair(name, state="done", status="error")
    w.pairs[f"ev-{name}\nwf"]["escalation"] = {"reason": reason, "detail": detail, "to": "owner", "key": "e>x"}
    (w.state / "dispatcher.json").write_text(json.dumps({"pairs": w.pairs, "starts": {}, "refusals": []}))


def test_an_escalated_run_notifies_its_typed_reason_and_page_once_b2(w):
    escalated(w, "a", detail="Decision: refuse an empty name?\nC2: 'an empty name raises'")
    w.poll()
    w.poll()
    (line,) = w.lines()  # one condition only: no second refused-run line for the same run
    assert (line["kind"], line["reason"]) == ("escalation", "ambiguity")
    assert line["page"] == "Decision: refuse an empty name?\nC2: 'an empty name raises'"
    text = w.sink.read_text()
    assert w.notified() == 1 and text.startswith("ambiguity: ") and "Decision: refuse an empty name?" in text
    assert "blocker" not in text


def test_the_page_in_a_notification_is_cut_at_1500_characters_b2(w):
    escalated(w, "a", reason="spec-gap", detail="x" * 4000)
    w.poll()
    (line,) = w.lines()
    assert len(line["page"]) == 1500 and line["reason"] == "spec-gap"
    assert w.sink.read_text().count("x") == 1500


def test_an_escalation_with_an_unknown_reason_is_reported_as_a_blocker_b2(w):
    escalated(w, "a", reason="whatever", detail=None)
    w.poll()
    (line,) = w.lines()
    assert line["reason"] == "blocker" and line["kind"] == "escalation"
