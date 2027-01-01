"""szsdlc next: actionable work, in roadmap order, unblocked.

Told `who` is asking, it answers with what they should do: first what they have
already, then what is open to them. A dependency holds back only the second kind
of work to take. What somebody has, and what is up for review, was started
already, and with stacked pull requests it is often ahead of what it depends on.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import BadInput
from ..model import Entity
from . import _queries, _status, review
from ._listing import NEXT_LIMIT, bounded
from ._project import Project
from ._registry import operation
from ._types import Data
from .assignee import _who, can_go_on, holder, is_free, is_stale


@dataclass(frozen=True)
class NextRow(Data):
    id: str
    status: str | None
    title: str
    #: On a roadmap, as against queued after everything that is.
    scheduled: bool
    #: Who holds it, and whether they have gone quiet for too long.
    assignee: str | None = None
    assignee_stale: bool = False
    step: str | None = None
    #: `queued`, `active` or `finished`; None at a plain status.
    phase: str | None = None
    #: Who has claimed a review of it.
    reviewers: tuple[str, ...] = ()
    #: Can be taken as it is: free, groomed, scheduled and not blocked. With
    #: `review`, open to another reviewer.
    startable: bool = False


@dataclass(frozen=True)
class NextParams(Data):
    horizon: str | None = None
    parent: str | None = None
    roadmap: str | None = None
    #: Only items held by this assignee.
    assignee: str | None = None
    #: Only items nobody holds, or whose holder has gone stale.
    unassigned: bool = False
    #: Who is asking: what they hold, then what they can take.
    who: str | None = None
    #: Reviews instead: those `who` has to finish, then those open to them.
    review: bool = False
    limit: int = NEXT_LIMIT


@dataclass(frozen=True)
class NextResult(Data):
    rows: tuple[NextRow, ...]
    total: int


@operation("next", params=NextParams, result=NextResult, kind="query")
def next_(params: NextParams, project: Project) -> NextResult:
    if (params.who is not None or params.review) and (params.assignee is not None or params.unassigned):
        raise BadInput("next: --who and --review say what to do next; --assignee and --unassigned filter the list.",
                       fix="use one or the other")
    if params.review and not any(s.holder == "reviewers" for t in project.config.types_with("actionable")
                                 for s in t.workflow.steps.values()):
        raise BadInput("next --review: no step of any actionable type is its reviewers'.",
                       fix="set holder: reviewers on a step of entity_types.<type>.workflow.states")
    who = _who(params.who) if params.who is not None else None
    graph = _queries.graph(project)
    every = _queries.roadmaps(project)
    # Read once: the order and what can be started come from the same roadmaps.
    chosen = ({params.roadmap: every[params.roadmap]} if params.roadmap in every
              else _queries.roadmaps(project, params.roadmap) if params.roadmap else every)
    order = _queries.roadmap_order(chosen, params.horizon)
    parent_id = project.ids.resolve(params.parent).text if params.parent else None
    parent_relation = project.config.data["parent_relation"]
    hours = project.config.assignee_stale_after_hours

    def theirs(entity: Entity) -> bool | None:
        """Does the one asking have it already? None when it is not for them."""
        if params.review:
            if who is not None and review.has_to_finish(entity, who):
                return True
            return False if review.is_open_to(entity, who) else None
        if who is not None and holder(entity) == who:
            return True
        if (who is not None or params.unassigned) and not (
                is_free(entity, hours) and can_go_on(entity, lambda to: not _status.unplaced_on(every, entity, to))):
            return None
        if params.assignee is not None and holder(entity) != params.assignee:
            return None
        return None if _queries.blocked(project, graph, entity) else False

    def startable(entity: Entity) -> bool:
        return params.review or (is_free(entity, hours) and _status.is_groomed(every, entity))

    candidates = []
    for entity in project.store.with_flag("actionable"):
        if entity.is_terminal:
            continue
        if params.horizon and entity.id.text not in order:
            continue
        if parent_id and parent_id not in entity.targets(parent_relation):
            continue
        if (has := theirs(entity)) is not None:
            candidates.append((not has, entity))

    # Scheduled work first, in roadmap sequence; everything else after, by id.
    candidates.sort(key=lambda c: (c[0], order.get(c[1].id.text, len(order)),
                                   c[1].id.prefix, c[1].id.number))
    rows, total = bounded([NextRow(e.id.text, e.status, e.title, e.id.text in order,
                                   holder(e), is_stale(e, hours), *_queries.place(e),
                                   tuple(r.who for r in review.reviewers(e)),
                                   startable=others and startable(e))
                           for others, e in candidates], params.limit)
    return NextResult(rows, total)
