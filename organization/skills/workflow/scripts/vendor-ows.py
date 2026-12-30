#!/usr/bin/env python3
"""Re-vendor the OWS validators from a checkout of the public marketplace and rewrite vendored.lock.json.

    python3 vendor-ows.py --public ~/src/skills --rev $(git -C ~/src/skills rev-parse HEAD)

The source of truth is the public `ows` plugin (Teebor-Choka/skills, engineering/tools/ows). The bytes are
copied unchanged; the lock records, per file, the public path, the public commit and the sha256. The
conformance test (tests/test_vendored_ows.py) compares the copies with the flake's `skills-public` input.
Bump that input to the same commit. Standard library only.
"""
import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

SOURCE = "engineering/tools/ows/skills/reader/scripts/ows/"
DEST = "skills/workflow/scripts/"
NAMES = ("expr.py", "validate_catalog.py", "validate_manifest.py", "validate_org.py")
LOCK = DEST + "vendored.lock.json"
REV = re.compile(r"[0-9a-f]{40}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vendor-ows.py", description="Re-vendor the public OWS validators.")
    ap.add_argument("--public", required=True, help="root of a checkout of the public marketplace")
    ap.add_argument("--rev", required=True, help="the full commit hash of that checkout")
    ap.add_argument("--plugin", default=str(Path(__file__).resolve().parents[3]),
                    help="the organization plugin directory (default: the one holding this script)")
    args = ap.parse_args(argv)
    if not REV.fullmatch(args.rev):
        print(f"vendor-ows: --rev must be a full 40-character lowercase commit hash, got {args.rev!r}", file=sys.stderr)
        return 2
    public, plugin = Path(args.public), Path(args.plugin)
    blobs = {}
    for name in NAMES:
        src = public / SOURCE / name
        try:
            blobs[name] = src.read_bytes()
        except OSError as e:
            print(f"vendor-ows: {SOURCE}{name}: cannot read it under {public}: {e.strerror}", file=sys.stderr)
            return 1
    entries = []
    for name, blob in blobs.items():
        (plugin / DEST / name).write_bytes(blob)
        entries.append({"source": SOURCE + name, "rev": args.rev, "sha256": hashlib.sha256(blob).hexdigest(),
                        "dest": DEST + name})
    (plugin / LOCK).write_text(json.dumps({"files": entries}, indent=2) + "\n")
    print(f"vendor-ows: {len(entries)} files from {args.rev}; bump the flake's skills-public input to it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
