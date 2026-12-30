#!/usr/bin/env python3
"""Collector shim for memory-recall-hit-rate (reads: memory-log). Exits 3 when run standalone."""
import sys

sys.stderr.write("memory-recall-hit-rate: not a standalone collector, see bindings/memory.py\n")
sys.exit(3)
