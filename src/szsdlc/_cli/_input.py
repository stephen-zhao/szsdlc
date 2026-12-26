"""Reading free text from an argument, stdin or $EDITOR."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from ..errors import BadInput


def read_text_input(given: str | None) -> str:
    """An argument, or stdin, or `$EDITOR` — never a prompt.

    Capture cost is the whole point: a thought that has to be quoted, escaped
    or confirmed is a thought that does not get captured.
    """
    if given is not None:
        return given
    if not wants_editor(given):
        return sys.stdin.read()
    return read_from_editor()


def wants_editor(given: str | None) -> bool:
    """No argument, and a terminal rather than a pipe: `$EDITOR` is what is left."""
    return given is None and sys.stdin.isatty()


def read_from_editor(initial: str = "", *, nothing_to: str = "capture",
                     fix: str = 'szsdlc capture "the thought"') -> str:
    """What `$EDITOR` saved, starting from `initial`."""
    editor = os.environ.get("SZSDLC_EDITOR") or os.environ.get("EDITOR")
    if not editor:
        raise BadInput(
            f"nothing to {nothing_to}: no text argument, no stdin, and $EDITOR is unset.",
            fix=fix,
        )
    handle, name = tempfile.mkstemp(suffix=".md", prefix=f"szsdlc-{nothing_to}-")
    os.close(handle)
    try:
        if initial:
            Path(name).write_text(initial, encoding="utf-8")
        subprocess.run([*editor.split(), name], check=False)
        return Path(name).read_text(encoding="utf-8")
    finally:
        os.unlink(name)
