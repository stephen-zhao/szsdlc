"""What a status change implies beyond the status, for every command that makes one."""

from __future__ import annotations

import datetime as dt
import shlex
from collections.abc import Sequence
from typing import Any

from ..errors import BadInput, Refused, SzsdlcError
from ..model import Entity
from . import _journal, _queries
from ._project import Project


def unplaced_on(roadmaps: dict, entity: Entity, status: str) -> list:
    """The roadmaps it must be put on before it can move to `status`."""
    from ..roadmap import missing_placement

    return [roadmap for roadmap in roadmaps.values()
            if (threshold := roadmap.spec.requires_scheduling.get(entity.type.name)) is not None
            and entity.id.text not in roadmap
            and missing_placement(entity.type.workflow, entity.status, status, threshold)]


def is_groomed(roadmaps: dict, entity: Entity) -> bool:
    """Has it reached every threshold its type has, and is it on those roadmaps?

    Before that it is still a person's to groom and to schedule.
    """
    from ..roadmap import ready_to_start

    return all(ready_to_start(entity.type.workflow, entity.status, threshold, entity.id.text in roadmap)
               for roadmap in roadmaps.values()
               if (threshold := roadmap.spec.requires_scheduling.get(entity.type.name)) is not None)


def check_scheduled(session: Project, entity: Entity, status: str) -> None:
    """Refuse a move out of a step that a roadmap says must be scheduled first.

    Not lifted by `--force`, which is about where the work goes: the fix is one
    command, and `validate` would report the same thing as an error.
    """
    from ..workflow import command_for, step_toward

    for roadmap in unplaced_on(_queries.roadmaps(session), entity, status):
        threshold = roadmap.spec.requires_scheduling[entity.type.name]
        # Only from the step's last phase can it be scheduled, so get there first.
        hop = step_toward(entity, entity.type.workflow.steps[threshold].statuses[-1])
        named = f" --roadmap {roadmap.name}" if len(session.config.roadmaps) > 1 else ""
        raise Refused(
            f"{entity.id.text}: status {entity.status} → {status} blocked, "
            f"{entity.type.name} must be scheduled before it leaves {threshold}.",
            fix=(command_for(entity, hop) if hop else
                 f"szsdlc schedule {entity.id.text} --horizon {roadmap.spec.horizons[-1]}{named}"),
        )


def after_status_change(session: Project, entity: Entity, before: str | None) -> list[str]:
    """What a status change implies beyond the status, for every command that makes one.

    Reaching a terminal state retires the item from every roadmap; leaving one
    is reported. `set` and `drop` both come through here, so a command that
    changes status cannot skip it, which is how `drop` used to leave dropped
    items scheduled (WI-0053). Who holds it follows the status too.
    """
    from . import assignee, review

    notes = (retire_from_roadmaps(session, entity) + assignee.follow_status(entity, before)
             + review.follow_status(entity, before))
    if entity.type.workflow.is_terminal(before or "") and not entity.is_terminal:
        notes += reopen_notes(session, entity)
    return notes


def retire_from_roadmaps(session: Project, entity: Entity) -> list[str]:
    """Take a newly-terminal entity off every roadmap it sits on.

    A roadmap states what is *going to be done*, so a finished entity on one
    is not a plan, it is a leftover — and `validate` says so, as an error.
    Left to the caller that error lands between the two halves of every single
    close: `set … status=done` fails validation until `unschedule` follows it.
    The `Stop` hook blocks on errors, so finishing a work item would end each
    session by refusing to end it.

    Scheduling stays manual in the other direction on purpose. Deciding *when*
    something is worked is a judgment about the whole set; noticing that a
    finished thing is finished is bookkeeping, and bookkeeping is what this
    framework exists to stop charging people for.
    """
    if not entity.is_terminal:
        return []

    from ..roadmap import load_all as load_roadmaps

    removed = []
    for roadmap in load_roadmaps(session.config).values():
        if roadmap.remove(entity.id.text):
            roadmap.save()
            removed.append(f"off {roadmap.name}")
    return removed


def force_reason(entity: Entity, assignments: Sequence[str], force: bool,
                 reason: str | None) -> str | None:
    """The reason a forced `set` gives, or a refusal; None without `force`.

    Checked before anything is written, so a refusal never leaves half a
    change. Forcing is a person overriding the workflow, and the reason is
    what makes the override legible later — so it is required and never
    defaulted. (The CLI reads it from stdin when `--reason` is not given.)
    """
    ref = entity.id.text
    statuses = [a for a in assignments if a.partition("=")[0].strip() == "status"]
    if not force:
        if reason is not None:
            raise BadInput(
                f"set: --reason explains a forced move, and there is no --force.",
                fix=f"szsdlc set {ref} {' '.join(map(shlex.quote, assignments))}",
            )
        return None
    if not statuses:
        raise BadInput(
            f"set: --force applies only to a status= assignment, and there is none.",
            fix=f'szsdlc set {ref} status=<status> --force --reason "why"',
        )
    reason = " ".join((reason or "").split())
    if not reason:
        raise BadInput(
            f"{ref}: a forced status change needs a reason, so the exception "
            f"is legible later.",
            fix=f"szsdlc set {ref} {' '.join(map(shlex.quote, assignments))} "
                f'--force --reason "why this move"',
        )
    return reason


def record_forced_move(entity: Entity, transition: Any, reason: str) -> None:
    """The latest forced move in `forced_reason`, the history in the journal.

    Both are opt-in by declaration, never by type name: a type that declares
    no `forced_reason` gets no field, and one with no journal — or a layout
    with nowhere to keep one — keeps no history. A forced move never relays
    an entity out to make room; that would be a side effect nobody asked for.
    """
    stamp = dt.date.today().isoformat()
    move = f"{transition.before} → {transition.after}: {reason}"
    if "forced_reason" in entity.type.fields:
        entity.set_field("forced_reason", f"{stamp} {move}")
    _journal.append_journal(entity, f"forced {move}")


def reopen_notes(session: Project, entity: Entity) -> list[str]:
    """What reaching a terminal status had done, now that it is undone.

    Only reported, never reversed. Scheduling is a judgment about the whole
    set, so a reopened item is not put back on a roadmap; dependents are
    blocked again by construction, since only a terminal dependency counts as
    met; a closed parent is pointed out, not reopened.
    """
    notes: list[str] = []
    ref = entity.id.text

    if entity.type.flag("schedulable") and session.config.roadmaps:
        spec = next(iter(session.config.roadmaps.values()))
        named = (f" --roadmap {spec.name}" if len(session.config.roadmaps) > 1 else "")
        notes.append(f"unscheduled — szsdlc schedule {ref} "
                     f"--horizon {spec.horizons[0]}{named}")

    graph = _queries.graph(session)
    blocked = [d.id.text for d in graph.sources(entity, session.config.dependency_relation)
               if not d.is_terminal]
    if blocked:
        notes.append(f"blocks again: {', '.join(blocked)}")

    parent_ref = entity.parent()
    if parent_ref:
        try:
            parent = session.store.get(session.ids.resolve(parent_ref))
        except SzsdlcError:
            parent = None
        if parent is not None and parent.is_terminal:
            notes.append(f"parent {parent.id.text} is {parent.status}")
    return notes
