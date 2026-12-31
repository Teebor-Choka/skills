"""Block 8: the per-project run lock (INV-7, proposal section 10).

A lock is a JSON file `<state dir>/locks/<project slug>.json` beside the guard's `runs/` directory
(mode 0700). The project is casefolded before it is slugged and hashed, since tracker scopes are not
case-sensitive (`Example/Backlog` and `example/backlog` are one project). The file holds
`{project, run_id, acquired_at, expires_at}`; a timeout is at most 24 hours. It is fresh while `expires_at` is in the future and
the owning run (`runs/<run_id>.json`) is not finished, so `guard.finish_run` releases it without
knowing about it, and a crashed run's lock expires after its timeout. Check and set happen under an
exclusive `flock` on `locks/.mutex` (not the guard's own `.lock` file). Only the skill writes here;
the hook reads nothing of it and protects the whole state directory from agent tools.

Write mode passes `is_fresh(project, run_id)` to `guard.write_mode_preflight(lock_fresh=...)`. A long
run calls `refresh` between batches. See `references/change-log.md`.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

import guard

LOCK_DIR = "locks"
MUTEX = ".mutex"
DEFAULT_LOCK_TIMEOUT = 30 * 60  # seconds; refresh between batches to hold it longer
MAX_LOCK_TIMEOUT = 24 * 3600  # a longer lock would outlive any session and block the project for nothing


class RunLockError(RuntimeError):
    """The project is locked by another fresh run, or the caller does not hold the lock."""


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _base(state_dir: str | os.PathLike[str] | None) -> Path:
    return Path(state_dir) if state_dir is not None else guard.resolve_state_dir()


def _path(project: str, state_dir: str | os.PathLike[str] | None) -> Path:
    if not isinstance(project, str) or not project:
        raise RunLockError("a run lock needs the project (the manifest's tracker scope)")
    folded = project.casefold()
    slug = re.sub(r"[^a-z0-9._-]", "_", folded)[:60]
    return _base(state_dir) / LOCK_DIR / f"{slug}-{hashlib.sha256(folded.encode()).hexdigest()[:12]}.json"


def _check_timeout(timeout: Any) -> None:
    if not (isinstance(timeout, int) and not isinstance(timeout, bool) and 0 < timeout <= MAX_LOCK_TIMEOUT):
        raise RunLockError(f"timeout is a positive number of seconds, at most {MAX_LOCK_TIMEOUT}")


@contextlib.contextmanager
def _mutex(state_dir: str | os.PathLike[str] | None) -> Iterator[None]:
    d = _base(state_dir) / LOCK_DIR
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    with open(d / MUTEX, "a+") as fh:
        try:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
        except ImportError:  # no flock on this platform: single writer assumed, as in guard.py
            pass
        yield


def _read(path: Path) -> dict[str, Any] | None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"run_id": None, "expires_at": None, "corrupt": True}
    return doc if isinstance(doc, dict) else {"run_id": None, "expires_at": None, "corrupt": True}


def _run_finished(run_id: Any, state_dir: str | os.PathLike[str] | None) -> bool:
    """True only when the run file says finished; a missing or unreadable file keeps the lock (fail closed)."""
    if not isinstance(run_id, str) or not re.match(r"^[A-Za-z0-9._-]{1,80}$", run_id):
        return False
    try:
        run = json.loads((_base(state_dir) / guard.RUNS_DIR / f"{run_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(run, dict) and (run.get("status") == "finished" or bool(run.get("finished_at")))


def _fresh(lock: dict[str, Any] | None, state_dir, now: datetime) -> bool:
    if lock is None:
        return False
    try:
        expires = datetime.fromisoformat(str(lock.get("expires_at")))
    except ValueError:
        return False  # a corrupt lock has no expiry to honour; it is replaced on the next acquire
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return expires > now and not _run_finished(lock.get("run_id"), state_dir)


def _write(path: Path, lock: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(lock, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def holder(project: str, *, state_dir: str | os.PathLike[str] | None = None,
           now: datetime | None = None) -> dict[str, Any] | None:
    """The fresh lock on `project`, or None."""
    lock = _read(_path(project, state_dir))
    return lock if _fresh(lock, state_dir, _now(now)) else None


def is_fresh(project: str, run_id: str, *, state_dir: str | os.PathLike[str] | None = None,
             now: datetime | None = None) -> bool:
    """True when `run_id` holds a fresh lock on `project` (the `lock_fresh` input of write mode)."""
    lock = holder(project, state_dir=state_dir, now=now)
    return lock is not None and lock.get("run_id") == run_id


def acquire(project: str, run_id: str, *, timeout: int = DEFAULT_LOCK_TIMEOUT,
            state_dir: str | os.PathLike[str] | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Take the lock on `project` for `run_id`. Refuses while another run holds a fresh one; an expired
    lock, or one whose run finished, is taken over. Re-acquiring by the holder refreshes it."""
    _check_timeout(timeout)
    now = _now(now)
    path = _path(project, state_dir)
    with _mutex(state_dir):
        current = _read(path)
        if _fresh(current, state_dir, now) and current.get("run_id") != run_id:
            raise RunLockError(f"project {project} is locked by groom run {current.get('run_id')} until "
                               f"{current.get('expires_at')}; wait for it, or finish that run")
        return _set(path, project, run_id, timeout, now)


def _set(path: Path, project: str, run_id: str, timeout: int, now: datetime) -> dict[str, Any]:
    lock = {"project": project, "run_id": run_id, "acquired_at": now.isoformat(timespec="seconds"),
            "expires_at": (now + timedelta(seconds=timeout)).isoformat(timespec="seconds")}
    _write(path, lock)
    return lock


def refresh(project: str, run_id: str, *, timeout: int = DEFAULT_LOCK_TIMEOUT,
            state_dir: str | os.PathLike[str] | None = None, now: datetime | None = None) -> dict[str, Any]:
    """Extend the lock `run_id` holds. Refuses when it does not hold a fresh lock (expired or taken)."""
    _check_timeout(timeout)
    now = _now(now)
    path = _path(project, state_dir)
    with _mutex(state_dir):
        current = _read(path)
        if not (_fresh(current, state_dir, now) and current.get("run_id") == run_id):
            raise RunLockError(f"groom run {run_id} does not hold a fresh lock on project {project}")
        return _set(path, project, run_id, timeout, now)


def release(project: str, run_id: str, *, state_dir: str | os.PathLike[str] | None = None) -> None:
    """Remove the lock if `run_id` holds it; another run's lock is left alone."""
    path = _path(project, state_dir)
    with _mutex(state_dir):
        current = _read(path)
        if current is not None and current.get("run_id") == run_id:
            path.unlink(missing_ok=True)
