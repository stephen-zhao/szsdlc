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

In a workflow whose steps have phases, holding an item and its status are one
fact: `queued` and `active` have a holder and `finished` has none. So `set`
moves the status in the same write as the assignment, to `active` for whoever
takes the item and to `queued` for someone it is given to, and every status
change comes through `follow_status`. There only an `active` item goes stale:
one that is queued, or waiting for a review or a merge, is not worked on.

Opt-in by declaration, never by type name: a type is assignable when it
declares the `assignee` field. The built-in actionable types declare it and
the rest of the set; only declared fields are ever written.

An assignment is only worth anything once others can see it, so `set` and
`clear` reach the sdlc backend straight away — the one exception to a turn's
work being recorded once, at its end. On a git backend, `set` first takes in
everything others sent (sending what is unsent here), then decides, writes
and sends. If somebody else's change to the item lands in between, nothing is
sent: git could merge the two, a different line each, into a state neither
wrote. The losing side's only unsent change is its own, so it is replaced by
the latest and the take is refused, naming the holder.

A status change that decides who may hold the item goes the same way
(`changes_hands`): `set` and `drop` take in, decide, send, and withdraw.
"""

from __future__ import annotations

import datetime as dt
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..config import State
from ..errors import BadInput, Refused, SzsdlcError
from ..model import Entity
from . import _journal, _status, _views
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
#: Outlives the assignment, so it is not one of `FIELDS`.
AUTHOR = "finished_by"
#: Everyone who has had it in execution, so that none of them reviews it. Outlives it too.
WORKERS = "executed_by"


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
    #: The step to take it for, where that is not plain from its status.
    step: str | None = None
    #: Give it to `who` to start later, rather than take it for them now.
    queue: bool = False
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
    status: str | None = None
    #: The status before this call, when the call moved it.
    status_before: str | None = None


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
    """Held, and silent for longer than `hours`; never when `hours` is 0, nor
    in a phase where nobody is working on it."""
    if holder(entity) is None or hours <= 0:
        return False
    state = _state(entity)
    if state is not None and state.phase not in (None, "active"):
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


def _state(entity: Entity, status: str | None = None) -> State | None:
    return entity.type.workflow.states.get(status or entity.status or "")


def wants_holder(entity: Entity, status: str | None = None) -> bool:
    """Is `status`, or the one it is at, a phase that an assignee has it in?"""
    state, step = _state(entity, status), entity.type.workflow.step_of(status or entity.status)
    return (HOLDER in entity.type.fields and state is not None and step is not None
            and step.assignable and state.phase in ("queued", "active"))


def _steps_after(entity: Entity) -> list[str]:
    """The steps an assignee can take it on to from the one it is in."""
    workflow = entity.type.workflow
    here = workflow.step_of(entity.status)
    return [name for name in (here.to if here else ())
            if name != here.name and workflow.steps[name].assignable]


def is_built(entity: Entity) -> bool:
    """Has it left the hands of whoever built it, for a review, a fix or a merge?"""
    state = _state(entity)
    if state is None or state.phase is None:
        return False
    if entity.type.workflow.steps[state.step].holder != "assignee":
        return True
    return state.phase == "finished" and not _steps_after(entity)


def is_free(entity: Entity, hours: int) -> bool:
    """Is it anybody's to take: held by nobody still heard from, and not in,
    or finished and waiting for, a step that is not an assignee's?"""
    if HOLDER not in entity.type.fields or live_holder(entity, hours) is not None:
        return False
    state = _state(entity)
    if state is None or state.phase is None:
        return True
    if state.phase == "finished":
        return bool(_steps_after(entity))
    return entity.type.workflow.steps[state.step].assignable


def can_go_on(entity: Entity, allowed: Callable[[str], bool]) -> bool:
    """Is taking it `allowed`, where that moves it on to another step?"""
    state, steps = _state(entity), _steps_after(entity)
    if state is None or state.phase in ("queued", "active") or not steps:
        return True
    return any(allowed(entity.type.workflow.steps[name].statuses[0]) for name in steps)


def _result(entity: Entity, hours: int, before: str | None = None,
            took_over: bool = False, status_before: str | None = None) -> AssigneeResult:
    return AssigneeResult(
        entity.id.text, holder(entity), _text(entity, SINCE), _text(entity, SEEN),
        *(_text(entity, field) for field in WHERE.values()),
        stale=is_stale(entity, hours), before=before, took_over=took_over,
        status=entity.status,
        status_before=status_before if status_before != entity.status else None)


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


def _unset_all(entity: Entity, fields: tuple[str, ...] = FIELDS) -> None:
    for field in fields:
        if field in entity.type.fields:
            entity.unset_field(field)


def _assign(entity: Entity, who: str, now: dt.datetime) -> None:
    _unset_all(entity)  # nothing of the previous holder's is kept
    _write(entity, {HOLDER: who, SINCE: now.date()})


# ---------------------------------------------------------------------------
# With the status
# ---------------------------------------------------------------------------


def check_held(entity: Entity, status: str) -> None:
    """Refuse a move into a phase that needs a holder, when there is none."""
    from ..workflow import command_for

    if lacks_holder(entity, status):
        whom = "nobody holds it" if wants_holder(entity, status) else "no reviewer has started"
        raise Refused(f"{entity.id.text}: status {entity.status} → {status} blocked, {whom}.",
                      fix=command_for(entity, status))


def lacks_holder(entity: Entity, status: str) -> bool:
    """Would it be at `status` with nobody holding it? An author gets it back."""
    step, state = entity.type.workflow.step_of(status), _state(entity, status)
    if step is not None and step.holder == "reviewers":
        from .review import reviewers

        # `queued` with nobody named is how work is handed over for review.
        return state.phase == "active" and not any(r.phase == "active" for r in reviewers(entity))
    if not wants_holder(entity, status) or holder(entity) is not None:
        return False
    return step.holder != "author" or not _text(entity, AUTHOR)


def changes_hands(entity: Entity, status: str) -> bool:
    """Would a move to `status` decide who may hold it?

    That is any move into, out of or within a step with phases, and any that
    ends it: then nobody does, also not who has taken it on another machine
    by now. Between open plain statuses the holder stays.
    """
    workflow = entity.type.workflow
    if HOLDER not in entity.type.fields or status not in workflow.states:
        return False
    steps = (workflow.step_of(entity.status), workflow.step_of(status))
    return workflow.is_terminal(status) or any(step is not None and step.phases for step in steps)


def follow_status(entity: Entity, before: str | None) -> list[str]:
    """Bring who holds it in line with a status just changed from `before`."""
    notes = clear_on_terminal(entity, before)
    if notes or entity.is_terminal:
        return notes
    _remember_author(entity, before)
    was, step = holder(entity), entity.type.workflow.step_of(entity.status)
    if step is None or not step.phases or HOLDER not in entity.type.fields:
        return []
    if not wants_holder(entity):
        if was is None:
            return []
        _unset_all(entity)
        return [f"released (was {was})"]
    author = _text(entity, AUTHOR) if step.holder == "author" and was is None else None
    if author:
        _assign(entity, author, _now())
    if holder(entity) is not None:
        if _state(entity).phase == "active":  # starting it is a sign of life
            _write(entity, {SEEN: _stamp(_now())})
            _remember_worker(entity, entity.status)
        return [f"assigned to {author}, its author"] if author else []
    return [f"nobody holds it — szsdlc assignee set {entity.id.text} --who <name>"]


def did_the_work(entity: Entity, who: str) -> bool:
    """Has `who` ever had it in execution? Then somebody else reviews it."""
    listed = entity.field(WORKERS) if WORKERS in entity.type.fields else None
    return who in (listed if isinstance(listed, list) else ())


def _remember_worker(entity: Entity, status: str) -> None:
    """Add the holder to those who executed it, if `status` is in such a step; finished or not."""
    step = entity.type.workflow.step_of(status)
    if step is not None and step.name in entity.type.workflow.execution and (who := holder(entity)) is not None:
        listed = entity.field(WORKERS) if WORKERS in entity.type.fields else None
        them = listed if isinstance(listed, list) else []
        if who not in them:
            _write(entity, {WORKERS: [*them, who]})


def _remember_author(entity: Entity, before: str | None) -> None:
    """Note who finished the step that `before` was in, if this move did.

    That is a move the workflow lists, to `finished` or to another step:
    forcing an item back finishes nothing, and nor does dropping it.
    """
    left, here = _state(entity, before) if before else None, _state(entity)
    if (left is None or here is None or here.abandoned or not wants_holder(entity, before)
            or (here.step == left.step and here.phase != "finished")
            or not entity.type.workflow.can_move(left.name, here.name)):
        return
    if (who := holder(entity)) is not None:
        _write(entity, {AUTHOR: who})
        _remember_worker(entity, left.name)


def clear_on_terminal(entity: Entity, before: str | None = None) -> list[str]:
    """A finished item is held by nobody; called by every status change."""
    was = holder(entity)
    if not entity.is_terminal or was is None:
        return []
    _remember_author(entity, before)
    _unset_all(entity)
    return [f"unassigned (was {was})"]


def _destination(entity: Entity, params: AssigneeSetParams, who: str) -> str | None:
    """The status this assignment puts the item in; None to leave it alone."""
    workflow, ref, here = entity.type.workflow, entity.id.text, _state(entity)
    if here is None:
        return None
    current, options = workflow.steps[here.step], _steps_after(entity)
    name = params.step
    if name is None and here.phase in ("queued", "active"):
        name = here.step
    if name is None:
        if here.phase is None and not params.queue and (not options or holder(entity) == who):
            return None  # a plain status, held as it always was
        if not options:
            raise Refused(f"{ref} is {here.name}; no step after it is an assignee's.",
                          fix=f"szsdlc show {ref}",
                          see=f"after {current.name}: {', '.join(current.to) or 'nothing'}")
        if len(options) > 1:
            raise BadInput(f"{ref} is {here.name}; which step is it for: {', '.join(options)}?",
                           fix=_again(ref, params, who, options[0]))
        name = options[0]

    step = workflow.phased(name)
    if step is None:
        raise BadInput(f"assignee set: {name!r} is not a step with phases of {entity.type.name}.",
                       fix=_again(ref, params, who, options[0]) if options else f"szsdlc show {ref}")
    if not step.assignable:
        if step.holder == "reviewers":
            from .review import way_in

            raise Refused(f"{ref}: {name} is for its reviewers, not an assignee.", fix=way_in(entity, who, name))
        raise Refused(f"{ref}: {name} is for the {step.holder}, not an assignee.", fix=f"szsdlc show {ref}")
    if params.queue and "queued" not in step.phases:
        raise BadInput(f"assignee set: {name} has no queued phase, so an item is only taken, not given.",
                       fix=f"szsdlc assignee set {ref} --who {shlex.quote(who)} --step {name}")
    phase = "active" if "active" in step.phases and not params.queue else "queued"
    return f"{name}.{phase}"


def _again(ref: str, params: AssigneeSetParams, who: str, step: str | None) -> str:
    return (f"szsdlc assignee set {ref} --who {shlex.quote(who)}" + (f" --step {step}" if step else "")
            + (" --queue" if params.queue else ""))


def _go(project: Project, entity: Entity, target: str, who: str) -> None:
    """Move to `target` under the rules `set` moves by.

    Two moves are this command's own. Within a step it goes between `queued`
    and `active` either way, because that says who has it and not how far it
    is. And the holder of an active item who goes on to another step finishes
    this one on the way, gates and all.
    """
    from .. import workflow as workflow_module

    here = _state(entity)
    if here is None or target == here.name:
        return
    if here.phase and _state(entity, target).step == here.step and here.phase != "finished":
        entity.set_status(target)
        return
    if here.phase in ("queued", "active") and holder(entity) != who:
        _not_past_others(entity, target, who)
        raise Refused(f"{entity.id.text} is {here.name}; take it there before going on to another step.",
                      fix=f"szsdlc assignee set {entity.id.text} --who <name> --step {here.step}")
    finished = f"{here.step}.finished"
    stops = [finished, target] if here.phase == "active" and finished in entity.type.workflow.states else [target]
    for stop in stops:
        workflow_module.check(entity, stop)
        _status.check_scheduled(project, entity, stop)
        before = entity.status
        workflow_module.move(entity, stop)
        _remember_author(entity, before)


def _not_past_others(entity: Entity, target: str, who: str) -> None:
    """Refuse to take it out of a step that is its reviewers' or its owner's."""
    from .review import way_back

    steps, here, ref = entity.type.workflow.steps, _state(entity), entity.id.text
    whose = steps[here.step].holder
    if steps[here.step].assignable:
        return
    if whose == "reviewers" and steps[_state(entity, target).step].holder == "author":
        raise Refused(f"{ref} is {here.name}; it goes back to its author when a reviewer asks for changes.",
                      fix=way_back(entity, who))
    raise Refused(f"{ref} is {here.name}, which is for its {whose}, not an assignee.",
                  fix=f"szsdlc {'review ' if whose == 'reviewers' else ''}show {ref}")


# ---------------------------------------------------------------------------
# Reaching the backend
# ---------------------------------------------------------------------------


def _send(project: Project, reason: str, unless_changed: Path | None = None):
    """Sync now, whatever the turn; the backend's report, or None."""
    from .. import sync as sync_module

    return sync_module.run(project, reason, unless_changed=unless_changed)


def send_move(project: Project, entity: Entity, path: Path, before: str | None) -> None:
    """Send a move that `changes_hands`; `path` is where the item was before it. Refused if it lost a race."""
    ref, after = entity.id.text, entity.status
    report = _send(project, f"{ref} {before} to {after}", path)
    if report is not None and not report.exchanged(entity.path):
        _withdraw(project, ref, report.problem)
        raise Refused(f"{ref}: {before} → {after} could not be sent, so nothing was changed: {report.problem}",
                      fix=f"szsdlc show {ref}, then rerun if it still applies")


def _take_in(project: Project, ref: str) -> Project:
    """Everyone else's latest, before deciding anything; a reloaded project.

    Sends what is unsent here too, which is how a git sync integrates. A
    failure refuses before anything is written, so a take never rests on a
    stale view of who holds what. Nothing is drawn: the command may yet be
    refused, and what it does change is drawn when that is sent.
    """
    from .. import sync as sync_module

    path = project.entity(ref).path
    report = sync_module.run(project, f"before changing who has {ref}", should_render=False)
    if report is not None and not report.exchanged(path):
        raise Refused(f"{ref}: cannot see what others have sent: {report.problem}",
                      fix=report.fix or "szsdlc sync")
    return Project(str(project.config.root))


def _withdraw(project: Project, ref: str, problem: str | None) -> None:
    """The send was refused: replace what was written here with the latest.

    `_take_in` sent everything else first, so the only unsent change the
    refresh can replace is this one.
    """
    from .. import backend as backend_module

    store = backend_module.locate(project.config.root)
    if store is not None:
        refreshed = backend_module.refresh(store)
        if not refreshed.ok:
            # Neither sent nor withdrawn: say so, rather than guess at a race.
            raise Refused(f"{ref} was not sent ({problem}), and the store "
                          f"could not be refreshed: {refreshed.problem}",
                          fix=refreshed.fix or "szsdlc refresh --force")


def _lost_the_race(project: Project, ref: str, who: str, params: AssigneeSetParams,
                   problem: str | None) -> Refused:
    """Withdraw the assignment, and say who holds the item."""
    _withdraw(project, ref, problem)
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
                   fix=_again(ref, params, who, params.step))


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


@operation("assignee", params=AssigneeParams, result=AssigneeResult, kind="query")
def assignee(params: AssigneeParams, project: Project) -> AssigneeResult:
    """Who holds an item, where, since when, and whether it has gone stale."""
    entity = project.entity(params.ref)
    _assignable(entity)
    return _result(entity, project.config.assignee_stale_after_hours)


@operation("assignee_set", params=AssigneeSetParams, result=AssigneeResult, kind="mutation")
def assignee_set(params: AssigneeSetParams, project: Project) -> AssigneeResult:
    """Take an item, or beat the heart of one you hold.

    In a workflow with phases this moves the status too, in the same write, so
    whoever loses the race for the item loses the move with it.

    Refused while someone else holds it and is still heard from; a stale
    assignment is taken over, and the journal says from whom.

    Two takers sharing a directory cannot interleave: a mutation holds the
    store's lock throughout. Across clones, the backend's send is what
    decides (`_take_in`, `_lost_the_race`).
    """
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
    status_before, target = entity.status, _destination(entity, params, who)
    if target is not None:
        _go(project, entity, target, who)
    if current != who:
        _assign(entity, who, now)
        _journal.append_journal(entity, f"assigned to {who}" + (
            f" ({entity.status})" if entity.status != status_before else "") + (
            f", taking over from {current} (no heartbeat for over {hours}h)"
            if took_over else ""))
    if params.queue:  # nobody has started: nothing is heard from them, or of where they work
        _unset_all(entity, (SEEN, *WHERE.values()))
    _write(entity, {SEEN: None if params.queue else _stamp(now),
                    **{field: getattr(params, name) for name, field in WHERE.items()}})
    if (state := _state(entity)) is not None and state.phase == "active":
        _remember_worker(entity, entity.status)
    entity.save()
    _views.redraw(project)

    report = _send(project, f"assign {ref} to {who}", entity.path)
    if report is not None and not report.exchanged(entity.path):
        raise _lost_the_race(project, ref, who, params, report.problem)
    return _result(entity, hours, current, took_over, status_before)


@operation("assignee_clear", params=AssigneeClearParams, result=AssigneeResult,
           kind="mutation")
def assignee_clear(params: AssigneeClearParams, project: Project) -> AssigneeResult:
    """Let an item go. Someone else's assignment needs `force` and a reason."""
    who = _who(params.who)
    entity = entity_for(project, params.ref, params.expect)
    _assignable(entity)
    ref = entity.id.text
    reason = " ".join((params.reason or "").split())
    if params.reason is not None and not params.force:
        raise BadInput("assignee clear: --reason explains --force, and there is no --force.",
                       fix=f'szsdlc assignee clear {ref} --who {shlex.quote(who)}')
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
                fix=f'szsdlc assignee clear {ref} --who {shlex.quote(who)} --force --reason "why"',
                see="taking over someone's item is a person's decision",
            )
        if not reason:
            raise BadInput(
                f"{ref}: clearing someone else's assignment needs a reason, so "
                f"the takeover is legible later.",
                fix=f'szsdlc assignee clear {ref} --who {shlex.quote(who)} --force --reason "why"',
            )

    _unset_all(entity)
    line = f"unassigned (was {current})"
    _journal.append_journal(entity, f"{line}, by {who}: {reason}" if current != who else line)
    entity.save()
    _views.redraw(project)

    report = _send(project, f"unassign {ref}")
    if report is not None and not report.exchanged(entity.path):
        raise Refused(f"assignee: {ref} was unassigned locally, but not sent: "
                      f"{report.problem}", fix=report.fix or "szsdlc sync")
    return _result(entity, hours, current)
