#!/usr/bin/env python3
"""Collector shim for memory-refusals (reads: memory-log). Exits 3 when run standalone."""
import sys

sys.stderr.write("memory-refusals: not a standalone collector, see bindings/memory.py\n")
sys.exit(3)
