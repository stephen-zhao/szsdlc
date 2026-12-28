"""Appending dated lines to an entity's journal artifact."""

from __future__ import annotations

import datetime as dt
import re

from .. import atomic
from ..model import Entity


def append_journal(entity: Entity, artifact: str, message: str) -> None:
    """Append dated lines to the journal: the one writer `log` and `set --force` share."""
    path = entity.artifact_path(artifact)
    assert path is not None
    stamp = dt.date.today().isoformat()
    body = "".join(f"- {stamp} {line}\n" for line in message.splitlines() if line.strip())

    existing = path.read_bytes().decode("utf-8") if path.is_file() else ""
    if existing and not existing.endswith("\n"):
        existing += "\n"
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
