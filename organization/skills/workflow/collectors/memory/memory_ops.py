#!/usr/bin/env python3
"""Collector shim for memory-ops (reads: memory-log). Exits 3 when run standalone."""
import sys

sys.stderr.write("memory-ops: not a standalone collector, see bindings/memory.py\n")
sys.exit(3)
