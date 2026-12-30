"""Writing results: lines, JSON, bounded listings."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import sys
from collections.abc import Sequence
from typing import Any

#: Whether whoever read this command's output stopped before its end.
_cut_short = False


def out(line: str = "") -> None:
    """Print one line. Nothing is raised when nobody reads it any more, as in `szsdlc list | head -1`.

    The command has to go on: a mutation's redraw and sync come after its report (WI-0127).
    """
    try:
        print(line)
    except OSError as error:
        if not _is_closed_pipe(error):
            raise
        _discard_the_rest()


def emit_json(payload: Any) -> None:
    out(json.dumps(payload, indent=None, separators=(",", ":"), default=str))


def begin() -> None:
    """Forget what happened to an earlier command's output, for a caller that runs several."""
    global _cut_short
    _cut_short = False


def was_cut_short() -> bool:
    """Send what is still buffered, and say whether anyone was left to read all of it."""
    try:
        if sys.stdout is not None:
            sys.stdout.flush()
    except OSError as error:
        if _is_closed_pipe(error):  # Python reports anything else itself, at exit
            _discard_the_rest()
    return _cut_short


def _is_closed_pipe(error: OSError) -> bool:
    return isinstance(error, BrokenPipeError) or (os.name == "nt" and error.errno == errno.EINVAL)


def _discard_the_rest() -> None:
    """Point stdout at the null device: what is buffered is written again, at exit if not before."""
    global _cut_short
    _cut_short = True
    with contextlib.suppress(OSError, ValueError):  # a stream with no file behind it
        null = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(null, sys.stdout.fileno())
        finally:
            os.close(null)


def bound_note(total: int, limit: int) -> str | None:
    """C6 — say so when a listing was cut. A silently capped list reads as
    "nothing more to see", which is the one thing it must never mean."""
    if limit <= 0 or total <= limit:
        return None
    return f"showing {limit} of {total} — rerun with --limit 0"


def id_width(rows: Sequence[Any]) -> int:
    """Ids are `<PREFIX>-<NNNN>` and prefixes differ in length, so a listing
    that mixes types has a ragged left edge unless the column is measured.
    Padded per call rather than to a constant, so a single-type listing does
    not pay for the longest prefix the project happens to declare."""
    return max((len(row.id) for row in rows), default=0)
