"""szsdlc convert: change an entity's type; the old id is tombstoned."""

from __future__ import annotations

import contextlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .. import atomic
from ..config import EntityType
from ..errors import BadInput
from ..model import Entity, create_entity
from . import _views
from ._precondition import entity_for
from ._project import Project
from ._registry import operation
from ._types import Data


@dataclass(frozen=True)
class ConvertParams(Data):
    ref: str
    type: str
    expect: str | None = None


@dataclass(frozen=True)
class ConvertResult(Data):
    #: The new entity's id; the old one is tombstoned and still resolves.
    id: str
    was: str
    status: str


@operation("convert", params=ConvertParams, result=ConvertResult, kind="mutation")
def convert(params: ConvertParams, project: Project) -> ConvertResult:
    entity = entity_for(project, params.ref, params.expect)
    target_type = project.config.type_for(params.type)
    if target_type.name == entity.type.name:
        raise BadInput(
            f"convert: {entity.id.text} is already a {target_type.name}.",
            fix=f"szsdlc show {entity.id.text}",
        )

    # A status that exists in both workflows is kept; otherwise the entity
    # restarts, because a status from another workflow means nothing here.
    status = (entity.status if entity.status in target_type.workflow.states
              else target_type.workflow.initial)
    child = convert_entity(project, entity, target_type, status=status)
    _views.redraw(project)
    return ConvertResult(child.id.text, entity.id.text, status)


def convert_entity(project: Project, entity: Entity, target_type: EntityType, *, status: str,
                   fields: dict[str, Any] | None = None) -> Entity:
    """Write `entity` anew as a `target_type`, with its artifacts, and tombstone it."""
    extra = entity.folder_summary()
    if extra and not target_type.carries_artifacts:
        raise BadInput(
            f"convert: a {target_type.name} has nowhere to put an artifact, "
            f"but {entity.id.text} carries {extra}.",
            fix=f"move or remove those artifacts from {entity.home}, then rerun",
        )
    # Artifacts decide the child's layout when the type leaves it open. The
    # alternative is creating it in the cheapest one and dropping them.
    landing = "directory" if extra and target_type.is_dynamic_layout else None

    new_id = project.ids.next_id(target_type)
    child = create_entity(
        project.config, project.ids, target_type,
        title=entity.title, body=entity.body, status=status,
        tags=entity.tags,
        fields=fields,
        relations={k: (v[0] if project.config.relations[k].is_single else v)
                   for k, v in entity.relations.items()
                   if k in {r.name for r in project.config.relations_from(target_type.name)}},
        layout=landing,
    )
    assert child.id == new_id
    # The old entity goes last. Once it is gone, only the tombstone keeps its
    # id from dangling, or from being issued again (WI-0108).
    try:
        if entity.home is not None and child.home is not None:
            for artifact in entity.folder_contents():
                _carry(artifact, child.home / artifact.relative_to(entity.home))
        tombstones = project.ids.tombstones
        tombstones.record(entity.id.text, child.id.text)
        tombstones.save()
    except BaseException:
        project.ids.tombstones.mapping.pop(entity.id.text, None)
        with contextlib.suppress(OSError):
            child.delete()
        raise
    entity.delete()
    return child


def _carry(artifact: Path, to: Path) -> None:
    """Copy one file, link or empty folder to its place in the new entity's directory."""
    to.parent.mkdir(parents=True, exist_ok=True)
    if atomic.is_link(artifact):
        # Written anew: as it stands it may name the directory that is about to be deleted.
        leads = os.path.relpath(os.path.realpath(artifact), os.path.realpath(artifact.parent))
        to.symlink_to(leads, target_is_directory=artifact.is_dir())
    elif artifact.is_dir():
        to.mkdir()
    else:
        shutil.copy2(artifact, to, follow_symlinks=False)
