"""Replacing a project file whole: a reader sees the old file or the new one, never part of either.

Writing in place truncates the destination first, so a concurrent read could
catch it empty or half-written, and a save killed part-way left it so for good
(WI-0105). Every project file is written here instead. `.gitattributes` is the
exception: it is the repository's own, and `init` only appends to it.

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


def is_link(path: Path) -> bool:
    """Whether `path` is a symlink, or a Windows junction, which only `isjunction` tells from a real folder."""
    return path.is_symlink() or path.is_junction()


def is_outside(path: Path, root: Path) -> bool:
    """Whether writing to `path` would land outside `root`, or in its `.git`, once links are followed."""
    target = Path(os.path.realpath(path))
    base = Path(os.path.realpath(root))
    if not target.is_relative_to(base) or target.is_relative_to(os.path.realpath(base / ".git")):
        return True
    return any(part.lower() == ".git" for part in target.relative_to(base).parts)


def check_inside(path: Path, root: Path) -> None:
    """Refuse a `path` that leads out of the project.

    A repository can carry symlinks, so a project someone else wrote could
    otherwise have szsdlc write to any file of whoever opens it (WI-0110).
    """
    if is_outside(path, root):
        target = os.path.realpath(path)
        led = "" if str(path) == target else f", where {path} leads"
        raise Refused(f"szsdlc will not write to {target}{led}: it is not one of the project's files.",
                      fix="szsdlc validate, then remove the link it names")


def directory(path: Path, root: Path) -> None:
    """Make a project directory, and those above it, unless it leads out of the project."""
    check_inside(path, root)
    path.mkdir(parents=True, exist_ok=True)


def write(path: Path, data: bytes, *, root: Path | None, mode: int | None = None) -> None:
    """Replace `path` with `data`, or leave it exactly as it was.

    The file keeps its permissions and, where this process may set them, its
    owner and group. A symlink stays one: the file it names is replaced.

    Args:
        path: The file to replace. Its directory is made if it is missing.
        data: Its whole new content.
        root: The project sdlc root, which the file must be in. None for a
            file that belongs to no project.
        mode: Permissions to give the file whatever it had. By default it keeps
            its own, and a new file gets the usual ones.

    Raises:
        Refused: the file is outside `root`, or another process kept it open
            (Windows only).
        OSError: the file or its directory cannot be written.
    """
    if root is not None:
        check_inside(path, root)
    target = Path(os.path.realpath(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        old = target.stat()
    except FileNotFoundError:
        old = None
    # Replacing needs no permission on the file itself, so without this a
    # file someone made read-only would be overwritten.
    if old is not None and not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))

    if mode is None and old is not None:
        mode = stat.S_IMODE(old.st_mode)
    _remove_abandoned(target)
    temporary = target.with_name(f".{target.name}.{secrets.token_hex(8)}{SUFFIX}")
    # Never more open than the file will be, even while it is being written.
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                     0o666 if mode is None else mode & 0o600)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        if old is not None:
            _keep_owner(temporary, old)
        if mode is not None:
            os.chmod(temporary, mode)
        _replace(temporary, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _keep_owner(temporary: Path, old: os.stat_result) -> None:
    """Give the new file the old one's owner and group, as far as this process may."""
    new = temporary.stat()
    if (new.st_uid, new.st_gid) == (old.st_uid, old.st_gid) or not hasattr(os, "chown"):
        return
    try:
        os.chown(temporary, old.st_uid, old.st_gid)
    except OSError:  # only root may give a file away; a group one belongs to is allowed
        with contextlib.suppress(OSError):
            os.chown(temporary, -1, old.st_gid)


def _replace(temporary: Path, target: Path) -> None:
    """`os.replace`, waiting for a while on Windows, which refuses it while the target is open."""
    deadline = time.monotonic() + _BUSY_FOR
    while True:
        try:
            os.replace(temporary, target)
            return
        except PermissionError as error:
            if not _waits_for_readers():
                raise  # not about who has it open: waiting changes nothing
            if time.monotonic() >= deadline:
                raise Refused(
                    f"{target} could not be replaced ({error.strerror}), probably because another "
                    "program has it open. It is unchanged.",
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
