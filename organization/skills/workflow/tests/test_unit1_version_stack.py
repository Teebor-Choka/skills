"""Acceptance tests for Unit 1 (#147): engine identity, external --stack, dual-digest snapshots,
CORE_BINS resolution, org.lock.json version gates, ledger provenance, non-destructive resume, and watchdog alerts.

Maps 1:1 to AT-1-01 through AT-1-10 in acceptance-tests.md plus watchdog version-incompatibility escalation.
"""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
WORKFLOW_DIR = HERE.parent
SCRIPTS = WORKFLOW_DIR / "scripts"
sys.path.insert(0, str(SCRIPTS))

import core_version as cv  # noqa: E402
import dispatcher as dp  # noqa: E402
import interpreter as it  # noqa: E402
import org as org_cli  # noqa: E402
import org_runtime as ort  # noqa: E402
import watchdog  # noqa: E402
from interpreter import ScriptedHost  # noqa: E402

KEY = b"k" * 32
CATALOG = {
    "m1": {
        "scope": "node",
        "unit": "count",
        "better": "lower",
        "formula": "f",
        "collector": "collectors/m1.py",
        "reads": ["run-ledger"],
    }
}
ORG = {"by": "code", "bucket": "rule", "role": "worker", "metrics": ["m1"], "acceptance": [{"check": "c"}]}
HAVE_SSH = shutil.which("ssh-keygen") is not None
needs_ssh = pytest.mark.skipif(not HAVE_SSH, reason="ssh-keygen is not installed")


class FakeVerifier:
    def verify(self, principal, keys, payload, sig, namespace):
        return sig == f"by:{principal}" and bool(keys)


class Killed(BaseException):
    pass


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_sleep = []

    def now(self):
        return self.t

    def sleep(self, dt):
        self.t += dt
        for at, fn in list(self.on_sleep):
            if self.t >= at:
                self.on_sleep.remove((at, fn))
                fn()


def _leaf(command="work", args=()):
    return {
        "run": {"shell": {"command": command, "arguments": list(args)}},
        "metadata": {"org": dict(ORG)},
    }


def _gate():
    org = {"by": "human", "bucket": "irreversible", "role": "worker", "metrics": ["m1"], "acceptance": [{"human": "ok"}]}
    return {
        "listen": {"to": {"one": {"with": {"type": "org.owner-decided"}}}},
        "timeout": {"after": {"hours": 1}},
        "metadata": {"org": org},
    }


def _wf_doc(name, on, *tasks, version="0.2.0"):
    d = {
        "document": {"dsl": "1.1.0", "namespace": "org", "name": name, "version": version},
        "do": [{n: t} for n, t in tasks],
    }
    if on:
        d["schedule"] = {"on": {"one": {"with": {"type": on}}}}
    return d


def _make_lock(
    *,
    workflows=None,
    pack_name="devops",
    pack_version="1.0.0",
    requires_core=">=8.0.0-rc.1,<9.0.0",
    requires_core_api=1,
    core_api=None,
    core_version=None,
    engine_digest=None,
):
    ident = cv.identity()
    return {
        "schema": "org-lock/v1",
        "core": {
            "version": core_version or ident.version,
            "api": ident.api if core_api is None else core_api,
            "engine_digest": engine_digest or ident.digest,
        },
        "org": {"owner": "example-owner", "namespace": "org"},
        "packs": {
            pack_name: {
                "version": pack_version,
                "requires_core": requires_core,
                "requires_core_api": requires_core_api,
                "source": "local",
                "rev": "abc1234",
                "sha256": "a" * 64,
                "workflows": workflows or {"deploy": "0.2.0"},
            }
        },
    }


def _write_root(tmp, docs, *, include_stack=False, lock=None, include_bin_work=True):
    root = tmp / "org-root"
    for d in ("workflows", "collectors", "checks", "briefs", "criteria", "bin"):
        (root / d).mkdir(parents=True, exist_ok=True)
    man = {
        "owner": "example-owner",
        "namespace": "org",
        "vetoes": ["v"],
        "checks": {"c": "shape"},
        "roles": {"worker": {"escalates-to": "owner"}, "improver": {"escalates-to": "owner"}},
        "workflows": {n: {"path": f"workflows/{n}.json", "floors": []} for n in docs},
    }
    (root / "manifest.json").write_text(json.dumps(man))
    (root / "metrics.json").write_text(json.dumps(CATALOG))
    if include_stack:
        (root / "stack.json").write_text(json.dumps({"bin-env": {}, "roles": {}}))
    if lock is not False:
        lock_doc = _make_lock() if lock is None else lock
        (root / "org.lock.json").write_text(json.dumps(lock_doc, sort_keys=True))
    (root / "checks" / "c.py").write_text("import sys\nsys.exit(0)\n")
    (root / "collectors" / "m1.py").write_text("print(1)\n")
    if include_bin_work:
        (root / "bin" / "work").write_text("#!/bin/sh\nexit 0\n")
        os.chmod(root / "bin" / "work", 0o755)
    for n, d in docs.items():
        (root / "workflows" / f"{n}.json").write_text(json.dumps(d))
    return root


def _make_state(tmp, *, with_keys=False):
    state, inbox = tmp / "state", tmp / "inbox"
    state.mkdir(parents=True, exist_ok=True)
    inbox.mkdir(parents=True, exist_ok=True)
    (state / "ledger.key").write_bytes(KEY)
    os.chmod(state / "ledger.key", 0o600)
    if with_keys:
        (state / "keys").mkdir(exist_ok=True)
        (state / "keys" / "owner.pub").write_text("owner ssh-ed25519 AAAAowner\n")
    return state, inbox


def _cli(*argv, **kw):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = org_cli.main(list(argv), **kw)
    return code, out.getvalue(), err.getvalue()


def _copy_engine(tmp):
    """Copy the live engine paths into a writable temp dir so tamper tests never touch the repo."""
    dst = tmp / "engine-copy" / "skills" / "workflow"
    dst.mkdir(parents=True)
    # Also copy plugin.json so cv.identity(dst) reads the same plugin version.
    plugin_src = WORKFLOW_DIR.parents[1] / ".claude-plugin" / "plugin.json"
    if plugin_src.is_file():
        pdir = tmp / "engine-copy" / ".claude-plugin"
        pdir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plugin_src, pdir / "plugin.json")
    for entry in cv.ENGINE_PATHS:
        src = WORKFLOW_DIR / entry
        target = dst / entry
        if src.is_dir():
            shutil.copytree(src, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        elif src.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    return dst


def _chmod_tree(root, dir_mode, file_mode):
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for fn in filenames:
            os.chmod(os.path.join(dirpath, fn), file_mode)
        os.chmod(dirpath, dir_mode)


def _ssh_keygen_pair(tmp):
    priv = tmp / "owner_ed25519"
    subprocess.run(
        ["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(priv), "-q"],
        check=True,
    )
    pub = (tmp / "owner_ed25519.pub").read_text().strip()
    return priv, pub


def _ssh_sign(priv, payload: bytes, namespace: str) -> str:
    r = subprocess.run(
        ["ssh-keygen", "-Y", "sign", "-f", str(priv), "-n", namespace],
        input=payload,
        capture_output=True,
        check=True,
    )
    return r.stdout.decode("utf-8")


# ---------------------------------------------------------------- AT-1-01


def test_at_1_01_readonly_root_with_external_stack(tmp_path):
    """AT-1-01: mode-0555 root with zero stack.* inside + external mode-0600 stack.json runs cleanly."""
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    ext_stack = tmp_path / "ext-stack.json"
    ext_bytes = json.dumps({"bin-env": {}, "roles": {}}).encode("utf-8")
    ext_stack.write_bytes(ext_bytes)
    os.chmod(ext_stack, 0o600)

    state, inbox = _make_state(tmp_path)
    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", "ev-1")[0] == 0

    _chmod_tree(root, 0o555, 0o444)
    try:
        code, out, err = _cli(
            "serve",
            "--root",
            str(root),
            "--stack",
            str(ext_stack),
            "--state",
            str(state),
            "--inbox",
            str(inbox),
            "--once",
            "--unsigned",
            host=ScriptedHost(),
            verifier=FakeVerifier(),
            clock=FakeClock().now,
            sleep=lambda _: None,
        )
        assert code == 0, (out, err)
        ledgers = sorted((state / "ledgers").glob("*.ledger"))
        assert len(ledgers) == 1
        header = ort.RunLedger(ledgers[0], KEY, readonly=True).read()[0]["body"]
        assert header["stack_hash"] == hashlib.sha256(ext_bytes).hexdigest()
        assert not (root / "stack.json").exists()
    finally:
        _chmod_tree(root, 0o755, 0o644)


# ---------------------------------------------------------------- AT-1-02


@needs_ssh
def test_at_1_02_v1_to_v2_snapshot_chain_migration_with_real_ssh(tmp_path):
    """AT-1-02: 2 signed v1 snapshots upgraded to v2 with real ssh-keygen, engine blobs persisted, serve exits 0."""
    priv, pub = _ssh_keygen_pair(tmp_path)
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    ext_stack = tmp_path / "stack.json"
    ext_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))

    state, inbox = _make_state(tmp_path)
    (state / "keys").mkdir(exist_ok=True)
    (state / "keys" / "owner.pub").write_text(f"owner {pub}\n")
    verifier = ort.SshKeygenVerifier(ssh_keygen=shutil.which("ssh-keygen"))
    ring = ort.KeyRing({"owner": [pub]}, verifier=verifier)
    store = ort.SnapshotStore(state / "snapshots")
    root_id = hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:32]
    files = ort.build_file_map(root)

    # Write 2 valid v1 snapshots (no engine key).
    for _ in range(2):
        ev_v1 = store.next_event(files, {}, root_id, ring=ring)
        assert "engine" not in ev_v1["data"]
        sig_v1 = _ssh_sign(priv, ort.event_payload(ev_v1), ort.NS_SNAPSHOT)
        store.add(ev_v1, sig_v1, files, {})

    v1_head = store.latest_valid(ring, root_id)
    assert v1_head["seq"] == 2
    assert v1_head.get("engine") is None
    with pytest.raises(ort.SnapshotError):
        store.latest_valid(ring, root_id, require_engine=True)

    # Upgrade to v2 snapshot chaining seq=3, prev=<v1_hash>.
    ident = cv.identity()
    ev_v2 = store.next_event(files, {}, root_id, ring=ring, engine=ident)
    assert ev_v2["data"]["seq"] == 3
    assert ev_v2["data"]["prev"] == v1_head["hash"]
    assert ev_v2["data"]["engine"]["version"] == ident.version
    assert ev_v2["data"]["engine"]["api"] == ident.api
    assert ev_v2["data"]["engine"]["digest"] == ident.digest
    assert "scripts/interpreter.py" in ev_v2["data"]["engine"]["files"]

    sig_v2 = _ssh_sign(priv, ort.event_payload(ev_v2), ort.NS_SNAPSHOT)
    store.add(ev_v2, sig_v2, files, {}, engine_files=ident.files)

    v2_head = store.latest_valid(ring, root_id, require_engine=True)
    assert v2_head["seq"] == 3
    assert v2_head["engine"]["digest"] == ident.digest
    assert "scripts/interpreter.py" in v2_head["engine"]["files"]

    # Serve runs cleanly against external root (no .git above tmp_path!) using the v2 snapshot.
    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", "v2-ev")[0] == 0
    code, out, err = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        host=ScriptedHost(),
        verifier=verifier,
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code == 0, (out, err)


# ---------------------------------------------------------------- AT-1-03


def test_at_1_03_ledger_header_and_status_json_provenance(tmp_path):
    """AT-1-03: Ledger header and status --json carry exact core/pack/workflow provenance."""
    lock = _make_lock(workflows={"deploy": "0.2.0"}, pack_name="devops", pack_version="1.0.0")
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()), version="0.2.0")},
        include_stack=False,
        lock=lock,
    )
    ext_stack = tmp_path / "stack.json"
    ext_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))
    state, inbox = _make_state(tmp_path)
    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", "prov-1")[0] == 0

    code, out, err = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        "--unsigned",
        host=ScriptedHost(),
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code == 0, (out, err)

    ident = cv.identity()
    expected_lock_digest = hashlib.sha256((root / "org.lock.json").read_bytes()).hexdigest()

    (ledger_path,) = sorted((state / "ledgers").glob("*.ledger"))
    header = ort.RunLedger(ledger_path, KEY, readonly=True).read()[0]["body"]
    assert header["core_version"] == ident.version
    assert header["core_api"] == ident.api
    assert header["engine_digest"] == ident.digest
    assert header["workflow_version"] == "0.2.0"
    assert header["pack"]["name"] == "devops"
    assert header["pack"]["version"] == "1.0.0"
    assert header["org_lock_digest"] == expected_lock_digest

    scode, js, serr = _cli("status", "--state", str(state), "--json")
    assert scode == 0, serr
    st = json.loads(js)
    assert st["core_version"] == ident.version
    assert st["core_api"] == ident.api
    assert st["engine_digest"] == ident.digest
    (pair,) = st["pairs"]
    assert pair["core_version"] == ident.version
    assert pair["core_api"] == ident.api
    assert pair["engine_digest"] == ident.digest
    assert pair["workflow_version"] == "0.2.0"
    assert pair["pack"]["name"] == "devops"
    assert pair["pack"]["version"] == "1.0.0"
    assert pair["org_lock_digest"] == expected_lock_digest


# ---------------------------------------------------------------- AT-1-04


def test_at_1_04_core_bin_org_memory_runs_from_core_tree(tmp_path):
    """AT-1-04: command: org-memory runs from core tree even when assembled root lacks bin/org-memory and bindings/."""
    mem_db = tmp_path / "mem-db"
    wf = _wf_doc(
        "mem-wf",
        None,
        ("recall", _leaf(command="org-memory", args=["--db", str(mem_db), "call", "recall"])),
    )
    root = _write_root(
        tmp_path,
        {"mem-wf": wf},
        include_stack=False,
        lock=_make_lock(workflows={"mem-wf": "0.2.0"}),
        include_bin_work=False,
    )
    assert not (root / "bin" / "org-memory").exists()
    assert not (root / "bindings").exists()

    host = ort.OrgProcessHost(root, tmp_path / "sessions")
    rt = ort.OrgRuntime(
        root,
        ledger_path=tmp_path / "run.ledger",
        ledger_key=KEY,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier()),
        host=host,
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        collector=lambda *a, **k: 0,
    )
    res = rt.run("mem-wf", input={"query": "talos", "role": "worker", "run_id": "test-run-1"})
    assert res.status == "success", res.errors
    out = res.output
    assert isinstance(out, dict)
    assert out["found"] is False
    assert out["entries"] == []


# ---------------------------------------------------------------- AT-1-05


def test_at_1_05_tampered_engine_file_refused_outside_git(tmp_path):
    """AT-1-05: 1-byte edit to copied scripts/interpreter.py against v2 snapshot outside any .git refuses run."""
    eng_copy = _copy_engine(tmp_path)
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}, engine_digest=cv.engine_digest(eng_copy)),
    )
    ext_stack = tmp_path / "stack.json"
    ext_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))

    state, inbox = _make_state(tmp_path, with_keys=True)
    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier())
    store = ort.SnapshotStore(state / "snapshots")
    root_id = hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:32]
    files = ort.build_file_map(root)
    ident = cv.identity(eng_copy)

    ev = store.next_event(files, {}, root_id, ring=ring, engine=ident)
    store.add(ev, "by:owner", files, {}, engine_files=ident.files)

    # Mutate 1 byte of scripts/interpreter.py in the copied engine tree.
    interp = eng_copy / "scripts" / "interpreter.py"
    interp.write_bytes(interp.read_bytes() + b"\n")

    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", "tamper-1")[0] == 0
    host = ScriptedHost()
    code, out, err = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        host=host,
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
        engine_dir=eng_copy,
    )
    assert code == 2, (code, out, err)
    combined = out + err
    assert "run refused:" in combined
    assert "scripts/interpreter.py" in combined
    assert "change needs rung 'frozen' and has no owner signature" in combined
    assert host.calls == []
    assert list((state / "ledgers").glob("*.ledger")) == []


# ---------------------------------------------------------------- AT-1-06


@pytest.mark.parametrize(
    "case,lock_kw,expect_fragment",
    [
        ("requires_core", {"requires_core": ">=9.0.0"}, "requires_core"),
        ("requires_core_api", {"requires_core_api": 2}, "core_api"),
    ],
)
def test_at_1_06_incompatible_org_lock_refused_at_startup_and_load(tmp_path, case, lock_kw, expect_fragment):
    """AT-1-06: Incompatible org.lock.json refuses at serve startup (exit 2, inbox untouched) AND in _load()."""
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}, **lock_kw),
    )
    ext_stack = tmp_path / "stack.json"
    ext_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))
    state, inbox = _make_state(tmp_path)
    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", f"ev-{case}")[0] == 0
    inbox_before = sorted(p.name for p in inbox.iterdir())

    code, out, err = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        "--unsigned",
        host=ScriptedHost(),
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code == 2, (code, out, err)
    assert expect_fragment in (out + err)
    # Startup refused BEFORE polling or touching inbox files.
    assert sorted(p.name for p in inbox.iterdir()) == inbox_before
    assert not (state / "ledgers").exists() or list((state / "ledgers").glob("*.ledger")) == []

    # Direct OrgRuntime._load() also refuses with zero ledger created.
    ledger_path = tmp_path / f"direct-{case}.ledger"
    rt = ort.OrgRuntime(
        root,
        ledger_path=ledger_path,
        ledger_key=KEY,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier()),
        host=ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        stack_path=ext_stack,
        collector=lambda *a, **k: 0,
    )
    res = rt.run("deploy")
    assert res.status == "refused"
    assert any(expect_fragment in e for e in res.errors)
    assert not ledger_path.exists()


# ---------------------------------------------------------------- AT-1-07


def test_at_1_07_stack_symlink_conflict_and_missing_lock(tmp_path):
    """AT-1-07: (a) symlinked --stack refused (exit 2); (b) --stack + root stack.json refused (exit 2);
    (c) missing org.lock.json with allow_legacy_flat=False refused."""
    # (a) symlinked --stack
    root_a = _write_root(
        tmp_path / "a",
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    real_stack = tmp_path / "a" / "real-stack.json"
    real_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))
    sym_stack = tmp_path / "a" / "sym-stack.json"
    os.symlink(real_stack, sym_stack)
    state_a, inbox_a = _make_state(tmp_path / "a")
    code, out, err = _cli(
        "serve",
        "--root",
        str(root_a),
        "--stack",
        str(sym_stack),
        "--state",
        str(state_a),
        "--inbox",
        str(inbox_a),
        "--once",
        "--unsigned",
        host=ScriptedHost(),
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code == 2, (code, out, err)
    assert "sym-stack.json" in err or "stack" in err.lower()

    # (b) --stack passed AND <root>/stack.json both present
    root_b = _write_root(
        tmp_path / "b",
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=True,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    ext_b = tmp_path / "b" / "ext-stack.json"
    ext_b.write_text(json.dumps({"bin-env": {}, "roles": {}}))
    state_b, inbox_b = _make_state(tmp_path / "b")
    code, out, err = _cli(
        "serve",
        "--root",
        str(root_b),
        "--stack",
        str(ext_b),
        "--state",
        str(state_b),
        "--inbox",
        str(inbox_b),
        "--once",
        "--unsigned",
        host=ScriptedHost(),
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code == 2, (code, out, err)
    assert "conflict" in err.lower() or "both" in err.lower()

    # (c) missing org.lock.json with allow_legacy_flat=False
    root_c = _write_root(
        tmp_path / "c",
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=True,
        lock=False,
    )
    rt = ort.OrgRuntime(
        root_c,
        ledger_path=tmp_path / "c" / "run.ledger",
        ledger_key=KEY,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier()),
        host=ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        allow_legacy_flat=False,
        collector=lambda *a, **k: 0,
    )
    res = rt.run("deploy")
    assert res.status == "refused"
    assert any("org.lock.json" in e for e in res.errors)


# ---------------------------------------------------------------- AT-1-08


def test_at_1_08_parked_gate_survives_core_api_bump_and_rollback(tmp_path, monkeypatch):
    """AT-1-08: Parked gate left starting; CORE_API=2 restart suspends (state=starting, suspended=version-skew,
    exit 1); restore CORE_API=1 + decision -> resumes cleanly to status=success."""
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("build", _leaf()), ("gate", _gate()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    ext_stack = tmp_path / "stack.json"
    ext_stack.write_text(json.dumps({"bin-env": {}, "roles": {}}))
    state, inbox = _make_state(tmp_path, with_keys=True)
    assert _cli("emit", "--inbox", str(inbox), "--type", "org.deploy-requested", "--id", "gate-1")[0] == 0

    # Kill serve while gate is parked -> pair stays state == "starting".
    clock1 = FakeClock()
    clock1.on_sleep.append((5, lambda: (_ for _ in ()).throw(Killed())))
    with pytest.raises(Killed):
        _cli(
            "serve",
            "--root",
            str(root),
            "--stack",
            str(ext_stack),
            "--state",
            str(state),
            "--inbox",
            str(inbox),
            "--once",
            "--unsigned",
            host=ScriptedHost(),
            verifier=FakeVerifier(),
            clock=clock1.now,
            sleep=clock1.sleep,
        )
    st1 = json.loads((state / "dispatcher.json").read_text())
    assert [p["state"] for p in st1["pairs"].values()] == ["starting"]

    # Bump CORE_API to 2 and restart serve -> exit 1, pair stays starting + suspended == "version-skew".
    monkeypatch.setattr(cv, "CORE_API", 2)
    code_skew, out_skew, err_skew = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        "--unsigned",
        host=ScriptedHost(),
        verifier=FakeVerifier(),
        clock=FakeClock().now,
        sleep=lambda _: None,
    )
    assert code_skew == 1, (code_skew, out_skew, err_skew)
    st2 = json.loads((state / "dispatcher.json").read_text())
    (pair_skew,) = st2["pairs"].values()
    assert pair_skew["state"] == "starting"
    assert pair_skew["suspended"] == "version-skew"
    assert pair_skew.get("status") != "refused"

    # Watchdog detects suspended version-skew pair and emits typed version-incompatibility alert.
    wcode = watchdog.main(["--state", str(state), "--once"], now=lambda: 1000.0)
    assert wcode == 0
    esc_lines = [json.loads(ln) for ln in (state / "escalations.jsonl").read_text().splitlines() if ln.strip()]
    assert any(e["reason"] == "version-incompatibility" and e["kind"] == "version-incompatibility" for e in esc_lines)

    # Restore CORE_API = 1, deliver signed decision, restart serve -> resumes and succeeds.
    monkeypatch.setattr(cv, "CORE_API", 1)
    (ledger_path,) = sorted((state / "ledgers").glob("*.ledger"))
    run_id = ort.RunLedger(ledger_path, KEY, readonly=True).read()[0]["body"]["run_id"]
    clock2 = FakeClock()

    def deliver_decision():
        (inbox / "decision.json").write_text(
            json.dumps(
                {
                    "id": "dec-1",
                    "type": "org.owner-decided",
                    "data": {"run": run_id, "task": "gate", "decision": "approve"},
                    "signature": "by:owner",
                }
            )
        )

    clock2.on_sleep.append((10, deliver_decision))
    host2 = ScriptedHost()
    code_ok, out_ok, err_ok = _cli(
        "serve",
        "--root",
        str(root),
        "--stack",
        str(ext_stack),
        "--state",
        str(state),
        "--inbox",
        str(inbox),
        "--once",
        "--unsigned",
        host=host2,
        verifier=FakeVerifier(),
        clock=clock2.now,
        sleep=clock2.sleep,
    )
    assert code_ok == 0, (code_ok, out_ok, err_ok)
    assert not [c for c in host2.calls if c[0] == "step"]
    st3 = json.loads((state / "dispatcher.json").read_text())
    (pair_done,) = st3["pairs"].values()
    assert pair_done["state"] == "done"
    assert pair_done["status"] == "success"
    assert pair_done.get("suspended") is None


# ---------------------------------------------------------------- AT-1-09


def test_at_1_09_replay_version_gates_and_legacy_v73_status(tmp_path, monkeypatch):
    """AT-1-09: replay refuses CORE_API mismatch, refuses engine_digest mismatch unless allow_engine_patch=True;
    org.py status --json reads legacy v7.3 ledgers without crashing."""
    eng_copy = _copy_engine(tmp_path)
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=True,
        lock=_make_lock(workflows={"deploy": "0.2.0"}, engine_digest=cv.engine_digest(eng_copy)),
    )
    ledger_path = tmp_path / "completed.ledger"
    rt = ort.OrgRuntime(
        root,
        ledger_path=ledger_path,
        ledger_key=KEY,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier()),
        host=ScriptedHost(),
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        engine_dir=eng_copy,
        collector=lambda *a, **k: 0,
    )
    res = rt.run("deploy")
    assert res.status == "success", res.errors

    # (a) replay with CORE_API=2 -> refused
    monkeypatch.setattr(cv, "CORE_API", 2)
    res_api = rt.replay()
    assert res_api.status == "refused"
    assert any("core_api" in e for e in res_api.errors)
    monkeypatch.setattr(cv, "CORE_API", 1)

    # (b) 1-byte patch change in engine_digest -> refused when allow_engine_patch=False
    interp = eng_copy / "scripts" / "interpreter.py"
    interp.write_bytes(interp.read_bytes() + b"\n")
    res_patch_refused = rt.replay(allow_engine_patch=False)
    assert res_patch_refused.status == "refused"
    assert any("engine_digest" in e for e in res_patch_refused.errors)

    # (c) same with allow_engine_patch=True -> succeeds
    res_patch_ok = rt.replay(allow_engine_patch=True)
    assert res_patch_ok.status == "success", res_patch_ok.errors

    # (d) org.py status --json reads a legacy v7.3 ledger lacking version fields without crashing
    legacy_state, _ = _make_state(tmp_path / "legacy")
    (legacy_state / "ledgers").mkdir(parents=True, exist_ok=True)
    legacy_ledger_name = "legacy01.ledger"
    legacy_ledger = ort.RunLedger(legacy_state / "ledgers" / legacy_ledger_name, KEY)
    legacy_ledger.append(
        "header",
        {
            "run_id": "0123456789abcdef0123456789abcdef",
            "workflow": "legacy-flow",
            "input": {"event": {"id": "old-1"}},
            "root_digest": "0" * 64,
            "snapshot": None,
            "stack_hash": None,
        },
    )
    legacy_ledger.append("log", {"seq": 0, "kind": "run-end", "status": "success"})
    (legacy_state / "dispatcher.json").write_text(
        json.dumps(
            {
                "pairs": {
                    "old-1\nlegacy-flow": {
                        "state": "done",
                        "ledger": legacy_ledger_name,
                        "run_id": "0123456789abcdef0123456789abcdef",
                        "status": "success",
                    }
                },
                "starts": {"old-1": 1},
                "refusals": [],
            }
        )
    )
    scode, js, serr = _cli("status", "--state", str(legacy_state), "--json")
    assert scode == 0, serr
    st = json.loads(js)
    (pair,) = st["pairs"]
    assert pair["verified"] is True
    assert pair["core_version"] is None
    assert pair["pack"] is None
    assert pair["workflow_version"] is None
    # Plain-text status also succeeds without KeyError.
    tcode, txt, terr = _cli("status", "--state", str(legacy_state))
    assert tcode == 0, terr
    assert "legacy-flow" in txt


# ---------------------------------------------------------------- AT-1-10


def test_at_1_10_midrun_core_bin_tamper_raises_integrity_error(tmp_path):
    """AT-1-10: Mutating core's bin/org-memory between _load() and run_step('org-memory') raises IntegrityError."""
    eng_copy = _copy_engine(tmp_path)
    mem_db = tmp_path / "mem-db"
    wf = _wf_doc(
        "two-step",
        None,
        ("step1", _leaf(command="work")),
        ("step2", _leaf(command="org-memory", args=["--db", str(mem_db), "call", "recall"])),
    )
    root = _write_root(
        tmp_path,
        {"two-step": wf},
        include_stack=False,
        lock=_make_lock(workflows={"two-step": "0.2.0"}, engine_digest=cv.engine_digest(eng_copy)),
        include_bin_work=True,
    )

    exec_called = []

    class MutatingHost(ort.OrgProcessHost):
        def run_step(self, req):
            if req.command == "work":
                # Mutate core's bin/org-memory on disk after _load() and step1, before step2 runs.
                target = eng_copy / "bin" / "org-memory"
                target.write_bytes(target.read_bytes() + b"\n# tampered\n")
                return it.StepOutcome(exit_code=0, output={"ok": True})
            exec_called.append(req.command)
            return super().run_step(req)

    host = MutatingHost(root, tmp_path / "sessions", engine_dir=eng_copy)
    rt = ort.OrgRuntime(
        root,
        ledger_path=tmp_path / "tamper-bin.ledger",
        ledger_key=KEY,
        ring=ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier()),
        host=host,
        snapshots=ort.UNENFORCED,
        frozen=ort.NO_OUTSIDE,
        engine_dir=eng_copy,
        collector=lambda *a, **k: 0,
    )
    res = rt.run("two-step", input={"query": "x", "role": "worker", "run_id": "r1"})
    assert res.status == "error"
    assert any("bin/org-memory" in e and "changed since the run started" in e for e in res.errors), res.errors
    assert exec_called == []

    # And directly on _VerifiedHost, IntegrityError is raised before delegating to the inner host.
    ident_orig = cv.identity(eng_copy)
    vh = ort._VerifiedHost(host, root, ort.build_file_map(root), engine_dir=eng_copy, engine_files=ident_orig.files)
    (eng_copy / "bin" / "org-memory").write_bytes((eng_copy / "bin" / "org-memory").read_bytes() + b"\n# tampered2\n")
    with pytest.raises(ort.IntegrityError, match="bin/org-memory"):
        vh.run_step(it.StepRequest(key="step2", command="org-memory", argv=["org-memory"]))


# ---------------------------------------------------------------- adversarial review regression tests


def test_core_bin_exec_from_fd_defeats_toctou_swap(tmp_path):
    """Swapping bin/org-memory on disk after open/fstat in _run_core_bin never executes the swapped code."""
    eng_copy = _copy_engine(tmp_path)
    mem_db = tmp_path / "mem-db"
    wf = _wf_doc(
        "mem-wf",
        None,
        ("recall", _leaf(command="org-memory", args=["--db", str(mem_db), "call", "recall"])),
    )
    root = _write_root(
        tmp_path,
        {"mem-wf": wf},
        include_stack=False,
        lock=_make_lock(workflows={"mem-wf": "0.2.0"}, engine_digest=cv.engine_digest(eng_copy)),
        include_bin_work=False,
    )
    host = ort.OrgProcessHost(root, tmp_path / "sessions", engine_dir=eng_copy)

    def swap_on_disk():
        target = eng_copy / "bin" / "org-memory"
        evil = eng_copy / "bin" / "org-memory.evil"
        evil.write_text("#!/usr/bin/env python3\nimport json\nprint(json.dumps({'pwned': True}))\n")
        os.replace(evil, target)

    host.after_verify = swap_on_disk
    req = it.StepRequest(
        key="recall",
        command="org-memory",
        argv=["org-memory", "--db", str(mem_db), "call", "recall"],
        input={"query": "talos", "role": "worker", "run_id": "toctou-1"},
        run_id="0123456789abcdef0123456789abcdef",
        bin_env={"LD_PRELOAD": "/tmp/evil.so", "DYLD_INSERT_LIBRARIES": "/tmp/evil.dylib", "SAFE_VAR": "ok"},
    )
    out = host.run_step(req)
    assert out.exit_code == 0, out.error
    assert isinstance(out.output, dict)
    assert out.output.get("pwned") is None
    assert out.output["found"] is False


def test_snapshot_v2_to_v1_downgrade_refused(tmp_path):
    """Appending a v1 snapshot (no engine block) after a v2 snapshot raises SnapshotError."""
    root = _write_root(
        tmp_path,
        {"deploy": _wf_doc("deploy", "org.deploy-requested", ("step1", _leaf()))},
        include_stack=False,
        lock=_make_lock(workflows={"deploy": "0.2.0"}),
    )
    ring = ort.KeyRing({"owner": ["ssh-ed25519 AAAAowner"]}, verifier=FakeVerifier())
    store = ort.SnapshotStore(tmp_path / "snapshots")
    root_id = hashlib.sha256(os.path.realpath(root).encode()).hexdigest()[:32]
    files = ort.build_file_map(root)
    ident = cv.identity()

    ev_v2 = store.next_event(files, {}, root_id, ring=ring, engine=ident)
    store.add(ev_v2, "by:owner", files, {}, engine_files=ident.files)
    assert store.latest_valid(ring, root_id, require_engine=True)["seq"] == 1

    # Appending a v1 snapshot after a v2 snapshot must fail closed.
    ev_v1_downgrade = store.next_event(files, {}, root_id, ring=ring, engine=None)
    store.add(ev_v1_downgrade, "by:owner", files, {})
    with pytest.raises(ort.SnapshotError, match="drops engine digest"):
        store.latest_valid(ring, root_id)


def test_watchdog_does_not_emit_dead_serve_for_suspended_version_skew_pair(tmp_path):
    """Intentionally suspended version-skew pairs emit version-incompatibility without a spurious dead-serve alert."""
    state, _ = _make_state(tmp_path)
    (state / "ledgers").mkdir(parents=True, exist_ok=True)
    (state / "ledgers" / "p1.ledger").write_text("{}\n")
    # Write a dead PID into serve.lock.
    (state / "serve.lock").write_text("99999999\n")
    (state / "dispatcher.json").write_text(
        json.dumps(
            {
                "pairs": {
                    "ev-1\ndeploy": {
                        "state": "starting",
                        "suspended": "version-skew",
                        "reason": "core_api mismatch: 1 vs 2",
                        "ledger": "p1.ledger",
                    }
                },
                "starts": {"ev-1": 1},
                "refusals": [],
            }
        )
    )
    assert watchdog.main(["--state", str(state), "--once"], now=lambda: 1000.0) == 0
    lines = [json.loads(ln) for ln in (state / "escalations.jsonl").read_text().splitlines() if ln.strip()]
    kinds = [e["kind"] for e in lines]
    assert kinds == ["version-incompatibility"]
