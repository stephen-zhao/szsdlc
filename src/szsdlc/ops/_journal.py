"""Appending dated lines to an entity's journal artifact."""

from __future__ import annotations

import datetime as dt
import re
from pathlib import Path

from .. import atomic
from ..errors import Refused
from ..model import Entity


def journal_path(entity: Entity) -> Path | None:
    """Where this entity's journal is, or None when it keeps none.

    Raises:
        Refused: the journal is a link out of the entity's directory. Ask
            before changing anything, so that a refusal changes nothing.
    """
    artifact = entity.type.journal_artifact
    if not artifact or entity.home is None:
        return None
    path = entity.artifact_path(artifact)
    if path is None:
        raise Refused(f"{entity.id.text}: {artifact} is a link out of {entity.home}, so szsdlc will not write to it.",
                      fix=f"replace {entity.home / artifact} with a file")
    return path


def append_journal(entity: Entity, message: str) -> None:
    """Append dated lines to the journal, if the entity keeps one: the one writer of it.

    It never lays an entity out again to make room. `log` and `drop` do that
    first; for the others it would be a side effect nobody asked for.
    """
    path = journal_path(entity)
    if path is None:
        return
    stamp = dt.date.today().isoformat()
    body = "".join(f"- {stamp} {line}\n" for line in message.splitlines() if line.strip())

    existing = path.read_bytes().decode("utf-8") if path.is_file() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
    path.parent.mkdir(parents=True, exist_ok=True)  # the journal may be named in a subfolder
    atomic.write(path, (existing + body).encode("utf-8"))


#: `drop`'s journal line. Written and read here only, so the two cannot drift.
_DROPPED = re.compile(r"^- \d{4}-\d{2}-\d{2} dropped \([^)]*\): (?P<reason>.+)$")


def dropped_line(before: str | None, after: str, reason: str) -> str:
    """The journal line `drop` appends, without its date."""
    return f"dropped ({before} → {after}): {' '.join(reason.split())}"


def latest_dropped_reason(entity: Entity) -> str | None:
    """The reason on the latest `dropped` line of the journal, if any."""
    artifact = entity.type.journal_artifact
    path = entity.artifact_path(artifact) if artifact else None
    if path is None or not path.is_file():
        return None
    found = None
    # Line by line, and forgiving of bad bytes as `Entity.read_artifact` is:
    # a long or damaged journal must not stop `show`.
    with path.open(encoding="utf-8", errors="replace") as journal:
        for line in journal:
            match = _DROPPED.match(line.rstrip("\n"))
            if match:
                found = match.group("reason")
    return found
