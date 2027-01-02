#!/usr/bin/env python3
"""Change one unit of the build map state file; a running serve.py reloads the page.

usage: set.py [--state FILE] ID STATUS [NOTE]     STATUS is done, active, wait or gate
       set.py [--state FILE] --add 'JSON UNIT'     append a unit (fields as in SKILL.md)
"""
import argparse
import json
import sys

p = argparse.ArgumentParser()
p.add_argument("--state", default="build-map.json")
p.add_argument("--add")
p.add_argument("id", nargs="?")
p.add_argument("status", nargs="?")
p.add_argument("note", nargs="?")
a = p.parse_args()
with open(a.state) as f:
    s = json.load(f)
if a.add:
    unit = json.loads(a.add)
    if any(u["id"] == unit["id"] for u in s["units"]):
        sys.exit("unit %s exists" % unit["id"])
    s["units"].append(unit)
else:
    if a.status not in ("done", "active", "wait", "gate") or not a.id:
        sys.exit("usage: set.py ID done|active|wait|gate [NOTE]")
    for u in s["units"]:
        if u["id"] == a.id:
            u["st"] = a.status
            if a.note is not None:
                u["note"] = a.note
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
