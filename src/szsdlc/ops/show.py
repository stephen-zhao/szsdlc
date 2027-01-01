"""szsdlc show: one entity, with the hash a later write passes as `expect`."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import _journal, _queries
from ._paths import relative
from ._project import Project
from ._registry import operation
from ._types import Data


@dataclass(frozen=True)
class ShowParams(Data):
    ref: str
    #: Also build the context bundle an agent reads before working on it.
    context: bool = False


@dataclass(frozen=True)
class ShowResult(Data):
    id: str
    type: str
    status: str | None
    title: str
    tags: tuple[str, ...]
    relations: dict[str, Any]
    #: Keyed off the fields the *type* declares, so the key set is the type's contract.
    fields: dict[str, Any]
    derived: dict[str, str]
    path: str
    #: The entity's file as it stands: frontmatter and body.
    text: str
    #: The content hash a later mutation passes as `expect`.
    hash: str
    bundle: str | None = None
    #: Why it was dropped, from `dropped_reason` or else the journal; None if never.
    dropped_reason: str | None = None
    #: roadmap -> the status or step at which its type must be on that roadmap.
    requires_scheduling: dict[str, str] = field(default_factory=dict)


@operation("show", params=ShowParams, result=ShowResult, kind="query")
def show(params: ShowParams, project: Project) -> ShowResult:
    from .. import context as context_module

    entity = project.entity(params.ref)
    graph = _queries.graph(project)
    return ShowResult(
        id=entity.id.text, type=entity.type.name, status=entity.status,
        title=entity.title, tags=tuple(entity.tags), relations=dict(entity.relations),
        fields={name: entity.field(name) for name in entity.type.fields},
        derived={k: str(v) for k, v in graph.derived(entity).items()},
        path=relative(project.config.root, entity.path), text=entity.render(),
        hash=entity.content_hash(),
        bundle=(context_module.bundle(project.config, graph, entity)
                if params.context else None),
        dropped_reason=_dropped_reason(entity),
        requires_scheduling={name: spec.requires_scheduling[entity.type.name]
                             for name, spec in project.config.roadmaps.items()
                             if entity.type.name in spec.requires_scheduling},
    )


def _dropped_reason(entity) -> str | None:
    if "dropped_reason" in entity.type.fields and entity.field("dropped_reason"):
        return str(entity.field("dropped_reason"))
    return _journal.latest_dropped_reason(entity)
