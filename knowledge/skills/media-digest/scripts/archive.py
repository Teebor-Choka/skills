#!/usr/bin/env python3
"""Archive snapshot helpers for fetch.sh.

parse URL     print {"original", "snapshot", "archive_url"} as JSON; exit 1 when URL is not an
              archive.is-family snapshot URL (https://archive.is/<14-digit time>/<original>)
blocked FILE  exit 0 when FILE is the archive CAPTCHA page instead of an article, else 1
"""
import json
import re
import sys

HOSTS = r"(?:www\.)?archive\.(?:is|ph|today|md|vn|fo|li)"
SNAP = re.compile(rf"^https?://{HOSTS}/(\d{{14}}|newest)/(https?:/{{1,2}}.+)$")
MARKERS = ("one more step", "g-recaptcha", "cf-turnstile", "hcaptcha", "complete the security check")


def parse(url):
    m = SNAP.match(url.strip())
    if not m:
        return None
    when, orig = m.groups()
    orig = re.sub(r"^(https?:)/{1,2}", r"\1//", orig)
    return {"original": orig, "snapshot": None if when == "newest" else when, "archive_url": url.strip()}


def blocked(text):
    low = text.lower()
    visible = re.sub(r"<[^>]+>", " ", text)
    return any(k in low for k in MARKERS) and len(visible.split()) < 800


def main(argv):
    if len(argv) == 3 and argv[1] == "parse":
        info = parse(argv[2])
        if info is None:
            return 1
        print(json.dumps(info))
        return 0
    if len(argv) == 3 and argv[1] == "blocked":
        with open(argv[2], errors="replace") as f:
            return 0 if blocked(f.read()) else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
