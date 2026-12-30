#!/usr/bin/env python3
"""Collector shim for memory-recall-cost (reads: memory-log). Exits 3 when run standalone."""
import sys

sys.stderr.write("memory-recall-cost: not a standalone collector, see bindings/memory.py\n")
sys.exit(3)
