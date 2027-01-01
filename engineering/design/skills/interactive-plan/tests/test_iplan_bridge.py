"""Loopback bridge: auth, origin and size limits, event flow, review threads, suggestions,
live reload.

Run: python3 -m pytest engineering/design/skills/interactive-plan/tests
"""
import copy
import http.client
import importlib.util
import json
import os
import pathlib
import re
import socket
import stat
import threading
import time

import pytest

HERE = pathlib.Path(__file__).resolve().parent
SKILL = HERE.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SKILL / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _loopback_ok():
    try:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
        return True
    except OSError:
        return False


# Some build sandboxes forbid binding even a loopback port; skip rather than fail there.
pytestmark = pytest.mark.skipif(not _loopback_ok(), reason="loopback sockets are not available here")

bridge_mod = _load("bridge")
SAMPLE = json.loads((SKILL / "assets" / "content.sample.json").read_text(encoding="utf-8"))
PID = "/sections/0/blocks/0/text"
TEXT = SAMPLE["sections"][0]["blocks"][0]["text"]


@pytest.fixture
def b(tmp_path):
    content = tmp_path / "plan.json"
    content.write_text(json.dumps(SAMPLE))
    br = bridge_mod.Bridge(content_path=content, state_dir=tmp_path / "run")
    br.start()
    yield br
    br.stop()


def call(b, method, path, body=None, token=None, headers=None, host=None, raw=None):
    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=10)
    h = {"Host": host or f"127.0.0.1:{b.port}"}
    if token:
        h["X-Plan-Token"] = token
    if body is not None or raw is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    data = raw if raw is not None else (json.dumps(body) if body is not None else None)
    conn.request(method, path, body=data, headers=h)
    r = conn.getresponse()
    payload = r.read()
    conn.close()
    return r.status, dict(r.getheaders()), payload


def jcall(b, *a, **k):
    status, headers, payload = call(b, *a, **k)
    return status, (json.loads(payload) if payload else None)


def post(b, body, who="page"):
    return jcall(b, "POST", "/event", body, token=b.page_token if who == "page" else b.agent_token)


COMMENT = {"v": 1, "kind": "comment", "text": "tighten the worker cap",
           "anchor": {"section": "overview"}}


def comment(b, **anchor):
    ev = copy.deepcopy(COMMENT)
    ev["anchor"].update(anchor)
    status, out = post(b, ev)
    assert status == 200, out
    return out


def suggest(b, start, end, ins, who="agent", pid=PID):
    status, out = post(b, {"v": 1, "kind": "suggest", "ins": ins,
                           "anchor": {"section": "overview", "pid": pid, "quote": TEXT[start:end],
                                      "start": start, "end": end}}, who)
    assert status == 200, out
    return out


def threads(b):
    status, out = jcall(b, "GET", "/threads", token=b.page_token)
    assert status == 200
    return {t["id"]: t for t in out["threads"]}


def plan_text(tmp_path):
    return json.loads((tmp_path / "plan.json").read_text(encoding="utf-8"))["sections"][0]["blocks"][0]["text"]


# ---- binding and tokens -------------------------------------------------------------

def test_binds_loopback_only(b):
    assert b.host == "127.0.0.1"
    assert b.url.startswith(f"http://127.0.0.1:{b.port}/")
    assert "t=" + b.page_token in b.url


def test_port_is_random_first_run_and_sticky_afterwards(tmp_path):
    c = tmp_path / "plan.json"
    c.write_text(json.dumps(SAMPLE))
    first = bridge_mod.Bridge(content_path=c, state_dir=tmp_path / "run")
    first.start()
    port = first.port
    first.stop()
    assert port > 1023
    second = bridge_mod.Bridge(content_path=c, state_dir=tmp_path / "run")
    second.start()
    try:
        assert second.port == port  # same origin, so the page keeps its saved drafts
        assert second.page_token != first.page_token
    finally:
        second.stop()


def test_tokens_are_distinct_and_long(b):
    assert b.page_token != b.agent_token
    assert len(b.page_token) >= 32 and len(b.agent_token) >= 32


def test_run_file_is_private_and_holds_agent_token(b):
    run = b.state_dir / "run.json"
    assert stat.S_IMODE(os.stat(run).st_mode) == 0o600
    data = json.loads(run.read_text(encoding="utf-8"))
    assert data["agent_token"] == b.agent_token
    assert data["port"] == b.port
    assert "page_token" in data
    assert data["threads_file"].endswith("plan.threads.json")


# ---- page serving and request hygiene -------------------------------------------------

def test_page_requires_token(b):
    assert call(b, "GET", "/")[0] == 401
    assert call(b, "GET", "/?t=wrong")[0] == 401
    status, headers, body = call(b, "GET", "/?t=" + b.page_token)
    assert status == 200
    assert b"<title>" in body


def test_agent_token_cannot_load_the_page(b):
    assert call(b, "GET", "/?t=" + b.agent_token)[0] == 403


def test_page_sets_csp_and_no_referrer(b):
    _, headers, _ = call(b, "GET", "/?t=" + b.page_token)
    h = {k.lower(): v for k, v in headers.items()}
    csp = h["content-security-policy"]
    assert "default-src 'none'" in csp
    assert "connect-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert h["referrer-policy"] == "no-referrer"
    assert h["x-content-type-options"] == "nosniff"
    assert h["cache-control"] == "no-store"


def test_rebinding_host_header_rejected(b):
    assert call(b, "GET", "/content", token=b.page_token, host="evil.example")[0] == 403
    assert call(b, "GET", "/content", token=b.page_token, host=f"evil.example:{b.port}")[0] == 403


def test_localhost_host_header_allowed(b):
    assert call(b, "GET", "/content", token=b.page_token, host=f"localhost:{b.port}")[0] == 200


def test_cross_origin_post_rejected(b):
    status, _, _ = call(b, "POST", "/event", COMMENT, token=b.page_token,
                        headers={"Origin": "https://evil.example"})
    assert status == 403


def test_same_origin_post_allowed(b):
    status, _, _ = call(b, "POST", "/event", COMMENT, token=b.page_token,
                        headers={"Origin": f"http://127.0.0.1:{b.port}"})
    assert status == 200


def test_oversize_body_rejected(b):
    big = dict(COMMENT, text="x" * 40000)
    assert call(b, "POST", "/event", big, token=b.page_token)[0] == 413


def test_non_json_content_type_rejected(b):
    status, _, _ = call(b, "POST", "/event", raw="v=1", token=b.page_token,
                        headers={"Content-Type": "text/plain"})
    assert status == 415


def test_invalid_json_rejected(b):
    assert call(b, "POST", "/event", raw="{not json", token=b.page_token)[0] == 400


def test_endpoints_need_token(b):
    for method, path in [("GET", "/content"), ("GET", "/state"), ("GET", "/threads"),
                         ("GET", "/poll?since=0"), ("GET", "/events"), ("POST", "/event")]:
        status, _, _ = call(b, method, path, COMMENT if method == "POST" else None)
        assert status == 401, path


def test_unknown_path_is_404(b):
    assert call(b, "GET", "/etc/passwd", token=b.page_token)[0] == 404
    assert call(b, "GET", "/../run.json", token=b.page_token)[0] == 404


# ---- roles ----------------------------------------------------------------------------------

def test_page_token_cannot_post_status(b):
    status, _ = post(b, {"v": 1, "kind": "status", "state": "idle", "text": ""})
    assert status == 403


def test_agent_token_cannot_comment_resolve_or_decide(b):
    t = comment(b)
    assert post(b, COMMENT, "agent")[0] == 403
    assert post(b, {"v": 1, "kind": "resolve", "to": t["id"], "resolved": True}, "agent")[0] == 403
    assert post(b, {"v": 1, "kind": "decide", "to": t["id"], "decision": "accept"}, "agent")[0] == 403


def test_source_is_set_by_server_not_client(b):
    assert post(b, dict(COMMENT, source="agent"))[0] == 400  # unknown field
    status, ev = post(b, COMMENT)
    assert ev["source"] == "page"
    assert ev["id"].startswith("e") and ev["seq"] >= 1 and "ts" in ev


# ---- threads: one per comment, replies, resolve ---------------------------------------------

def test_each_comment_opens_its_own_thread_with_its_event_id(b):
    one, two = comment(b), comment(b, section="tiers")
    ts = threads(b)
    assert set(ts) == {one["id"], two["id"]}
    assert ts[one["id"]]["anchor"]["section"] == "overview"
    assert ts[two["id"]]["anchor"]["section"] == "tiers"
    assert ts[one["id"]]["messages"][0]["text"] == "tighten the worker cap"
    assert ts[one["id"]]["messages"][0]["author"] == "user"
    assert ts[one["id"]]["type"] == "comment" and ts[one["id"]]["status"] == "open"


def test_sidecar_file_sits_next_to_content_and_is_versioned(b, tmp_path):
    t = comment(b)
    side = tmp_path / "plan.threads.json"
    data = json.loads(side.read_text(encoding="utf-8"))
    assert data["schema"] == "interactive-plan/threads/1"
    assert [x["id"] for x in data["threads"]] == [t["id"]]


def test_sidecar_survives_a_restart(tmp_path):
    c = tmp_path / "plan.json"
    c.write_text(json.dumps(SAMPLE))
    first = bridge_mod.Bridge(content_path=c, state_dir=tmp_path / "run")
    first.start()
    t = comment(first)
    first.stop()
    second = bridge_mod.Bridge(content_path=c, state_dir=tmp_path / "run")
    second.start()
    try:
        assert t["id"] in threads(second)
        later = comment(second)
        assert int(later["id"][1:]) > int(t["id"][1:])  # ids never repeat
    finally:
        second.stop()


def test_agent_reply_joins_the_same_thread_and_never_resolves(b):
    t = comment(b)
    status, rep = post(b, {"v": 1, "kind": "reply", "to": t["id"],
                           "text": "done: cap is now 8"}, "agent")
    assert status == 200 and rep["source"] == "agent"
    th = threads(b)[t["id"]]
    assert [m["author"] for m in th["messages"]] == ["user", "agent"]
    assert th["messages"][1]["text"].startswith("done:")
    assert th["status"] == "open"


def test_user_reply_joins_the_thread(b):
    t = comment(b)
    assert post(b, {"v": 1, "kind": "reply", "to": t["id"], "text": "also here"})[0] == 200
    assert [m["author"] for m in threads(b)[t["id"]]["messages"]] == ["user", "user"]


def test_reply_to_unknown_thread_is_404(b):
    status, _ = post(b, {"v": 1, "kind": "reply", "to": "e999", "text": "x"}, "agent")
    assert status == 404


def test_only_the_page_resolves_and_reopens(b):
    t = comment(b)
    assert post(b, {"v": 1, "kind": "resolve", "to": t["id"], "resolved": True})[0] == 200
    assert threads(b)[t["id"]]["status"] == "resolved"
    assert post(b, {"v": 1, "kind": "resolve", "to": t["id"], "resolved": False})[0] == 200
    assert threads(b)[t["id"]]["status"] == "open"


def test_whole_page_note_is_a_thread_on_the_reserved_page_section(b):
    q = comment(b, section="_page")
    th = threads(b)[q["id"]]
    assert th["type"] == "comment" and th["anchor"]["section"] == "_page"
    post(b, {"v": 1, "kind": "reply", "to": q["id"], "text": "Keys have no scopes."}, "agent")
    assert len(threads(b)[q["id"]]["messages"]) == 2


# ---- suggestions ------------------------------------------------------------------------------

def test_agent_suggestion_is_a_pending_thread(b):
    s = suggest(b, 0, 5, "Write")
    th = threads(b)[s["id"]]
    assert th["type"] == "suggestion"
    assert th["suggestion"] == {"del": "State", "ins": "Write", "state": "pending"}
    assert th["messages"][0]["author"] == "agent"
    assert th["anchor"]["pid"] == PID


def test_user_suggestion_is_also_pending(b):
    s = suggest(b, 0, 5, "Write", who="page")
    assert threads(b)[s["id"]]["messages"][0]["author"] == "user"


def test_accept_applies_the_edit_to_the_content_file(b, tmp_path):
    s = suggest(b, 0, 5, "Write")
    status, out = post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "accept"})
    assert status == 200
    assert plan_text(tmp_path) == "Write" + TEXT[5:]
    th = threads(b)[s["id"]]
    assert th["suggestion"]["state"] == "accepted"
    assert th["status"] == "resolved"  # the user decided, so the user's action closes it


def test_accept_triggers_a_content_event(b, tmp_path):
    s = suggest(b, 0, 5, "Write")
    post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "accept"})
    _, out = jcall(b, "GET", "/poll?since=0&wait=3&kinds=content", token=b.agent_token)
    assert out["events"] and out["events"][0]["kind"] == "content"


def test_reject_leaves_the_content_alone(b, tmp_path):
    s = suggest(b, 0, 5, "Write")
    assert post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "reject"})[0] == 200
    assert plan_text(tmp_path) == TEXT
    assert threads(b)[s["id"]]["suggestion"]["state"] == "rejected"


def test_deletion_and_insertion_suggestions_apply(b, tmp_path):
    s = suggest(b, 0, 6, "")  # delete "State "
    post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "accept"})
    assert plan_text(tmp_path) == TEXT[6:]
    s2 = suggest(b, 0, 0, ">> ")
    post(b, {"v": 1, "kind": "decide", "to": s2["id"], "decision": "accept"})
    assert plan_text(tmp_path) == ">> " + TEXT[6:]


def test_stale_suggestion_conflicts_and_changes_nothing(b, tmp_path):
    s = suggest(b, 0, 5, "Write")
    edited = copy.deepcopy(SAMPLE)
    edited["sections"][0]["blocks"][0]["text"] = "Different opening. " + TEXT
    (tmp_path / "plan.json").write_text(json.dumps(edited))
    status, out = post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "accept"})
    assert status == 409
    assert plan_text(tmp_path) == "Different opening. " + TEXT
    th = threads(b)[s["id"]]
    assert th["suggestion"]["state"] == "conflict" and th["status"] == "open"


def test_accept_shifts_later_pending_suggestions_on_the_same_text(b, tmp_path):
    word = "goal"
    at = TEXT.index(word)
    first = suggest(b, 0, 5, "Write down")          # +5 characters
    second = suggest(b, at, at + len(word), "aim")
    post(b, {"v": 1, "kind": "decide", "to": first["id"], "decision": "accept"})
    shifted = threads(b)[second["id"]]["anchor"]
    assert shifted["start"] == at + 5 and shifted["end"] == at + 5 + len(word)
    post(b, {"v": 1, "kind": "decide", "to": second["id"], "decision": "accept"})
    expected = ("Write down" + TEXT[5:at] + "aim" + TEXT[at + len(word):])
    assert plan_text(tmp_path) == expected


def test_overlapping_suggestion_becomes_a_conflict_after_accept(b, tmp_path):
    first = suggest(b, 0, 8, "Begin")
    second = suggest(b, 3, 10, "xx")
    post(b, {"v": 1, "kind": "decide", "to": first["id"], "decision": "accept"})
    assert threads(b)[second["id"]]["suggestion"]["state"] == "conflict"


def test_decide_on_a_comment_thread_is_rejected(b):
    t = comment(b)
    status, _ = post(b, {"v": 1, "kind": "decide", "to": t["id"], "decision": "accept"})
    assert status == 409


def test_suggest_on_a_missing_path_is_rejected(b, tmp_path):
    s = suggest(b, 0, 5, "Write", pid="/sections/9/blocks/0/text")
    status, _ = post(b, {"v": 1, "kind": "decide", "to": s["id"], "decision": "accept"})
    assert status == 409


# ---- presence, typing and mode ------------------------------------------------------------------

PRESENCE = {"v": 1, "kind": "presence", "sharing": {"pointer": True, "selection": True},
            "visible": True, "typing": True, "mode": "suggesting"}


def test_state_reports_mode_and_typing(b):
    assert post(b, PRESENCE)[0] == 200
    _, state = jcall(b, "GET", "/state", token=b.agent_token)
    assert state["mode"] == "suggesting"
    assert state["typing"] is True


def test_typing_expires_if_the_page_goes_quiet(tmp_path):
    c = tmp_path / "plan.json"
    c.write_text(json.dumps(SAMPLE))
    br = bridge_mod.Bridge(content_path=c, state_dir=tmp_path / "run")
    br.typing_ttl = 0.3
    br.start()
    try:
        post(br, PRESENCE)
        assert jcall(br, "GET", "/state", token=br.agent_token)[1]["typing"] is True
        time.sleep(0.5)
        assert jcall(br, "GET", "/state", token=br.agent_token)[1]["typing"] is False
    finally:
        br.stop()


def test_mode_defaults_to_editing_before_any_presence(b):
    _, state = jcall(b, "GET", "/state", token=b.agent_token)
    assert state["mode"] == "editing" and state["typing"] is False


# ---- event flow ---------------------------------------------------------------------------------

def test_durable_events_are_logged_to_jsonl_and_polled(b):
    t = comment(b)
    lines = (b.state_dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
    assert any(json.loads(l)["id"] == t["id"] for l in lines)
    _, out = jcall(b, "GET", "/poll?since=0&wait=0", token=b.agent_token)
    assert [e["id"] for e in out["events"]] == [t["id"]]
    assert out["next"] >= t["seq"]


def test_poll_can_filter_by_source(b):
    t = comment(b)
    post(b, {"v": 1, "kind": "reply", "to": t["id"], "text": "done: x"}, "agent")
    _, out = jcall(b, "GET", "/poll?since=0&wait=0&source=page", token=b.agent_token)
    assert [e["source"] for e in out["events"]] == ["page"]


def test_pointer_and_selection_are_ephemeral_but_in_state(b):
    ptr = {"v": 1, "kind": "pointer",
           "target": {"section": "tiers", "pid": "/sections/1/blocks/2", "excerpt": "Lead"}}
    sel = {"v": 1, "kind": "selection", "section": "tests", "pid": "/sections/3/blocks/1",
           "text": "No entry"}
    assert post(b, ptr)[0] == 200
    time.sleep(0.06)
    assert post(b, sel)[0] == 200
    log = b.state_dir / "events.jsonl"
    text = log.read_text(encoding="utf-8") if log.exists() else ""
    assert "pointer" not in text and "selection" not in text
    _, state = jcall(b, "GET", "/state", token=b.agent_token)
    assert state["pointer"]["target"]["pid"] == "/sections/1/blocks/2"
    assert state["selection"]["text"] == "No entry"


def test_poll_default_kinds_exclude_ephemeral(b):
    post(b, {"v": 1, "kind": "pointer", "target": {"section": "a", "pid": "/a", "excerpt": "x"}})
    _, out = jcall(b, "GET", "/poll?since=0&wait=0", token=b.agent_token)
    assert out["events"] == []
    _, out = jcall(b, "GET", "/poll?since=0&wait=0&kinds=pointer", token=b.agent_token)
    assert [e["kind"] for e in out["events"]] == ["pointer"]


def test_long_poll_wakes_on_new_comment(b):
    got = {}

    def waiter():
        got["r"] = jcall(b, "GET", "/poll?since=0&wait=8", token=b.agent_token)

    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.4)
    start = time.time()
    comment(b)
    t.join(10)
    assert not t.is_alive()
    assert time.time() - start < 3
    assert got["r"][1]["events"][0]["kind"] == "comment"


def test_sse_streams_events(b):
    s = socket.create_connection(("127.0.0.1", b.port), timeout=5)
    s.sendall((f"GET /events?t={b.page_token} HTTP/1.1\r\nHost: 127.0.0.1:{b.port}\r\n"
               "Accept: text/event-stream\r\n\r\n").encode())
    buf = b""
    while b"text/event-stream" not in buf:
        buf += s.recv(4096)
    comment(b)
    deadline = time.time() + 5
    while b"event: comment" not in buf and time.time() < deadline:
        buf += s.recv(4096)
    s.close()
    assert b"event: comment" in buf
    assert b"tighten the worker cap" in buf


def test_ephemeral_events_are_rate_limited(b):
    ptr = {"v": 1, "kind": "pointer", "target": {"section": "a", "pid": "/a", "excerpt": "x"}}
    codes = [post(b, ptr)[0] for _ in range(60)]
    assert 429 in codes
    assert codes[0] == 200


# ---- content and live reload ----------------------------------------------------------------------

def test_content_is_served_with_revision(b):
    status, out = jcall(b, "GET", "/content", token=b.page_token)
    assert status == 200
    assert out["content"]["title"] == SAMPLE["title"]
    assert len(out["rev"]) >= 8


def test_content_edit_emits_reload_event_within_three_seconds(b, tmp_path):
    _, before = jcall(b, "GET", "/content", token=b.page_token)
    edited = copy.deepcopy(SAMPLE)
    edited["title"] = "Edited by the agent"
    start = time.time()
    (tmp_path / "plan.json").write_text(json.dumps(edited))
    status, out = jcall(b, "GET", "/poll?since=0&wait=3&kinds=content", token=b.agent_token)
    elapsed = time.time() - start
    assert status == 200
    assert out["events"] and out["events"][0]["kind"] == "content"
    assert out["events"][0]["rev"] != before["rev"]
    assert elapsed < 3.5
    _, after = jcall(b, "GET", "/content", token=b.page_token)
    assert after["content"]["title"] == "Edited by the agent"
    assert after["rev"] == out["events"][0]["rev"]


def test_invalid_edit_keeps_last_good_content_and_reports(b, tmp_path):
    (tmp_path / "plan.json").write_text("{broken")
    _, out = jcall(b, "GET", "/poll?since=0&wait=3&kinds=content_error", token=b.agent_token)
    assert out["events"] and out["events"][0]["kind"] == "content_error"
    assert out["events"][0]["message"]
    _, now = jcall(b, "GET", "/content", token=b.page_token)
    assert now["content"]["title"] == SAMPLE["title"]


def test_schema_invalid_edit_is_reported(b, tmp_path):
    bad = copy.deepcopy(SAMPLE)
    bad["sections"][0]["blocks"].append({"type": "html", "html": "<script>1</script>"})
    (tmp_path / "plan.json").write_text(json.dumps(bad))
    _, out = jcall(b, "GET", "/poll?since=0&wait=3&kinds=content_error", token=b.agent_token)
    assert out["events"][0]["kind"] == "content_error"


def test_page_receives_content_event_over_sse(b, tmp_path):
    s = socket.create_connection(("127.0.0.1", b.port), timeout=6)
    s.sendall((f"GET /events?t={b.page_token} HTTP/1.1\r\nHost: 127.0.0.1:{b.port}\r\n"
               "Accept: text/event-stream\r\n\r\n").encode())
    buf = b""
    while b"text/event-stream" not in buf:
        buf += s.recv(4096)
    edited = copy.deepcopy(SAMPLE)
    edited["subtitle"] = "changed"
    (tmp_path / "plan.json").write_text(json.dumps(edited))
    deadline = time.time() + 4
    while b"event: content" not in buf and time.time() < deadline:
        try:
            buf += s.recv(4096)
        except socket.timeout:
            break
    s.close()
    assert b"event: content" in buf


# ---- command line helpers ------------------------------------------------------------------------------

def test_cli_suggest_finds_the_text_and_posts_a_suggestion(b, tmp_path, capsys):
    rc = bridge_mod.main(["suggest", "--run", str(b.state_dir), "--pid", PID,
                          "--find", "State the goal", "--ins", "Name the goal"])
    assert rc == 0
    s = json.loads(capsys.readouterr().out)
    th = threads(b)[s["id"]]
    assert th["suggestion"]["del"] == "State the goal"
    assert th["anchor"]["start"] == TEXT.index("State the goal")


def test_cli_suggest_refuses_an_ambiguous_match(b, capsys):
    with pytest.raises(SystemExit) as e:
        bridge_mod.main(["suggest", "--run", str(b.state_dir), "--pid", PID,
                         "--find", " ", "--ins", "_"])
    assert "more than once" in str(e.value)


def test_cli_reply_done_prefixes_the_text(b, capsys):
    t = comment(b)
    bridge_mod.main(["reply", "--run", str(b.state_dir), "--to", t["id"], "--done", "cap is 8"])
    capsys.readouterr()
    assert threads(b)[t["id"]]["messages"][-1]["text"] == "done: cap is 8"


# ---- POST /reply: the short form for an agent ---------------------------------------------------------

def test_reply_endpoint_takes_thread_id_and_text(b):
    t = comment(b)
    status, out = jcall(b, "POST", "/reply", {"threadId": t["id"], "text": "done: cap is 8"},
                        token=b.agent_token)
    assert status == 200
    assert out["source"] == "agent" and out["kind"] == "reply" and out["to"] == t["id"]
    assert threads(b)[t["id"]]["messages"][-1]["text"] == "done: cap is 8"
    assert threads(b)[t["id"]]["status"] == "open"


def test_reply_endpoint_needs_a_token_and_a_valid_body(b):
    t = comment(b)
    assert call(b, "POST", "/reply", {"threadId": t["id"], "text": "x"})[0] == 401
    assert jcall(b, "POST", "/reply", {"threadId": t["id"]}, token=b.agent_token)[0] == 400
    assert jcall(b, "POST", "/reply", {"threadId": "e999", "text": "x"}, token=b.agent_token)[0] == 404
    assert jcall(b, "POST", "/reply", {"threadId": t["id"], "text": "x", "extra": 1},
                 token=b.agent_token)[0] == 400
    assert jcall(b, "POST", "/reply", {"threadId": "../x", "text": "x"}, token=b.agent_token)[0] == 400


def test_reply_endpoint_reaches_a_page_listening_on_sse(b):
    t = comment(b)
    s = socket.create_connection(("127.0.0.1", b.port), timeout=5)
    s.sendall((f"GET /events?t={b.page_token} HTTP/1.1\r\nHost: 127.0.0.1:{b.port}\r\n"
               "Accept: text/event-stream\r\n\r\n").encode())
    buf = b""
    while b"text/event-stream" not in buf:
        buf += s.recv(4096)
    jcall(b, "POST", "/reply", {"threadId": t["id"], "text": "live reply"}, token=b.agent_token)
    deadline = time.time() + 5
    while b"live reply" not in buf and time.time() < deadline:
        buf += s.recv(4096)
    s.close()
    assert b"event: reply" in buf and b"live reply" in buf


# ---- template live reload --------------------------------------------------------------------------

def test_template_edit_emits_a_template_event_within_three_seconds(tmp_path):
    tpl = tmp_path / "template.html"
    tpl.write_text((SKILL / "assets" / "template.html").read_text(encoding="utf-8"))
    content = tmp_path / "plan.json"
    content.write_text(json.dumps(SAMPLE))
    br = bridge_mod.Bridge(content_path=content, template_path=tpl, state_dir=tmp_path / "run")
    br.start()
    try:
        start = time.time()
        tpl.write_text(tpl.read_text(encoding="utf-8") + "\n<!-- changed -->\n")
        _, out = jcall(br, "GET", "/poll?since=0&wait=3&kinds=template", token=br.agent_token)
        assert out["events"] and out["events"][0]["kind"] == "template"
        assert len(out["events"][0]["rev"]) >= 8
        assert time.time() - start < 3.5
        status, _, body = call(br, "GET", "/?t=" + br.page_token)
        assert status == 200 and b"<!-- changed -->" in body
    finally:
        br.stop()


def test_unchanged_template_emits_nothing(b):
    _, out = jcall(b, "GET", "/poll?since=0&wait=1&kinds=template", token=b.agent_token)
    assert out["events"] == []


def test_page_receives_template_event_over_sse(tmp_path):
    tpl = tmp_path / "template.html"
    tpl.write_text((SKILL / "assets" / "template.html").read_text(encoding="utf-8"))
    content = tmp_path / "plan.json"
    content.write_text(json.dumps(SAMPLE))
    br = bridge_mod.Bridge(content_path=content, template_path=tpl, state_dir=tmp_path / "run")
    br.start()
    try:
        s = socket.create_connection(("127.0.0.1", br.port), timeout=6)
        s.sendall((f"GET /events?t={br.page_token} HTTP/1.1\r\nHost: 127.0.0.1:{br.port}\r\n"
                   "Accept: text/event-stream\r\n\r\n").encode())
        buf = b""
        while b"text/event-stream" not in buf:
            buf += s.recv(4096)
        tpl.write_text(tpl.read_text(encoding="utf-8") + "\n<!-- again -->\n")
        deadline = time.time() + 4
        while b"event: template" not in buf and time.time() < deadline:
            try:
                buf += s.recv(4096)
            except socket.timeout:
                break
        s.close()
        assert b"event: template" in buf
    finally:
        br.stop()


# ---- cookie: a bare reload keeps working --------------------------------------------------------------

def cookie_of(headers):
    """The name=value pair and the attribute list of the Set-Cookie header, or (None, [])."""
    raw = {k.lower(): v for k, v in headers.items()}.get("set-cookie")
    if not raw:
        return None, []
    parts = [p.strip() for p in raw.split(";")]
    return parts[0], parts[1:]


def with_cookie(b, token=None):
    name = f"plan_t_{b.port}"
    return {"Cookie": f"{name}={token if token is not None else b.page_token}"}


def test_valid_token_sets_a_strict_httponly_cookie_named_for_the_port(b):
    status, headers, _ = call(b, "GET", "/?t=" + b.page_token)
    pair, attrs = cookie_of(headers)
    assert status == 200 and pair == f"plan_t_{b.port}={b.page_token}"
    low = [a.lower() for a in attrs]
    assert "httponly" in low and "samesite=strict" in low and "path=/" in low
    assert not any(a.startswith("domain") for a in low)       # host-only, never a parent domain
    assert not any(a.startswith(("max-age", "expires")) for a in low)   # a session cookie


def test_bare_reload_works_after_the_first_visit(b):
    assert call(b, "GET", "/")[0] == 401                       # a fresh browser with no cookie
    status, headers, body = call(b, "GET", "/", headers=with_cookie(b))
    assert status == 200 and b"<title>" in body                # Cmd+R, a new tab on the bare URL
    assert jcall(b, "GET", "/content", headers=with_cookie(b))[0] == 200
    assert jcall(b, "GET", "/threads", headers=with_cookie(b))[0] == 200


def test_event_stream_reconnects_on_the_cookie(b):
    s = socket.create_connection(("127.0.0.1", b.port), timeout=5)
    s.sendall((f"GET /events HTTP/1.1\r\nHost: 127.0.0.1:{b.port}\r\nCookie: plan_t_{b.port}={b.page_token}\r\n"
               "Accept: text/event-stream\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        buf += s.recv(4096)
    s.close()
    assert re.match(rb"HTTP/1\.[01] 200", buf) and b"text/event-stream" in buf


def test_missing_or_wrong_token_gets_401_and_no_page_content(b):
    for hdrs, path in [(None, "/"), (None, "/?t=nope"), (with_cookie(b, "nope"), "/"),
                       ({"Cookie": f"plan_t_{b.port + 1}={b.page_token}"}, "/")]:   # another run's cookie name
        status, headers, body = call(b, "GET", path, headers=hdrs)
        assert status == 401, (path, hdrs)
        assert b"<" not in body                                   # no markup: no page, no template text
        assert json.loads(body) == {"error": "missing or wrong token"}
        assert cookie_of(headers)[0] is None


def test_the_cookie_never_carries_the_agent_token(b):
    _, headers, _ = call(b, "GET", "/?t=" + b.page_token)
    pair, _ = cookie_of(headers)
    assert b.agent_token not in pair
    status, headers, _ = call(b, "GET", "/?t=" + b.agent_token)
    assert status == 403 and cookie_of(headers)[0] is None     # right token, wrong role: no cookie
    # an agent token pasted into the cookie opens nothing
    assert call(b, "GET", "/content", headers=with_cookie(b, b.agent_token))[0] == 401


def test_cookie_grants_the_page_role_only(b):
    t = comment(b)
    status, _, _ = call(b, "POST", "/event", {"v": 1, "kind": "status", "state": "idle", "text": ""},
                        headers=dict(with_cookie(b), Origin=f"http://127.0.0.1:{b.port}"))
    assert status == 403                                      # status is an agent-only kind
    status, _, _ = call(b, "POST", "/event", {"v": 1, "kind": "resolve", "to": t["id"], "resolved": True},
                        headers=dict(with_cookie(b), Origin=f"http://127.0.0.1:{b.port}"))
    assert status == 200                                      # resolve is a user kind


def test_cookie_posts_need_a_same_origin_origin_header(b):
    h = with_cookie(b)
    assert call(b, "POST", "/event", COMMENT, headers=h)[0] == 403                       # no Origin
    assert call(b, "POST", "/event", COMMENT, headers=dict(h, Origin="https://evil.example"))[0] == 403
    assert call(b, "POST", "/event", COMMENT, headers=dict(h, Origin="null"))[0] == 403
    assert call(b, "POST", "/event", COMMENT, headers=dict(h, Origin=f"http://127.0.0.1:{b.port}"))[0] == 200


def test_cookie_requests_still_pass_the_host_check(b):
    assert call(b, "GET", "/content", headers=with_cookie(b), host="evil.example")[0] == 403
    assert call(b, "GET", "/content", headers=dict(with_cookie(b), Origin="https://evil.example"))[0] == 403


def test_header_token_still_beats_a_bad_cookie(b):
    assert call(b, "GET", "/content", token=b.page_token, headers=with_cookie(b, "junk"))[0] == 200


# ---- the bridge never opens a browser ------------------------------------------------------------------

def test_serve_has_no_open_flag_and_never_imports_a_browser_launcher():
    src = (SKILL / "scripts" / "bridge.py").read_text(encoding="utf-8")
    assert "webbrowser" not in src
    with pytest.raises(SystemExit):
        bridge_mod.main(["serve", "--content", "x.json", "--open"])


def test_edit_between_startup_read_and_watcher_start_is_not_missed(tmp_path, monkeypatch):
    # The watcher thread can start late (a loaded machine). An edit made before its first tick must still be seen.
    real = bridge_mod.Bridge._watch

    def late(self):
        time.sleep(0.6)
        real(self)

    monkeypatch.setattr(bridge_mod.Bridge, "_watch", late)
    content = tmp_path / "plan.json"
    content.write_text(json.dumps(SAMPLE))
    br = bridge_mod.Bridge(content_path=content, state_dir=tmp_path / "run")
    br.start()
    try:
        bad = copy.deepcopy(SAMPLE)
        bad["sections"][0]["blocks"].append({"type": "html", "html": "<script>1</script>"})
        content.write_text(json.dumps(bad))
        _, out = jcall(br, "GET", "/poll?since=0&wait=5&kinds=content_error", token=br.agent_token)
        assert out["events"] and out["events"][0]["kind"] == "content_error"
    finally:
        br.stop()


# ---- page presence (feeds `bridge.py watch`) -------------------------------------------

def test_page_idle_resets_on_a_page_request_not_on_an_agent_request(b):
    b._page_seen -= 100
    _, st = jcall(b, "GET", "/state", token=b.agent_token)
    assert st["page_idle_s"] >= 100 and st["page_connections"] == 0
    _, st = jcall(b, "GET", "/state", token=b.page_token)
    _, st = jcall(b, "GET", "/state", token=b.agent_token)
    assert st["page_idle_s"] < 5


def test_open_page_stream_counts_as_present_until_it_closes(b):
    b._page_seen -= 100
    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=10)
    conn.request("GET", "/events", headers={"Host": f"127.0.0.1:{b.port}", "X-Plan-Token": b.page_token})
    resp = conn.getresponse()
    assert resp.status == 200
    resp.fp.readline()   # ": ok"
    _, st = jcall(b, "GET", "/state", token=b.agent_token)
    assert st["page_connections"] == 1 and st["page_idle_s"] == 0
    resp.close()   # the response holds a dup of the socket; close both or the peer stays open
    conn.close()
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        _, st = jcall(b, "GET", "/state", token=b.agent_token)
        if st["page_connections"] == 0:
            break
        time.sleep(0.3)
    assert st["page_connections"] == 0


def test_agent_stream_does_not_count_as_a_page(b):
    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=10)
    conn.request("GET", "/events", headers={"Host": f"127.0.0.1:{b.port}", "X-Plan-Token": b.agent_token})
    resp = conn.getresponse()
    resp.fp.readline()
    _, st = jcall(b, "GET", "/state", token=b.agent_token)
    assert st["page_connections"] == 0
    conn.close()
