"""szsdlc list: entities, filtered and bounded."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..config import PHASES
from ..errors import BadInput
from ..text import add_tags, nearest
from . import _queries
from ._listing import DEFAULT_LIMIT, bounded
from ._project import Project
from ._registry import operation
from ._types import Data
from .assignee import HOLDER, holder, is_free


@dataclass(frozen=True)
class EntityRow(Data):
    id: str
    type: str
    status: str | None
    title: str
    tags: tuple[str, ...]
    fields: dict[str, Any]
    step: str | None = None
    #: `queued`, `active` or `finished`; None at a plain status.
    phase: str | None = None


@dataclass(frozen=True)
class ListParams(Data):
    type: str | None = None
    status: str | None = None
    #: Whatever its phase. A plain status is a step of its own.
    step: str | None = None
    phase: str | None = None
    tags: tuple[str, ...] = ()
    parent: str | None = None
    uncovered: bool = False
    unscheduled: bool = False
    #: Only entities held by this assignee.
    assignee: str | None = None
    #: Only what somebody could take: not held, or by someone gone stale.
    unassigned: bool = False
    limit: int = DEFAULT_LIMIT


@dataclass(frozen=True)
class ListResult(Data):
    rows: tuple[EntityRow, ...]
    total: int


def _known(what: str, given: str, known: Iterable[str]) -> None:
    known = list(known)
    if given not in known:
        raise BadInput(f"list: {given!r} is not a {what}.",
                       fix=f"szsdlc list --{what} {nearest(given, known) or known[0]}",
                       see=f"known: {', '.join(known)}")


@operation("list", params=ListParams, result=ListResult, kind="query")
def list_(params: ListParams, project: Project) -> ListResult:
    graph = _queries.graph(project)
    entities = list(project.store)

    if params.type:
        project.config.type_for(params.type)  # refuses with the known types
        entities = [e for e in entities if e.type.name == params.type]
    if params.status:
        entities = [e for e in entities if e.status == params.status]
    if params.step is not None:
        types = [project.config.type_for(params.type)] if params.type else project.config.entity_types.values()
        _known("step", params.step, dict.fromkeys(name for t in types for name in t.workflow.steps))
        entities = [e for e in entities if _queries.place(e)[0] == params.step]
    if params.phase is not None:
        _known("phase", params.phase, PHASES)
        entities = [e for e in entities if _queries.place(e)[1] == params.phase]
    for tag in params.tags:
        normalized = add_tags([], [tag])
        entities = [e for e in entities if set(normalized) <= set(e.tags)]
    if params.parent:
        parent_id = project.ids.resolve(params.parent).text
        relation = project.config.data["parent_relation"]
        entities = [e for e in entities if parent_id in e.targets(relation)]
    if params.uncovered:
        entities = [e for e in entities if _queries.is_uncovered(graph, e)]
    if params.unscheduled:
        scheduled = {i for r in _queries.roadmaps(project).values() for i in r.all_ids()}
        entities = [e for e in entities
                    if e.type.schedulable and not e.is_terminal
                    and e.id.text not in scheduled]

    if params.assignee is not None:
        entities = [e for e in entities if holder(e) == params.assignee]
    if params.unassigned:
        hours = project.config.assignee_stale_after_hours
        entities = [e for e in entities if HOLDER in e.type.fields and not e.is_terminal
                    and is_free(e, hours)]

    entities.sort(key=lambda e: (e.id.prefix, e.id.number))
    rows, total = bounded([
        EntityRow(e.id.text, e.type.name, e.status, e.title, tuple(e.tags),
                  {name: e.field(name) for name in e.type.fields}, *_queries.place(e))
        for e in entities], params.limit)
    return ListResult(rows, total)
