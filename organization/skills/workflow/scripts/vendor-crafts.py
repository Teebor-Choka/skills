#!/usr/bin/env python3
"""Re-vendor marked skill sections into crafts/ and rewrite crafts/crafts.lock.json (spec 8.8).

    python3 vendor-crafts.py --skills <skills-plugin-dir> [--out <crafts-dir>]

Every `<!-- org:begin <name> -->` section of a `.md` file under the plugin's `skills/<skill>/` becomes
`crafts/<skill>/<name>.md`, byte for byte. Standard library only.
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import crafts  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vendor-crafts.py", description="Re-vendor marked skill craft sections.")
    ap.add_argument("--skills", "--swe", dest="skills", required=True, help="source plugin directory containing skills/")
    ap.add_argument("--plugin", default=str(Path(__file__).resolve().parents[3]),
                    help="target plugin directory when --out is omitted (default: the one holding this script)")
    ap.add_argument("--out", default=None, help="explicit destination crafts/ directory")
    args = ap.parse_args(argv)
    src = Path(args.skills)
    out = Path(args.out) if args.out else Path(args.plugin) / "skills" / "workflow" / "crafts"
    found = {}
    for md in sorted((src / "skills").rglob("*.md")):
        skill = md.relative_to(src / "skills").parts[0]
        try:
            sections = crafts.extract_sections(md.read_text())
        except crafts.CraftError as e:
            print(f"vendor-crafts: {md.relative_to(src)}: {e}", file=sys.stderr)
            return 1
        for name, data in sections.items():
            key = f"{skill}/{name}"
            if key in found:
                print(f"vendor-crafts: {key} is marked in two files", file=sys.stderr)
                return 1
            found[key] = (md.relative_to(src).as_posix(), data)
    if not found:
        print(f"vendor-crafts: no marked section under {src}/skills", file=sys.stderr)
        return 1
    shutil.rmtree(out, ignore_errors=True)
    entries = []
    for key, (source, data) in sorted(found.items()):
        dest = out / f"{key}.md"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        entries.append({"name": key, "source": source, "sha256": hashlib.sha256(data).hexdigest(),
                        "dest": f"crafts/{key}.md"})
    (out / crafts.LOCK_NAME).write_text(json.dumps({"crafts": entries}, indent=2) + "\n")
    print(f"vendor-crafts: {len(entries)} crafts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
