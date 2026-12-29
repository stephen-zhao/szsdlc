"""Preconditions: refuse to write over a change made since the caller read, or outside the project."""

from __future__ import annotations

from .. import atomic
from ..errors import StalePrecondition
from ..model import Entity
from ._project import Project


def check(entity: Entity, expect: str | None) -> None:
    """Refuse an entity whose file leads out of the project, or that no longer hashes to `expect`.

    Called before anything is written. A CLI command runs on what is there,
    so it passes no `expect`. A caller that showed something, then writes it,
    passes the `hash` it was shown; `body set` is one when it opens `$EDITOR`.
    """
    # The save would refuse it too, but some callers write the journal first.
    atomic.check_inside(entity.path, entity.config.root)
    if expect is not None and entity.content_hash() != expect:
        raise StalePrecondition(
            f"{entity.id.text} changed since it was read.",
            fix=f"szsdlc show {entity.id.text}",
        )


def entity_for(project: Project, ref: str, expect: str | None) -> Entity:
    """The entity `ref` names, refused as stale if `expect` no longer matches it."""
    entity = project.entity(ref)
    check(entity, expect)
    return entity
