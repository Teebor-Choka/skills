#!/usr/bin/env python3
"""Local MemoryProvider implementations for Atlas (Phase 5).

Standard library only (Python 3.11+):
- `LLMWikiMemoryProvider`: reads local `llm-wiki` Markdown vaults (`wiki/**/*.md`), honors
  `conflicts: true` frontmatter, and produces staged-only synthesis drafts.
- `RepoADRsMemoryProvider`: indexes `docs/decisions/*.md` and `docs/components/*.md`, flags
  superseded decisions as stale, and stages ADR drafts.
- `OWSReflectionsMemoryProvider`: reads append-only OWS reflection/ledger JSONL files (skipping
  `ledger.key` and `keys/`).
"""

from __future__ import annotations

import json
import os
import re
import stat
import time
from pathlib import Path
from typing import Any, Literal

import atlas_ir
import memory_protocol as mp

FM_KEY_RE = re.compile(r"^([a-zA-Z0-9_-]+):\s*(.*?)\s*$")
MAX_MEMORY_FILE_BYTES = 2 * 1024 * 1024


def _is_forbidden_key_path(path: Path) -> bool:
    return path.name.lower() == "ledger.key" or any(part.lower() == "keys" for part in path.parts)


def _read_text_bounded(path: Path, max_bytes: int = MAX_MEMORY_FILE_BYTES) -> str | None:
    """Open regular file without following symlinks (O_NOFOLLOW) and cap bytes read."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > max_bytes:
            return None
        with os.fdopen(fd, "rb") as fh:
            fd = -1
            raw = fh.read(max_bytes + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > max_bytes:
        return None
    return raw.decode("utf-8", errors="replace")


def _parse_simple_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end == -1:
        return {}, text
    fm: dict[str, str] = {}
    for line in text[4:end].splitlines():
        m = FM_KEY_RE.match(line)
        if m:
            fm[m.group(1).lower()] = m.group(2).strip().strip("\"'")
    return fm, text[end + 5 :]


def _first_summary(body: str) -> str:
    for para in body.split("\n\n"):
        clean = " ".join(
            ln.strip() for ln in para.splitlines()
            if ln.strip() and not ln.strip().startswith("#") and not ln.strip().startswith("```")
        )
        if clean:
            return clean[:320]
    return ""


def _matches(text_lower: str, node_ids: list[str], terms: list[str]) -> bool:
    needles = [t.lower() for t in terms if len(t.strip()) >= 2]
    for nid in node_ids:
        needles.append(nid.lower())
        tail = nid.split(":", 1)[-1].lower()
        needles.append(tail)
        if "/" in tail:
            needles.append(tail.rsplit("/", 1)[-1])
    return any(n in text_lower for n in needles if len(n) >= 2)


class LLMWikiMemoryProvider:
    name = "llm-wiki"
    locality: Literal["local", "network"] = "local"
    endpoint = None

    def __init__(self, vault_root: Path) -> None:
        self.vault_root = vault_root

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        t0 = time.monotonic()
        wiki_dir = self.vault_root / "wiki"
        if wiki_dir.is_symlink() or not wiki_dir.is_dir():
            return mp.ProbeStatus(provider=self.name, locality="local", status="offline", reason="wiki/ dir not found")
        return mp.ProbeStatus(
            provider=self.name,
            locality="local",
            status="connected",
            latency_ms=int((time.monotonic() - t0) * 1000),
        )

    def query(
        self,
        node_ids: list[str],
        terms: list[str],
        limit: int = 10,
        timeout_ms: int = 500,
    ) -> list[mp.MemoryItem]:
        wiki_dir = self.vault_root / "wiki"
        if wiki_dir.is_symlink() or not wiki_dir.is_dir():
            return []
        hits: list[mp.MemoryItem] = []
        for p in sorted(wiki_dir.rglob("*.md")):
            if p.is_symlink() or p.name.startswith("_"):
                continue
            raw = _read_text_bounded(p)
            if raw is None:
                continue
            if not _matches(raw.lower(), node_ids, terms):
                continue
            fm, body = _parse_simple_frontmatter(raw)
            rel = p.relative_to(self.vault_root).as_posix()
            slug = re.sub(r"[^a-z0-9._/-]+", "-", rel.removesuffix(".md").lower())
            hits.append(
                mp.MemoryItem(
                    id=f"mem:llm-wiki/{slug}",
                    provider=self.name,
                    title=fm.get("title") or p.stem.replace("-", " "),
                    summary=_first_summary(body) or f"Wiki note {rel}",
                    links=list(node_ids),
                    updated_at=fm.get("updated") or fm.get("date"),
                    conflict=fm.get("conflicts", "").lower() == "true",
                    stale=fm.get("status", "").lower() == "raw",
                    uri=rel,
                )
            )
            if len(hits) >= limit:
                break
        return hits

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        slug = re.sub(r"[^a-z0-9-]+", "-", draft.title.lower()).strip("-") or "note"
        md = (
            f"---\ntitle: {draft.title}\ntype: synthesis\nstatus: draft\n---\n\n"
            f"# {draft.title}\n\n{draft.summary}\n\n"
            f"## Linked Atlas nodes\n" + "".join(f"- `{u}`\n" for u in draft.node_ids)
        )
        return {
            "staged_only": True,
            "provider": self.name,
            "target_path": f"wiki/synthesis/{slug}.md",
            "markdown": atlas_ir.scrub_secrets(md),
        }


class RepoADRsMemoryProvider:
    name = "repo-adrs"
    locality: Literal["local", "network"] = "local"
    endpoint = None

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        dec_dir = self.repo_root / "docs" / "decisions"
        if dec_dir.is_symlink() or not dec_dir.is_dir():
            return mp.ProbeStatus(provider=self.name, locality="local", status="offline", reason="docs/decisions/ not found")
        return mp.ProbeStatus(provider=self.name, locality="local", status="connected", latency_ms=1)

    def query(
        self,
        node_ids: list[str],
        terms: list[str],
        limit: int = 10,
        timeout_ms: int = 500,
    ) -> list[mp.MemoryItem]:
        hits: list[mp.MemoryItem] = []
        for sub in ("docs/decisions", "docs/components"):
            d = self.repo_root / sub
            if d.is_symlink() or not d.is_dir():
                continue
            for p in sorted(d.glob("*.md")):
                if p.is_symlink() or p.name.lower() == "readme.md":
                    continue
                raw = _read_text_bounded(p)
                if raw is None:
                    continue
                if not _matches(raw.lower(), node_ids, terms):
                    continue
                fm, body = _parse_simple_frontmatter(raw)
                rel = p.relative_to(self.repo_root).as_posix()
                hits.append(
                    mp.MemoryItem(
                        id=f"mem:repo-adrs/{p.stem}",
                        provider=self.name,
                        title=fm.get("title") or p.stem.replace("-", " "),
                        summary=_first_summary(body) or f"Project doc {rel}",
                        links=list(node_ids),
                        updated_at=fm.get("updated"),
                        stale=fm.get("status", "").lower() == "superseded",
                        uri=rel,
                    )
                )
                if len(hits) >= limit:
                    return hits
        return hits

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        slug = re.sub(r"[^a-z0-9-]+", "-", draft.title.lower()).strip("-") or "decision"
        md = (
            f"---\ntitle: {draft.title}\nstatus: proposed\n---\n\n"
            f"**Context.** Raised during Atlas inspection of {', '.join(draft.node_ids) or 'workspace'}.\n\n"
            f"**Decision.** {draft.summary}\n\n"
            f"**Consequences.** Review and confirm before accepting.\n"
        )
        return {
            "staged_only": True,
            "provider": self.name,
            "target_path": f"docs/decisions/{slug}.md",
            "markdown": atlas_ir.scrub_secrets(md),
        }


class OWSReflectionsMemoryProvider:
    name = "ows-reflections"
    locality: Literal["local", "network"] = "local"
    endpoint = None

    def __init__(self, paths: list[Path]) -> None:
        self.paths = list(paths)

    def probe(self, timeout_ms: int = 500) -> mp.ProbeStatus:
        valid = [p for p in self.paths if p.is_file() and not p.is_symlink() and not _is_forbidden_key_path(p)]
        if not valid:
            return mp.ProbeStatus(provider=self.name, locality="local", status="offline", reason="no reflection logs found")
        return mp.ProbeStatus(provider=self.name, locality="local", status="connected", latency_ms=1)

    def query(
        self,
        node_ids: list[str],
        terms: list[str],
        limit: int = 10,
        timeout_ms: int = 500,
    ) -> list[mp.MemoryItem]:
        hits: list[mp.MemoryItem] = []
        for p in self.paths:
            if p.is_symlink() or not p.is_file() or _is_forbidden_key_path(p):
                continue
            raw = _read_text_bounded(p)
            if raw is None:
                continue
            lines = raw.splitlines()
            for idx, line in enumerate(lines, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(ev, dict):
                    continue
                text = str(ev.get("reflection") or ev.get("summary") or ev.get("message") or "")
                if not text or not _matches(json.dumps(ev).lower(), node_ids, terms):
                    continue
                hits.append(
                    mp.MemoryItem(
                        id=f"mem:ows-reflections/{p.stem}-{idx}",
                        provider=self.name,
                        title=str(ev.get("title") or ev.get("workflow") or f"OWS reflection #{idx}"),
                        summary=text[:400],
                        links=list(node_ids),
                        updated_at=str(ev.get("at") or ev.get("timestamp") or "") or None,
                        uri=p.name,
                    )
                )
                if len(hits) >= limit:
                    return hits
        return hits

    def draft_promote(self, draft: mp.PromotionDraft) -> dict[str, Any]:
        return {
            "staged_only": True,
            "provider": self.name,
            "record": {
                "kind": "atlas.reflection.draft",
                "title": draft.title,
                "summary": draft.summary,
                "node_ids": draft.node_ids,
            },
        }
