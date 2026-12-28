"""Replacing a project file whole: a reader sees the old file or the new one, never part of either.

Writing in place truncates the destination first, so a concurrent read could
catch it empty or half-written, and a save killed part-way left it so for good
(WI-0105). Every file szsdlc keeps is written here instead.

This says nothing about two writers: the later one still wins.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
import time
from pathlib import Path

from .errors import Refused

#: A temporary file is `.<name>.<random><SUFFIX>`, beside the file it replaces.
#: Whatever lists or stages a project's files leaves these out.
SUFFIX = ".szsdlc-tmp"

#: A temporary file this old was left by a write that was killed; a younger one may be in use.
_ABANDONED_AFTER = 3600.0

#: How long to wait for another process to let go of the destination.
_BUSY_FOR = 2.0


def is_temporary(path: Path) -> bool:
    """Whether `path` is a write in progress, or what a killed one left."""
    return path.name.startswith(".") and path.name.endswith(SUFFIX)


def write(path: Path, data: bytes, *, new_mode: int = 0o666) -> None:
    """Replace `path` with `data`, or leave it exactly as it was.

    The file keeps its permissions, and a symlink stays one: the file it names
    is what gets replaced.

    Args:
        path: The file to replace; its directory must exist.
        data: Its whole new content.
        new_mode: The permissions of a file that does not exist yet, less the umask.

    Raises:
        Refused: another process kept the file open (Windows only).
        OSError: the file or its directory cannot be written.
    """
    target = Path(os.path.realpath(path))
    try:
        mode = stat.S_IMODE(target.stat().st_mode)
    except FileNotFoundError:
        mode = None
    # Replacing needs no permission on the file itself, so without this a
    # file someone made read-only would be overwritten.
    if mode is not None and not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))

    _remove_abandoned(target)
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(8)}{SUFFIX}")
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), new_mode)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if mode is not None:
            os.chmod(temporary, mode)
        _replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _replace(temporary: Path, target: Path) -> None:
    """`os.replace`, waiting for a while on Windows, which refuses it while the target is open."""
    deadline = time.monotonic() + _BUSY_FOR
    while True:
        try:
            os.replace(temporary, target)
            return
        except PermissionError:
            if not _waits_for_readers():
                raise  # not about who has it open: waiting changes nothing
            if time.monotonic() >= deadline:
                raise Refused(
                    f"{target} is open in another program, so it was not saved; it is unchanged.",
                    fix="close the program that has it open, then run the command again",
                ) from None
        time.sleep(0.05)


def _waits_for_readers() -> bool:
    """Whether this platform refuses to replace a file that someone has open."""
    return os.name == "nt"


def _remove_abandoned(target: Path) -> None:
    """Remove what killed writes of `target` left beside it."""
    prefix = f".{target.name}."
    with contextlib.suppress(OSError), os.scandir(target.parent) as entries:
        for entry in entries:
            if entry.name.startswith(prefix) and entry.name.endswith(SUFFIX):
                with contextlib.suppress(OSError):
                    if time.time() - entry.stat().st_mtime > _ABANDONED_AFTER:
                        os.unlink(entry.path)
