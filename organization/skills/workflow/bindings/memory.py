"""Local agent memory binding (SQLite FTS5 + inspectable JSONL audit/metrics) and CLI subprocess adapter.

Standard library only. Implements the Memory port contract (`contracts/memory.json`) for working context
and repository documents, with role-based grants, provenance (source + revision), per-run auditability,
and metric emission.
"""
import json
import os
import re
import sqlite3
import subprocess
import time
from pathlib import Path

from .common import Adapter
from op_conformance import PortError

DEFAULT_GRANTS = {
    "writer": frozenset({"recall", "remember", "forget"}),
    "reader": frozenset({"recall"}),
    "worker": frozenset({"recall", "remember"}),
    "architect": frozenset({"recall", "remember"}),
    "pm": frozenset({"recall", "remember"}),
    "lead": frozenset({"recall", "remember"}),
    "reviewer": frozenset({"recall"}),
    "approver": frozenset({"recall"}),
    "delegate": frozenset({"recall"}),
}

_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "by", "do", "does", "for", "from", "how", "i",
    "in", "is", "it", "of", "on", "or", "that", "the", "this", "to", "what", "when", "where",
    "which", "who", "why", "with",
})

_TOKEN = re.compile(r"[A-Za-z0-9_]+")


def _query_terms(query):
    raw = [t.lower() for t in _TOKEN.findall(query)]
    content = [t for t in raw if t not in _STOPWORDS and len(t) > 1]
    seen, out = set(), []
    for t in (content or raw):
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


class LocalMemory(Adapter):
    port = "Memory"
    unavailable = "invalid-input"

    def __init__(self, directory, grants=None):
        super().__init__()
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self._dir / "memory.sqlite"
        self._audit_path = self._dir / "audit.jsonl"
        self._metrics_path = self._dir / "metrics.jsonl"
        src = DEFAULT_GRANTS if grants is None else grants
        self._grants = {role: frozenset(ops) for role, ops in src.items()}
        self._conn = None
        self.reopen()

    def reopen(self):
        if self._conn is not None:
            self._conn.close()
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS entries (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                source TEXT NOT NULL,
                revision TEXT NOT NULL,
                scope TEXT NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS entries_fts USING fts5(
                key, value, source, content='entries', content_rowid='rowid'
            );
            CREATE TRIGGER IF NOT EXISTS entries_ai AFTER INSERT ON entries BEGIN
                INSERT INTO entries_fts(rowid, key, value, source)
                VALUES (new.rowid, new.key, new.value, new.source);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_ad AFTER DELETE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, key, value, source)
                VALUES ('delete', old.rowid, old.key, old.value, old.source);
            END;
            CREATE TRIGGER IF NOT EXISTS entries_au AFTER UPDATE ON entries BEGIN
                INSERT INTO entries_fts(entries_fts, rowid, key, value, source)
                VALUES ('delete', old.rowid, old.key, old.value, old.source);
                INSERT INTO entries_fts(rowid, key, value, source)
                VALUES (new.rowid, new.key, new.value, new.source);
            END;
            """
        )
        self._conn.commit()

    def close(self):
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def _append_jsonl(self, path, row):
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _read_jsonl(self, path):
        if not path.is_file():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    def _record_audit(self, op, role, run_id, outcome, key=None, query=None, sources=(), error=None):
        row = {
            "ts": round(time.time(), 6),
            "op": op,
            "role": role,
            "run_id": run_id,
            "outcome": outcome,
            "sources": list(sources),
        }
        if key is not None:
            row["key"] = key
        if query is not None:
            row["query"] = query
        if error is not None:
            row["error"] = error
        self._append_jsonl(self._audit_path, row)

    def _record_metric(self, metric, value, op, role, run_id):
        self._append_jsonl(self._metrics_path, {
            "ts": round(time.time(), 6),
            "metric": metric,
            "value": value,
            "op": op,
            "role": role,
            "run_id": run_id,
        })

    def _require_non_empty(self, inp, *fields):
        for name in fields:
            if not isinstance(inp.get(name), str) or not inp[name].strip():
                raise PortError("invalid-input", f"{name} must be a non-empty string")

    def _check_grant(self, op, inp):
        role = inp["role"]
        run_id = inp.get("run_id") or "default"
        if op not in self._grants.get(role, frozenset()):
            self._record_audit(op, role, run_id, "refused", key=inp.get("key"), query=inp.get("query"),
                               error="access-denied")
            self._record_metric("memory-ops", 1, op, role, run_id)
            self._record_metric("memory-refusals", 1, op, role, run_id)
            raise PortError("access-denied", f"role '{role}' is not granted '{op}'")
        return role, run_id

    def _op_remember(self, i):
        self._require_non_empty(i, "role", "key", "source", "revision")
        role, run_id = self._check_grant("remember", i)
        scope = i.get("scope", "working-context")
        self._conn.execute(
            """
            INSERT INTO entries(key, value, source, revision, scope)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                source = excluded.source,
                revision = excluded.revision,
                scope = excluded.scope
            """,
            (i["key"], i["value"], i["source"], i["revision"], scope),
        )
        self._conn.commit()
        self._record_audit("remember", role, run_id, "ok", key=i["key"], sources=[i["source"]])
        self._record_metric("memory-ops", 1, "remember", role, run_id)
        return {"key": i["key"], "source": i["source"], "revision": i["revision"], "scope": scope}

    def _op_recall(self, i):
        self._require_non_empty(i, "role")
        key = i.get("key")
        query = i.get("query")
        has_key = isinstance(key, str) and bool(key.strip())
        has_query = isinstance(query, str) and bool(query.strip())
        if not (has_key or has_query):
            raise PortError("invalid-input", "recall requires a non-empty key or query")
        role, run_id = self._check_grant("recall", i)
        scope = i.get("scope")
        limit = i.get("limit", 5)

        entries = []
        if has_key:
            sql = "SELECT key, value, source, revision, scope FROM entries WHERE key = ?"
            params = [key]
            if scope:
                sql += " AND scope = ?"
                params.append(scope)
            row = self._conn.execute(sql, params).fetchone()
            if row is not None:
                entries.append({
                    "key": row["key"],
                    "value": row["value"],
                    "source": row["source"],
                    "revision": row["revision"],
                    "scope": row["scope"],
                    "score": 1.0,
                })
        else:
            terms = _query_terms(query)
            if terms:
                fts_expr = " OR ".join(f'"{t}"' for t in terms)
                sql = (
                    "SELECT e.key, e.value, e.source, e.revision, e.scope, "
                    "bm25(entries_fts, 2.0, 1.0, 1.5) AS rank "
                    "FROM entries_fts JOIN entries e ON entries_fts.rowid = e.rowid "
                    "WHERE entries_fts MATCH ?"
                )
                params = [fts_expr]
                if scope:
                    sql += " AND e.scope = ?"
                    params.append(scope)
                sql += " ORDER BY rank ASC, e.key ASC LIMIT ?"
                params.append(limit)
                rows = self._conn.execute(sql, params).fetchall()
                for row in rows:
                    raw_rank = float(row["rank"])
                    score = round(max(0.001, -raw_rank) if raw_rank < 0 else 1.0 / (1.0 + raw_rank), 6)
                    entries.append({
                        "key": row["key"],
                        "value": row["value"],
                        "source": row["source"],
                        "revision": row["revision"],
                        "scope": row["scope"],
                        "score": score,
                    })

        sources = [e["source"] for e in entries]
        cost_bytes = sum(len(e["value"].encode("utf-8")) for e in entries)
        hit = 1.0 if entries else 0.0
        self._record_audit("recall", role, run_id, "ok", key=key if has_key else None,
                           query=query if has_query else None, sources=sources)
        self._record_metric("memory-ops", 1, "recall", role, run_id)
        self._record_metric("memory-recall-hit-rate", hit, "recall", role, run_id)
        self._record_metric("memory-recall-cost", cost_bytes, "recall", role, run_id)
        return {"found": bool(entries), "entries": entries}

    def _op_forget(self, i):
        self._require_non_empty(i, "role", "key")
        role, run_id = self._check_grant("forget", i)
        cur = self._conn.execute("DELETE FROM entries WHERE key = ?", (i["key"],))
        self._conn.commit()
        forgotten = cur.rowcount > 0
        self._record_audit("forget", role, run_id, "ok", key=i["key"])
        self._record_metric("memory-ops", 1, "forget", role, run_id)
        return {"key": i["key"], "forgotten": forgotten}

    def inspect(self, run_id):
        return [r for r in self._read_jsonl(self._audit_path) if r.get("run_id") == run_id]

    def metrics(self, run_id=None):
        rows = self._read_jsonl(self._metrics_path)
        return [r for r in rows if run_id is None or r.get("run_id") == run_id]


class SubprocessMemoryAdapter:
    """Binding-agnostic CLI adapter speaking `call <op>`, `inspect --run <id>`, and `metrics` over JSON stdio."""

    def __init__(self, argv, env=None, timeout=30):
        self._argv = list(argv)
        self._env = dict(os.environ if env is None else env)
        self._timeout = timeout

    def _run(self, extra_args, stdin_text=None):
        return subprocess.run(
            [*self._argv, *extra_args],
            input=stdin_text,
            capture_output=True,
            text=True,
            env=self._env,
            timeout=self._timeout,
            check=False,
        )

    def call(self, op, inp):
        cp = self._run(["call", op], stdin_text=json.dumps(inp))
        if cp.returncode == 0:
            return json.loads(cp.stdout)
        if cp.returncode == 3:
            err = json.loads(cp.stdout or cp.stderr)
            raise PortError(err["error"], err.get("message", ""))
        raise RuntimeError(f"memory CLI failed ({cp.returncode}): {cp.stderr.strip()}")

    def inspect(self, run_id):
        cp = self._run(["inspect", "--run", run_id])
        if cp.returncode != 0:
            raise RuntimeError(f"memory CLI inspect failed ({cp.returncode}): {cp.stderr.strip()}")
        return json.loads(cp.stdout)

    def metrics(self, run_id=None):
        args = ["metrics"] + (["--run", run_id] if run_id is not None else [])
        cp = self._run(args)
        if cp.returncode != 0:
            raise RuntimeError(f"memory CLI metrics failed ({cp.returncode}): {cp.stderr.strip()}")
        return json.loads(cp.stdout)

    def reopen(self):
        return None
