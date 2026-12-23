#!/usr/bin/env python3
"""Dollar cost of agent sessions, two ways, so a retrospective quotes real money.

usage_usd       per-message token usage times a price table. A message the transcript
                logs once per content block is priced once (keyed on message id).
cost_state_usd  the harness's own running cost, summed over segments: a drop in the
                running value is a reset, and each segment counts once. None when the
                transcripts hold no cost state.

An unknown model id adds a warning and costs nothing, so a missing price shows up as a
warning, not as a silently low total. Quote both figures and say which one you use.

--top N         adds the N most expensive single requests (one assistant message id), each with
                its path and line and the tool whose result came right before it, so a bill
                audit can ask: cheaper model, shorter prompt or cached result?

Usage: cost.py PATH [PATH ...] [--since ISO] [--until ISO] [--prices FILE.json] [--top N]
PATH is a .jsonl file or a folder (searched recursively, so subagents are included).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # works under python -I
import reflectlib as lib  # noqa: E402

# US dollars per million tokens: list prices from
# https://platform.claude.com/docs/en/about-claude/pricing, read 2026-12-23. They change, so
# verify them or pass --prices. A key matches a model id by prefix; the longest key wins, so a
# model with its own row never falls back to the generic family row. `cache_write` is the
# 5-minute write price, `cache_write_1h` the 1-hour one (defaults to `cache_write`). `long` holds
# the prices of a request whose whole prompt (input + cache writes + cache reads) is over
# `long_over` tokens. A fast-mode premium and the 1.1x US-only multiplier are not applied;
# usage lines carry `speed` and `inference_geo` if you need to count them.
SONNET_5 = {"in": 2.0, "out": 10.0, "cache_write": 2.5, "cache_write_1h": 4.0, "cache_read": 0.10}
OPUS_55 = {"in": 4.0, "out": 20.0, "cache_write": 5.0, "cache_write_1h": 8.0, "cache_read": 0.20}
PRICES = {
    "claude-opus": {"in": 5.0, "out": 25.0, "cache_write": 6.25, "cache_write_1h": 10.0,
                    "cache_read": 0.50},
    "claude-opus-5-5": OPUS_55,
    "claude-opus-5-6": OPUS_55,
    "claude-sonnet": {"in": 3.0, "out": 15.0, "cache_write": 3.75, "cache_write_1h": 6.0,
                      "cache_read": 0.30},
    "claude-sonnet-5": {**SONNET_5, "cache_read": 0.20},
    "claude-sonnet-5-5": SONNET_5,
    "claude-sonnet-5-6": SONNET_5,
    "claude-haiku": {"in": 1.0, "out": 5.0, "cache_write": 1.25, "cache_write_1h": 2.0,
                     "cache_read": 0.10},
    "claude-haiku-5-5": {
        "in": 0.10, "out": 0.50, "cache_write": 0.125, "cache_write_1h": 0.20, "cache_read": 0.01,
        "long_over": 100_000,
        "long": {"in": 0.50, "out": 2.50, "cache_write": 0.625, "cache_write_1h": 1.0,
                 "cache_read": 0.05}},
}
FIELDS = (("input_tokens", "in"), ("output_tokens", "out"),
          ("cache_creation_input_tokens", "cache_write"), ("cache_read_input_tokens", "cache_read"))


def message_usd(rec, rate):
    """Dollars for one request: its token classes times `rate`. A request over the rate's
    long-prompt threshold pays the `long` prices. Cache writes split into 5-minute and 1-hour
    when the usage line says so; a write it does not split counts as 5-minute."""
    prompt = sum(rec.get(f, 0) for f in ("input_tokens", "cache_creation_input_tokens",
                                         "cache_read_input_tokens"))
    if rate.get("long") and prompt > rate.get("long_over", 0):
        rate = rate["long"]
    writes = rec.get("cache_creation_input_tokens", 0)
    hour = min(rec.get("cache_write_1h_tokens", 0), writes)
    return (rec.get("input_tokens", 0) * rate["in"] + rec.get("output_tokens", 0) * rate["out"]
            + rec.get("cache_read_input_tokens", 0) * rate["cache_read"]
            + (writes - hour) * rate["cache_write"]
            + hour * rate.get("cache_write_1h", rate["cache_write"])) / 1_000_000


def price_for(model, prices):
    keys = [k for k in prices if isinstance(model, str) and model.startswith(k)]
    return prices[max(keys, key=len)] if keys else None


class CostMeter:
    """Both cost figures, fed one transcript entry at a time (so a caller that already walks
    the file does not read it twice). Call end_file() after each file, then result()."""

    def __init__(self, prices=None, since=None, until=None, top=None):
        self.top = top
        self.tool_names = {}  # tool_use id -> tool name, to name what a request followed
        self.after_tool = None  # tool whose result is the latest entry before the next request
        self.prices = prices or PRICES
        self.lo = lib.parse_ts(since) if isinstance(since, str) else since
        self.hi = lib.parse_ts(until) if isinstance(until, str) else until
        if isinstance(until, str) and len(until) == 10 and self.hi is not None:
            self.hi += 86399  # a date-only upper bound spans the whole day
        self.messages = {}  # message id -> {"model", token fields}: per-field max over repeats
        self.state_total, self.saw_state = 0.0, False
        self.unknown_flag = False  # the harness flagged an unpriced model in its last cost entry
        self.prev = self.seg_last = None

    def feed(self, path, ln, o):
        state = lib.cost_state(o)  # the harness's own running cost, if this entry carries it
        if state is not None:
            v, self.unknown_flag = state
            self.saw_state = True
            if self.prev is not None and v < self.prev:
                self.state_total += self.seg_last
            self.prev = self.seg_last = v
            return
        if o.get("type") == "user":
            self._note_tool_result(o)
            return
        if o.get("type") != "assistant":
            return
        if not lib.in_window(lib.entry_time(o), self.lo, self.hi):
            return
        msg = lib.message_of(o)
        after, self.after_tool = self.after_tool, None  # any assistant entry ends "right before"
        content = msg.get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_use" and block.get("id"):
                self.tool_names[block["id"]] = block.get("name")
        usage = msg.get("usage")
        if not isinstance(usage, dict):
            return
        key = msg.get("id") if isinstance(msg.get("id"), str) and msg.get("id") \
            else f"{path}:{ln}"
        if key not in self.messages:
            self.messages[key] = {"model": msg.get("model"), "path": path, "line": ln,
                                  "message_id": msg.get("id") or None,
                                  "after_tool": after}
        rec = self.messages[key]
        if msg.get("model"):
            rec["model"] = msg["model"]
        for field, _ in FIELDS:
            v = usage.get(field)
            if isinstance(v, (int, float)):
                rec[field] = max(rec.get(field, 0), v)
        split = usage.get("cache_creation")
        hour = split.get("ephemeral_1h_input_tokens") if isinstance(split, dict) else None
        if isinstance(hour, (int, float)):
            rec["cache_write_1h_tokens"] = max(rec.get("cache_write_1h_tokens", 0), hour)
        # An advisor call (a stronger model asked mid-turn) appears only here: the top-level
        # token fields cover the caller's own iterations. The harness bills it.
        advisor = [i for i in usage.get("iterations") or []
                   if isinstance(i, dict) and i.get("type") == "advisor_message"]
        if len(advisor) > len(rec.get("advisor", ())):
            rec["advisor"] = advisor

    def _note_tool_result(self, o):
        content = lib.message_of(o).get("content")
        ids = [b.get("tool_use_id") for b in content if isinstance(b, dict)
               and b.get("type") == "tool_result"] if isinstance(content, list) else []
        # a human turn between a result and the next request clears it: the request follows a human
        self.after_tool = self.tool_names.get(ids[-1]) if ids else None

    def end_file(self):
        if self.seg_last is not None:
            self.state_total += self.seg_last
        self.prev = self.seg_last = None
        self.after_tool = None
        self.tool_names = {}

    def _bill(self, model, rec, by_model, warnings):
        """Add one request to `by_model`; its dollars, or None when the model has no price."""
        entry = by_model.setdefault(str(model), {"messages": 0, "usd": 0.0, "tokens": 0})
        entry["messages"] += 1
        entry["tokens"] += sum(rec.get(f, 0) for f, _ in FIELDS)
        rate = price_for(model, self.prices)
        if rate is None:
            warning = f"unknown model id {model!r}: priced at 0"
            if warning not in warnings:
                warnings.append(warning)
            return None
        usd = message_usd(rec, rate)
        entry["usd"] += usd
        return usd

    def result(self):
        by_model, warnings, total, ranked = {}, [], 0.0, []
        for rec in self.messages.values():
            usd = self._bill(rec["model"], rec, by_model, warnings)
            advisor_usd = 0.0
            for call in rec.get("advisor", ()):
                hour = (call.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0)
                advisor_usd += self._bill(call.get("model"), {**call, "cache_write_1h_tokens": hour},
                                          by_model, warnings) or 0.0
            total += (usd or 0.0) + advisor_usd
            if usd is not None:
                ranked.append((usd + advisor_usd, rec, advisor_usd))
        for entry in by_model.values():
            entry["usd"] = round(entry["usd"], 4)
        out = {
            "usage_usd": round(total, 4),
            "cost_state_usd": round(self.state_total, 4) if self.saw_state else None,
            "unknown_model_cost": self.unknown_flag,
            "messages": len(self.messages),
            "by_model": by_model,
            "warnings": warnings,
            "windowed": self.lo is not None or self.hi is not None,
            "note": "cost_state_usd is cumulative and ignores the window",
        }
        if self.top is not None:
            ranked.sort(key=lambda t: (-t[0], t[1]["path"], t[1]["line"]))
            out["top"] = [{"usd": round(usd, 4), "advisor_usd": round(adv, 4), "path": r["path"],
                           "line": r["line"], "message_id": r["message_id"], "model": r["model"],
                           "after_tool": r["after_tool"],
                           **{f: r.get(f, 0) for f, _ in FIELDS}}
                          for usd, r, adv in ranked[:self.top]]
        return out


def cost_of(paths, prices=None, since=None, until=None, top=None):
    meter = CostMeter(prices, since, until, top)
    for path in lib.collect_files(paths):
        for ln, o in lib.iter_entries(path):
            meter.feed(path, ln, o)
        meter.end_file()
    return meter.result()


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--since")
    ap.add_argument("--until")
    ap.add_argument("--prices", help="JSON file: {model-prefix: {in, out, cache_write, cache_read}}")
    ap.add_argument("--top", type=int, metavar="N",
                    help="add the N most expensive single requests, with the tool result before each")
    a = ap.parse_args(argv)
    prices = None
    if a.prices:
        with open(a.prices) as fh:
            prices = json.load(fh)
    result = cost_of(a.paths, prices, a.since, a.until, a.top)
    json.dump(result, sys.stdout, indent=2, sort_keys=True)
    print()
    for w in result["warnings"]:
        print(f"warning: {w}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
