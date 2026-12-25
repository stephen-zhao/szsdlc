"""szsdlc assignee: who holds an item, taking it, and letting it go.

The word is Jira's and GitHub's, the rule is stricter: an assignee is a lock,
not a label. Taking an item someone else holds is refused, so two agents
working one roadmap never both start the same thing.

An assignment says who and where: the assignee (a person, or an agent's
session), and optionally the session, worktree and git branch the work is
in. The holder's own `set` again is a heartbeat. An assignment that has gone
without one for `assignee_stale_after_hours` is stale: the holder's session
probably died, and the next `set` takes it over, journaled. A person can
take one over at any time with `clear --force --reason`, as with a forced
status move. Reaching a terminal status clears it.

Opt-in by declaration, never by type name: a type is assignable when it
declares the `assignee` field. The built-in actionable types declare it and
the rest of the set; only declared fields are ever written.

An assignment is only worth anything once others can see it, so `set` and
`clear` reach the sdlc backend straight away — the one exception to a turn's
work being recorded once, at its end. On a git backend, `set` first takes in
everything others sent (sending what is unsent here), then decides, writes
and sends. If somebody else's assignment lands in between, the push cannot
rebase over it; the losing side's only unsent change is its own assignment,
so it is replaced by the latest and the take is refused, naming the holder.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from ..errors import BadInput, Refused, SzsdlcError
from ..model import Entity
from . import _journal, _views
from ._precondition import check, entity_for
from ._project import Project
from ._registry import operation
from ._types import Data

HOLDER = "assignee"
SINCE = "assigned"
SEEN = "assignee_seen"
#: Where the work is, as given; param name → field.
WHERE = {"session": "assignee_session", "worktree": "assignee_worktree",
         "branch": "assignee_branch"}
FIELDS = (HOLDER, SINCE, SEEN, *WHERE.values())


@dataclass(frozen=True)
class AssigneeParams(Data):
    ref: str


@dataclass(frozen=True)
class AssigneeSetParams(Data):
    ref: str
    #: Who takes the item: a person, or an agent's session.
    who: str
    session: str | None = None
    worktree: str | None = None
    branch: str | None = None
    expect: str | None = None


@dataclass(frozen=True)
class AssigneeClearParams(Data):
    ref: str
    #: Who is letting go. Clearing someone else's assignment needs `force`.
    who: str
    force: bool = False
    reason: str | None = None
    expect: str | None = None


@dataclass(frozen=True)
class AssigneeResult(Data):
    id: str
    #: The holder afterwards; None when unassigned.
    assignee: str | None
    #: The date the holder took it.
    assigned: str | None
    #: The holder's last heartbeat, UTC to the minute.
    seen: str | None
    session: str | None
    worktree: str | None
    branch: str | None
    #: No heartbeat for longer than the project allows: others may take it.
    stale: bool
    #: The holder before this call.
    before: str | None = None
    #: Set when this call took over a stale assignment.
    took_over: bool = False


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _text(entity: Entity, field: str) -> str | None:
    value = entity.field(field)
    if value is None:
        return None
    if isinstance(value, dt.date):
        return value.isoformat()
    return str(value).strip() or None


def holder(entity: Entity) -> str | None:
    """Who holds `entity`, or None. Blank counts as nobody."""
    return _text(entity, HOLDER) if HOLDER in entity.type.fields else None


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(second=0, microsecond=0)


def _stamp(moment: dt.datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%MZ")


def _last_seen(entity: Entity) -> dt.datetime | None:
    """The last heartbeat; the day it was taken when there is none."""
    seen = _text(entity, SEEN)
    if seen:
        try:
            return dt.datetime.fromisoformat(seen)
        except ValueError:
            pass
    since = entity.field(SINCE)
    if isinstance(since, dt.date):
        return dt.datetime.combine(since, dt.time(), dt.UTC)
    return None


def is_stale(entity: Entity, hours: int, now: dt.datetime | None = None) -> bool:
    """Held, and silent for longer than `hours`; never when `hours` is 0."""
    if holder(entity) is None or hours <= 0:
        return False
    seen = _last_seen(entity)
    if seen is None:
        # Nothing says when it was last heard from, so nothing says it went
        # quiet: only a forced clear takes it over.
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=dt.UTC)
    return (now or _now()) - seen > dt.timedelta(hours=hours)


def live_holder(entity: Entity, hours: int) -> str | None:
    """Who holds `entity` and is still heard from; None when free or stale."""
    return None if is_stale(entity, hours) else holder(entity)


def _result(entity: Entity, hours: int, before: str | None = None,
            took_over: bool = False) -> AssigneeResult:
    return AssigneeResult(
        entity.id.text, holder(entity), _text(entity, SINCE), _text(entity, SEEN),
        *(_text(entity, field) for field in WHERE.values()),
        stale=is_stale(entity, hours), before=before, took_over=took_over)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def _assignable(entity: Entity) -> None:
    if HOLDER not in entity.type.fields:
        raise BadInput(
            f"{entity.type.name} declares no {HOLDER} field, so nothing of that "
            f"type can be assigned.",
            fix=f"declare entity_types.{entity.type.name}.fields.{HOLDER}",
        )
    required = [f for f in FIELDS if f in entity.type.fields
                and entity.type.fields[f].required]
    if required:
        # Clearing an assignment removes these, which a required field forbids.
        raise BadInput(
            f"{entity.type.name} declares {required[0]} as required, and an "
            f"assignment is cleared, so it cannot be.",
            fix=f"set entity_types.{entity.type.name}.fields.{required[0]}.required to false",
        )


def _who(who: str) -> str:
    who = " ".join(who.split())
    if not who:
        raise BadInput("assignee: who is taking it?",
                       fix="szsdlc assignee set <ref> --who <name>")
    return who


def _write(entity: Entity, values: dict[str, Any]) -> None:
    """Write each declared field; a field the type does not declare is skipped."""
    for field, value in values.items():
        if field in entity.type.fields and value is not None:
            entity.set_field(field, value)


def _unset_all(entity: Entity) -> None:
    for field in FIELDS:
        if field in entity.type.fields:
            entity.unset_field(field)


def _journal_line(entity: Entity, message: str) -> None:
    """History in the journal when the type keeps one where it already can.

    Never relays an entity out to make room, as a forced move does not:
    that would be a side effect nobody asked for.
    """
    artifact = entity.type.journal_artifact
    if artifact and entity.artifact_path(artifact) is not None:
        _journal.append_journal(entity, artifact, message)


def clear_on_terminal(entity: Entity) -> list[str]:
    """A finished item is held by nobody; called by every status change."""
    was = holder(entity)
    if not entity.is_terminal or was is None:
        return []
    _unset_all(entity)
    return [f"unassigned (was {was})"]


# ---------------------------------------------------------------------------
# Reaching the backend
# ---------------------------------------------------------------------------


def _send(project: Project, reason: str):
    """Sync now, whatever the turn; the backend's report, or None."""
    from .. import sync as sync_module

    return sync_module.run(project, reason)


def _take_in(project: Project, ref: str) -> Project:
    """Everyone else's latest, before deciding anything; a reloaded project.

    Sends what is unsent here too, which is how a git sync integrates. A
    failure refuses before anything is written, so a take never rests on a
    stale view of who holds what.
    """
    report = _send(project, f"before assigning {ref}")
    if report is not None and not report.ok:
        raise Refused(f"assignee: cannot see others' assignments: {report.problem}",
                      fix=report.fix or "szsdlc sync")
    return Project(str(project.config.root))


def _lost_the_race(project: Project, ref: str, problem: str | None) -> Refused:
    """The send was refused: replace ours with the latest and say who holds it.

    `_take_in` sent everything else first, so the only unsent change the
    refresh can replace is this assignment.
    """
    from .. import backend as backend_module

    store = backend_module.locate(project.config.root)
    if store is not None:
        refreshed = backend_module.refresh(store)
        if not refreshed.ok:
            # Neither sent nor withdrawn: say so, rather than guess at a race.
            return Refused(f"assignee: {ref} was not sent ({problem}), and the store "
                           f"could not be refreshed: {refreshed.problem}",
                           fix=refreshed.fix or "szsdlc refresh --force")
    try:
        latest = holder(Project(str(project.config.root)).entity(ref))
    except SzsdlcError:  # the refusal below is the useful part either way
        latest = None
    if latest is not None:
        return Refused(f"{ref}: assigned to {latest}, who took it first.",
                       fix=f"szsdlc assignee show {ref}")
    # Nobody else holds it: the send failed for another reason, and the
    # refresh withdrew ours, so the store is consistent and a retry is safe.
    return Refused(f"assignee: {ref} could not be sent, so it was not assigned: {problem}",
                   fix=f"szsdlc assignee set {ref}")


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


@operation("assignee", params=AssigneeParams, result=AssigneeResult, kind="query")
def assignee(params: AssigneeParams, project: Project) -> AssigneeResult:
    """Who holds an item, where, since when, and whether it has gone stale."""
    entity = project.entity(params.ref)
    _assignable(entity)
    return _result(entity, project.config.assignee_stale_after_hours)


def _decided(project: Project):
    """Hold the project's assignment lock: look, decide and write as one step.

    Two takers sharing a directory cannot interleave between the check and
    the save; across clones, the backend's send is what decides (`_take_in`,
    `_lost_the_race`).
    """
    from .. import backend as backend_module

    return backend_module.assignment_lock(project.config.root)


@operation("assignee_set", params=AssigneeSetParams, result=AssigneeResult, kind="mutation")
def assignee_set(params: AssigneeSetParams, project: Project) -> AssigneeResult:
    """Take an item, or beat the heart of one you hold.

    Refused while someone else holds it and is still heard from; a stale
    assignment is taken over, and the journal says from whom.
    """
    with _decided(project):
        return _set(params, project)


def _set(params: AssigneeSetParams, project: Project) -> AssigneeResult:
    who = _who(params.who)
    entity = entity_for(project, params.ref, params.expect)
    _assignable(entity)
    ref = entity.id.text
    project = _take_in(project, ref)
    entity = project.entity(ref)
    check(entity, params.expect)  # what arrived may have changed it since the caller read
    hours = project.config.assignee_stale_after_hours

    if entity.is_terminal:
        raise Refused(f"{ref} is {entity.status}; there is nothing left to take.",
                      fix=f"szsdlc show {ref}")
    current = holder(entity)
    stale = is_stale(entity, hours)
    if current is not None and current != who and not stale:
        where = ", ".join(f"{k} {v}" for k, v in
                          ((k, _text(entity, f)) for k, f in WHERE.items()) if v)
        raise Refused(
            f"{ref}: assigned to {current}" + (f" ({where})" if where else "")
            + f", last seen {_stamp(_last_seen(entity) or _now())}.",
            fix="szsdlc next --unassigned",
            see=f'a person takes it over: szsdlc assignee clear {ref} --force --reason "why"',
        )

    now = _now()
    took_over = current is not None and current != who
    if current != who:
        _unset_all(entity)  # a takeover keeps nothing of the previous holder's
        _write(entity, {HOLDER: who, SINCE: now.date()})
        _journal_line(entity, f"assigned to {who}" + (
            f", taking over from {current} (no heartbeat for over {hours}h)"
            if took_over else ""))
    _write(entity, {SEEN: _stamp(now),
                    **{field: getattr(params, name) for name, field in WHERE.items()}})
    entity.save()
    _views.redraw(project)

    report = _send(project, f"assign {ref} to {who}")
    if report is not None and not report.ok:
        raise _lost_the_race(project, ref, report.problem)
    return _result(entity, hours, current, took_over)


@operation("assignee_clear", params=AssigneeClearParams, result=AssigneeResult,
           kind="mutation")
def assignee_clear(params: AssigneeClearParams, project: Project) -> AssigneeResult:
    """Let an item go. Someone else's assignment needs `force` and a reason."""
    with _decided(project):
        return _clear(params, project)


def _clear(params: AssigneeClearParams, project: Project) -> AssigneeResult:
    who = _who(params.who)
    entity = entity_for(project, params.ref, params.expect)
    _assignable(entity)
    ref = entity.id.text
    reason = " ".join((params.reason or "").split())
    if params.reason is not None and not params.force:
        raise BadInput("assignee clear: --reason explains --force, and there is no --force.",
                       fix=f"szsdlc assignee clear {ref}")
    # Decide on who holds it now, not on what this clone last saw.
    project = _take_in(project, ref)
    entity = project.entity(ref)
    check(entity, params.expect)
    hours = project.config.assignee_stale_after_hours

    current = holder(entity)
    if current is None:
        return _result(entity, hours)
    if current != who:
        if not params.force:
            raise Refused(
                f"{ref}: assigned to {current}, not {who}.",
                fix=f'szsdlc assignee clear {ref} --force --reason "why"',
                see="taking over someone's item is a person's decision",
            )
        if not reason:
            raise BadInput(
                f"{ref}: clearing someone else's assignment needs a reason, so "
                f"the takeover is legible later.",
                fix=f'szsdlc assignee clear {ref} --force --reason "why"',
            )

    _unset_all(entity)
    line = f"unassigned (was {current})"
    _journal_line(entity, f"{line}, by {who}: {reason}" if current != who else line)
    entity.save()
    _views.redraw(project)

    report = _send(project, f"unassign {ref}")
    if report is not None and not report.ok:
        raise Refused(f"assignee: {ref} was unassigned locally, but not sent: "
                      f"{report.problem}", fix=report.fix or "szsdlc sync")
    return _result(entity, hours, current)
