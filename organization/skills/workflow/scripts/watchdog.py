#!/usr/bin/env python3
"""The stuck-run watchdog: a small process that runs beside `org.py serve` and makes sure a stuck run reaches a human.

    watchdog.py --state STATE [--inbox DIR] [--stale-minutes 30] [--poll 60] [--once] [--notify-cmd CMD]
                   [--test-notify | --list-channels]

Every poll it escalates (reason `blocker`, or the run's own typed reason) when:
 - escalation: a pair ended in a typed escalation (the dispatcher keeps `escalation: {reason, detail}` on the pair);
   the notification and the line carry that reason and the decision page, cut at 1500 characters;
 - stale-run: a pair is 'starting' and its ledger has not grown for more than --stale-minutes;
 - dead-serve: `serve.lock` names a pid that is not alive while a pair is still 'starting';
 - refused-run: a pair ended refused or in error (or failed to start);
 - unhandled-event: `serve.lock` is absent and an inbox event is older than --stale-minutes (needs --inbox).
An escalation is one JSON line in STATE/escalations.jsonl plus a notification through every channel configured in
STATE/notify.json (types macos, ntfy, webhook, command; see references/watchdog.md), all fired concurrently. Secrets
are never in the file: only the names of environment variables. --notify-cmd or `ORG_NOTIFY_CMD` (argv split with
shlex, no shell) stays as one extra `command` channel named `cmd`. The line's `notified` maps each channel to `ok`,
`failed: <reason>`, `misconfigured`, `pending` or `gave_up`; a channel that is not ok is retried on the next poll,
then every 5th poll, up to 20 attempts. While no channel has delivered an escalation, its text goes to stderr on every
poll and the heartbeat says `notify_health: degraded`. One escalation per (run, kind) until the condition clears; that
state is STATE/watchdog.json. STATE/watchdog.heartbeat holds the time of the last poll (first line) and
`notify_health: ok|degraded` (second line), so a supervisor can tell the watchdog died or cannot reach anyone.
`--test-notify` sends one test message through every channel (exit 0 all ok, 1 otherwise); `--list-channels` prints
names and types.

It reads state files with O_NOFOLLOW, never parses a ledger (it compares sizes, so it never needs the ledger key),
writes only under STATE and never takes `serve.lock`. Exit codes: 0 ok, 2 a state file or notify.json is refused, unreadable or invalid.
"""
import argparse
import json
import os
import re
import shlex
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

__all__ = ("main", "Refused")

NOTIFY_TIMEOUT = 10
MAX_TIMEOUT = 60
MAX_ATTEMPTS = 20
MAX_CHANNELS = 16
RESPONSE_CAP = 64 * 1024
CONFIG_CAP = 64 * 1024
READ_LIMIT = 64 * 1024 * 1024
BAD_END = ("refused", "error")
REASONS = ("spec-gap", "ambiguity", "unsolvable", "blocker")
VERSION_INCOMPAT_TOKENS = ("version-skew", "core_api", "requires_core", "core version", "version-incompatibility")
PAGE_CAP = 1500


def _is_version_incompat(rec):
    if rec.get("suspended") == "version-skew":
        return True
    reason = rec.get("reason")
    return isinstance(reason, str) and any(tok in reason for tok in VERSION_INCOMPAT_TOKENS)


class Refused(Exception):
    """A state file cannot be read safely. The message names the file."""


def _say(text):
    print(text, file=sys.stderr, flush=True)


def _open(path):
    try:
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0))
    except OSError as e:
        raise Refused(f"{path}: cannot read: {e.strerror}") from None


def _stat(path):
    """(size, mtime) of a regular file read without following a link, or None when it is absent."""
    if not os.path.lexists(path):
        return None
    fd = _open(path)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise Refused(f"{path}: not a regular file")
        return st.st_size, st.st_mtime
    finally:
        os.close(fd)


def _read(path, limit=READ_LIMIT):
    if not os.path.lexists(path):
        return None
    fd = _open(path)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f"{path}: not a regular file")
        raw = os.read(fd, limit + 1)
        if len(raw) > limit:
            raise Refused(f"{path}: larger than {limit} bytes")
        return raw
    finally:
        os.close(fd)


def _json(path, default, limit=READ_LIMIT):
    raw = _read(path, limit)
    if raw is None:
        return default
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise Refused(f"{path}: not UTF-8 JSON") from None


def _write(path, text):
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _append(path, text):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _lock_pid(state):
    """(lock present, pid it names or None). `serve.lock` is only read, never locked."""
    raw = _read(os.path.join(state, "serve.lock"))
    if raw is None:
        return False, None
    first = raw.decode("utf-8", "replace").split("\n", 1)[0].strip()
    return True, int(first) if first.isdigit() else None


def _conditions(state, inbox, stale, now, memo):
    """Active conditions as {(run, kind): (evidence, age_minutes)}; `memo` holds the ledger sizes seen so far."""
    found, starting = {}, []
    dpath = os.path.join(state, "dispatcher.json")
    disp = _json(dpath, {"pairs": {}})
    pairs = disp.get("pairs") if isinstance(disp, dict) else None
    if not isinstance(pairs, dict):
        raise Refused(f"{dpath}: wrong shape")
    seen = {}
    for key, rec in sorted(pairs.items()):
        if not isinstance(rec, dict) or not isinstance(rec.get("ledger"), str):
            continue
        name = os.path.basename(rec["ledger"])
        info = _stat(os.path.join(state, "ledgers", name))
        pstate, status = rec.get("state"), rec.get("status")
        if pstate == "starting":
            if rec.get("suspended") != "version-skew":
                starting.append(name)
            size, mtime = info or (0, now)
            prev = memo.get(name)
            if prev is None:
                seen[name] = {"size": size, "ts": min(now, mtime)}
            elif prev["size"] != size:
                seen[name] = {"size": size, "ts": now}
            else:
                seen[name] = prev
            idle = (now - seen[name]["ts"]) / 60
            if rec.get("suspended") == "version-skew":
                age = (now - info[1]) / 60 if info else 0.0
                why = rec.get("reason") or "pair suspended due to core version skew"
                found[(name, "version-incompatibility")] = (
                    f"pair suspended (version-skew): {why}",
                    max(age, 0.0),
                    {"reason": "version-incompatibility", "page": why[:PAGE_CAP]},
                )
            elif idle > stale:
                found[(name, "stale-run")] = (f"ledger {name} unchanged at {size} bytes for {idle:.0f} min", idle)
        elif pstate == "done" and status in BAD_END and isinstance(rec.get("escalation"), dict):
            esc = rec["escalation"]  # B2: the run ended in a typed escalation; send its reason and page
            age = (now - info[1]) / 60 if info else 0.0
            reason = esc.get("reason") if esc.get("reason") in REASONS else "blocker"
            page = esc.get("detail")[:PAGE_CAP] if isinstance(esc.get("detail"), str) else ""
            found[(name, "escalation")] = (f"run escalated to {esc.get('to')} at {esc.get('key')}", max(age, 0.0),
                                           {"reason": reason, "page": page})
        elif pstate == "failed-to-start" or (pstate == "done" and status in BAD_END):
            age = (now - info[1]) / 60 if info else 0.0
            if _is_version_incompat(rec):
                why = rec.get("reason") or f"pair ended with state={pstate} status={status}"
                found[(name, "version-incompatibility")] = (
                    f"version incompatibility: {why}",
                    max(age, 0.0),
                    {"reason": "version-incompatibility", "page": why[:PAGE_CAP]},
                )
            else:
                found[(name, "refused-run")] = (f"pair ended with state={pstate} status={status}", max(age, 0.0))
    memo.clear()
    memo.update(seen)
    locked, pid = _lock_pid(state)
    if pid is not None and starting and not _alive(pid):
        for name in starting:
            found[(name, "dead-serve")] = (f"serve.lock names pid {pid}, which is not alive; pair is still starting",
                                           (now - memo[name]["ts"]) / 60)
    if inbox and not locked:
        try:
            entries = list(os.scandir(inbox))
        except OSError as e:
            raise Refused(f"{inbox}: cannot list: {e.strerror}") from None
        for e in sorted(entries, key=lambda x: x.name):
            if e.name.startswith(".") or not e.name.endswith(".json") or not e.is_file(follow_symlinks=False):
                continue
            age = (now - e.stat(follow_symlinks=False).st_mtime) / 60
            if age > stale:
                found[(e.name, "unhandled-event")] = (f"inbox event {e.name} unhandled for {age:.0f} min and "
                                                      "serve has no lock", age)
    return found


_NAME = re.compile(r"[A-Za-z0-9_.-]{1,32}$")
_KEYS = {
    "macos": {"name", "type", "timeout"},
    "ntfy": {"name", "type", "timeout", "server", "topic_env", "token_env"},
    "webhook": {"name", "type", "timeout", "url_env", "body", "headers"},
    "command": {"name", "type", "timeout", "argv"},
}
DEFAULT_BODY = '{"text": ${message}}'


class Misconfigured(Exception):
    """A channel cannot be built from its settings or environment. The message holds no secret."""


class Failed(Exception):
    """A send failed. The message is a short reason without secrets."""


def _is_str(v):
    return isinstance(v, str) and v != ""


def _check_url(url, what):
    u = urllib.parse.urlsplit(url)
    if u.scheme == "https" and u.hostname:
        return
    if u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1"):
        return
    raise ValueError(f"{what} must be https (http only for localhost or 127.0.0.1)")


def _validate(i, ch):
    """Check one channel of notify.json; raises ValueError naming the problem."""
    if not isinstance(ch, dict):
        raise ValueError(f"channel {i} is not an object")
    kind = ch.get("type")
    if kind not in _KEYS:
        raise ValueError(f"channel {i}: type must be one of {', '.join(sorted(_KEYS))}")
    name = ch.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ValueError(f"channel {i}: name must match [A-Za-z0-9_.-]{{1,32}}")
    extra = set(ch) - _KEYS[kind]
    if extra:
        raise ValueError(f"channel {name}: unknown key {sorted(extra)[0]!r} (secrets belong in *_env variables)")
    t = ch.get("timeout", NOTIFY_TIMEOUT)
    if isinstance(t, bool) or not isinstance(t, (int, float)) or not 0 < t <= MAX_TIMEOUT:
        raise ValueError(f"channel {name}: timeout must be a number in (0, {MAX_TIMEOUT}]")
    if kind == "ntfy":
        if not _is_str(ch.get("server")) or not _is_str(ch.get("topic_env")):
            raise ValueError(f"channel {name}: ntfy needs server and topic_env")
        if "token_env" in ch and not _is_str(ch["token_env"]):
            raise ValueError(f"channel {name}: token_env must be a variable name")
        try:
            _check_url(ch["server"], f"channel {name}: server")
        except ValueError as e:
            raise ValueError(str(e)) from None
    elif kind == "webhook":
        if not _is_str(ch.get("url_env")):
            raise ValueError(f"channel {name}: webhook needs url_env")
        body = ch.get("body", DEFAULT_BODY)
        if not isinstance(body, str) or "${message}" not in body:
            raise ValueError(f"channel {name}: body must be a string containing ${{message}}")
        try:
            json.loads(body.replace("${message}", '"x"'))
        except ValueError:
            raise ValueError(f"channel {name}: body is not JSON once ${{message}} is filled in") from None
        hdrs = ch.get("headers", {})
        if not isinstance(hdrs, dict):
            raise ValueError(f"channel {name}: headers must be an object")
        for k, v in hdrs.items():
            if not _is_str(k) or not (isinstance(v, str) or (isinstance(v, dict) and set(v) == {"env"}
                                                              and _is_str(v["env"]))):
                raise ValueError(f"channel {name}: header {k!r} must be a string or {{\"env\": NAME}}")
    elif kind == "command":
        argv = ch.get("argv")
        if not isinstance(argv, list) or not argv or not all(_is_str(a) for a in argv):
            raise ValueError(f"channel {name}: argv must be a non-empty list of strings")


def _channels(state, cmd):
    """The configured channels (STATE/notify.json, then the legacy command as channel `cmd`); Refused when invalid."""
    path = os.path.join(state, "notify.json")
    doc = _json(path, {"channels": []}, CONFIG_CAP)
    chans = doc.get("channels") if isinstance(doc, dict) and set(doc) <= {"channels"} else None
    if not isinstance(chans, list):
        raise Refused(f'{path}: expected {{"channels": [...]}}')
    if len(chans) > MAX_CHANNELS:
        raise Refused(f"{path}: more than {MAX_CHANNELS} channels")
    try:
        for i, ch in enumerate(chans):
            _validate(i, ch)
        names = [c["name"] for c in chans] + (["cmd"] if cmd else [])
        if len(set(names)) != len(names):
            raise ValueError("channel names must be unique ('cmd' is taken by --notify-cmd / ORG_NOTIFY_CMD)")
    except ValueError as e:
        raise Refused(f"{path}: {e}") from None
    chans = [dict(c) for c in chans]
    if cmd:
        chans.append({"name": "cmd", "type": "command", "legacy": cmd})
    return chans


def _env(env, name):
    v = env.get(name)
    if not v:
        raise Misconfigured(f"environment variable {name} is not set")
    return v


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None  # a 3xx surfaces as an HTTP error; a redirect could leave https or leak a token


def _post(url, data, headers, timeout, what):
    try:
        _check_url(url, what)
    except ValueError as e:
        raise Misconfigured(str(e)) from None
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            r.read(RESPONSE_CAP)
    except urllib.error.HTTPError as e:
        raise Failed(f"HTTP {e.code}") from None
    except TimeoutError:
        raise Failed("timeout") from None
    except urllib.error.URLError as e:
        raise Failed(f"network error: {type(e.reason).__name__}") from None
    except (OSError, ValueError) as e:
        raise Failed(f"error: {type(e).__name__}") from None


def _send(ch, text, env):
    """Deliver `text` through one channel. Returns None; raises Misconfigured or Failed."""
    kind, timeout = ch["type"], ch.get("timeout", NOTIFY_TIMEOUT)
    if kind == "macos":
        argv = ["osascript", "-e", "on run argv", "-e", 'display notification (item 1 of argv) with title "watchdog"',
                "-e", "end run", text]
    elif kind == "command":
        if "legacy" in ch:
            try:
                argv = shlex.split(ch["legacy"])
            except ValueError:
                raise Misconfigured("the command does not split into an argv") from None
            if not argv:
                raise Misconfigured("the command is empty")
        else:
            argv = ch["argv"]
    elif kind == "ntfy":
        topic = _env(env, ch["topic_env"])
        headers = {"Title": "watchdog", "Content-Type": "text/plain; charset=utf-8"}
        if ch.get("token_env"):
            headers["Authorization"] = "Bearer " + _env(env, ch["token_env"])
        url = ch["server"].rstrip("/") + "/" + urllib.parse.quote(topic, safe="")
        return _post(url, text.encode("utf-8"), headers, timeout, "ntfy server")
    else:
        url = _env(env, ch["url_env"])
        headers = {"Content-Type": "application/json"}
        for k, v in ch.get("headers", {}).items():
            headers[k] = _env(env, v["env"]) if isinstance(v, dict) else v
        body = ch.get("body", DEFAULT_BODY).replace("${message}", json.dumps(text))
        return _post(url, body.encode("utf-8"), headers, timeout, "webhook url")
    try:
        res = subprocess.run(argv, input=text, text=True, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise Failed("timeout") from None
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise Failed(f"error: {type(e).__name__}") from None
    if res.returncode != 0:
        raise Failed(f"exit {res.returncode}")


def _fire(chans, text, env):
    """Send to every channel in `chans` at once, each in its own daemon thread. {name: (status, reason)}."""
    out = {}

    def run(ch):
        try:
            _send(ch, text, env)
            out[ch["name"]] = ("ok", "")
        except Misconfigured as e:
            out[ch["name"]] = ("misconfigured", str(e))
        except Failed as e:
            out[ch["name"]] = ("failed", str(e))
        except Exception as e:  # one channel must never take the loop down
            out[ch["name"]] = ("failed", f"error: {type(e).__name__}")

    threads = [threading.Thread(target=run, args=(ch,), daemon=True) for ch in chans]
    for t in threads:
        t.start()
    deadline = time.monotonic() + max((c.get("timeout", NOTIFY_TIMEOUT) for c in chans), default=0) + 2
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    return {c["name"]: out.get(c["name"], ("pending", "no answer in time")) for c in chans}


def _record(rec, results):
    for name, (status, reason) in results.items():
        old = rec["channels"].get(name, {})
        n = old.get("n", 0) + 1
        if status != "ok" and n >= MAX_ATTEMPTS:
            status = "gave_up"
        rec["channels"][name] = {"s": status, "n": n, "r": reason if status == "failed" else ""}
        if status in ("misconfigured", "failed", "gave_up") and reason:
            _say(f"watchdog: channel {name}: {status}: {reason}")


def _render(c):
    return f"failed: {c['r']}" if c["s"] == "failed" else c["s"]


def _delivered(rec):
    return any(c["s"] == "ok" for c in rec["channels"].values())


def _poll(state, inbox, stale, cmd, env, now):
    wpath = os.path.join(state, "watchdog.json")
    mem = _json(wpath, {})
    memo, active = mem.get("ledgers", {}), mem.get("active", {})
    chans = _channels(state, cmd)
    found = _conditions(state, inbox, stale, now, memo)
    ids = {f"{run}|{kind}": (run, kind, ev) for (run, kind), ev in found.items()}
    active = {k: v for k, v in active.items() if k in ids}  # a cleared condition may fire again
    for rec in active.values():
        if "channels" not in rec:  # written by a watchdog from before notify channels
            rec["channels"] = {"cmd": {"s": "ok", "n": 1}} if rec.get("notified") else {}
            rec["polls"] = 0
    for ident, (run, kind, (evidence, age, *more)) in sorted(ids.items()):
        rec = active.get(ident)
        typed = more[0] if more else None
        reason = typed["reason"] if typed else "blocker"
        text = f"{reason}: escalation {run}: {typed['page']}" if typed else f"blocker: {kind} {run}: {evidence}"
        if rec is None:
            rec = active[ident] = {"channels": {}, "polls": 0}
            _record(rec, _fire(chans, text, env))
            line = {"ts": _iso(now), "reason": reason, "kind": kind, "run": run, "evidence": evidence,
                    "age_minutes": round(age, 1),
                    "notified": {n: _render(c) for n, c in rec["channels"].items()}}
            if typed:
                line["page"] = typed["page"]
            if chans and not _delivered(rec):
                line["notify_failed"] = True
            _append(os.path.join(state, "escalations.jsonl"), json.dumps(line, sort_keys=True) + "\n")
        else:
            rec["polls"] += 1
            if rec["polls"] == 1 or rec["polls"] % 5 == 0:
                done = _delivered(rec)
                todo = [c for c in chans if rec["channels"].get(c["name"], {"s": "new"})["s"] not in ("ok", "gave_up")
                        and (c["name"] in rec["channels"] or not done)]
                _record(rec, _fire(todo, text, env))
        if not _delivered(rec):
            _say(text)
    degraded = any(not _delivered(r) for r in active.values())
    _write(wpath, json.dumps({"ledgers": memo, "active": active}, sort_keys=True))
    _write(os.path.join(state, "watchdog.heartbeat"),
           _iso(now) + "\nnotify_health: " + ("degraded" if degraded else "ok") + "\n")


def _test_notify(chans, env):
    if not chans:
        _say("watchdog: no channels configured")
        return 1
    res = _fire(chans, f"watchdog test message {_iso(time.time())}: this is a test, nothing is stuck", env)
    bad = 0
    for ch in chans:
        status, reason = res[ch["name"]]
        print(f"{ch['name']} " + (status if status == "ok" else f"{status}: {reason}"))
        bad += status != "ok"
    return 1 if bad else 0


def _parser():
    p = argparse.ArgumentParser(prog="watchdog.py", description="Escalate stuck organization runs to a human.")
    p.add_argument("--state", required=True, help="the state directory `org.py serve` uses")
    p.add_argument("--inbox", help="the inbox directory (enables the unhandled-event check)")
    p.add_argument("--stale-minutes", type=float, default=30.0)
    p.add_argument("--poll", type=float, default=60.0, metavar="SECONDS")
    p.add_argument("--once", action="store_true", help="poll once, then exit")
    p.add_argument("--notify-cmd", help="one extra command channel `cmd`; gets the message on stdin (default: env ORG_NOTIFY_CMD)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--test-notify", action="store_true", help="send a test message through every channel, then exit")
    g.add_argument("--list-channels", action="store_true", help="print each channel's name and type, then exit")
    return p


def main(argv=None, *, now=time.time, sleep=time.sleep, env=None):
    args = _parser().parse_args(argv)
    env = os.environ if env is None else env
    cmd = args.notify_cmd or env.get("ORG_NOTIFY_CMD") or None
    state = os.path.abspath(args.state)
    inbox = os.path.abspath(args.inbox) if args.inbox else None
    if not os.path.isdir(state):
        _say(f"watchdog: {state}: the state directory is not a directory")
        return 2
    if args.test_notify or args.list_channels:
        try:
            chans = _channels(state, cmd)
        except Refused as e:
            _say(f"watchdog: {e}")
            return 2
        if args.list_channels:
            for ch in chans:
                print(ch["name"], ch["type"])
            return 0
        return _test_notify(chans, env)
    while True:
        try:
            _poll(state, inbox, args.stale_minutes, cmd, env, now())
        except (Refused, OSError) as e:
            _say(f"watchdog: {e}")
            return 2
        if args.once:
            return 0
        sleep(args.poll)


if __name__ == "__main__":
    sys.exit(main())
