"""Opt-in tracing to watch components interact. Off by default so tests stay quiet;
turn on with `trace.enabled = True` or LEDGER_TRACE=1. Nested calls are indented."""

from __future__ import annotations

import os
from contextlib import contextmanager

enabled = os.environ.get("LEDGER_TRACE") == "1"
_depth = 0


def trace(component: str, message: str) -> None:
    if enabled:
        print(f"{'  ' * _depth}[{component}] {message}")


@contextmanager
def span(component: str, message: str):
    global _depth
    trace(component, message)
    _depth += 1
    try:
        yield
    finally:
        _depth -= 1
