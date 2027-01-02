#!/usr/bin/env python3
"""Change one unit of the build map state file; a running serve.py reloads the page.

usage: set.py [--state FILE] ID STATUS [NOTE] [--stage NAME] [--pct N]
                                                 STATUS is done, active, wait or gate
       set.py [--state FILE] --add 'JSON UNIT'     append a unit (fields as in SKILL.md)
       set.py [--state FILE] --stages a,b,c        set the stage names once
"""
import argparse
import json
import sys

p = argparse.ArgumentParser()
p.add_argument("--state", default="build-map.json")
p.add_argument("--add")
p.add_argument("--stages", help="comma-separated stage names")
p.add_argument("--stage", help="current stage name of the unit")
p.add_argument("--pct", type=int, help="0-100 within the stage, or overall without stages")
p.add_argument("id", nargs="?")
p.add_argument("status", nargs="?")
p.add_argument("note", nargs="?")
a = p.parse_args()
with open(a.state) as f:
    s = json.load(f)
if a.stages is not None:
    s["stages"] = [x.strip() for x in a.stages.split(",") if x.strip()]
if a.add:
    unit = json.loads(a.add)
    if any(u["id"] == unit["id"] for u in s["units"]):
        sys.exit("unit %s exists" % unit["id"])
    s["units"].append(unit)
elif a.id or a.stages is None:
    if a.status not in ("done", "active", "wait", "gate") or not a.id:
        sys.exit("usage: set.py ID done|active|wait|gate [NOTE] [--stage NAME] [--pct N]")
    for u in s["units"]:
        if u["id"] == a.id:
            u["st"] = a.status
            if a.note is not None:
                u["note"] = a.note
            if a.stage is not None:
                if a.stage not in s.get("stages", []):
                    sys.exit("stage %s not in stages %s" % (a.stage, s.get("stages", [])))
                if a.stage != u.get("stage"):
                    u.pop("pct", None)  # a pct counted in the old stage is stale
                u["stage"] = a.stage
            if a.pct is not None:
                if not 0 <= a.pct <= 100:
                    sys.exit("pct must be 0-100")
                u["pct"] = a.pct
            break
    else:
        sys.exit("no unit %s" % a.id)
ids = {u["id"] for u in s["units"]}
for u in s["units"] + [s["target"]]:
    missing = [d for d in u.get("dep", []) if d not in ids]
    if missing:
        sys.exit("unit %s needs unknown %s" % (u["id"], missing))
with open(a.state, "w") as f:
    json.dump(s, f, indent=1)
