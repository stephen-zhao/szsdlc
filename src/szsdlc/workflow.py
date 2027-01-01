"""Status transitions and the gates guarding them.

A gate is checked on *entering* a status, so the requirement lives in one place
— the state being entered — rather than being restated on every transition into
it. The exception is a step with phases and no `finished` one: there is no
status that means it is done, so its gates are checked on the way out. Two
gates ship: an artifact must exist and be non-empty, and every checkbox
in the progress artifact must be ticked.

Every refusal here has to end in something the caller can run, because an agent
that gets "blocked" without a next move spends its next three calls guessing.
Where a legal alternative transition exists, that is the fix; where the fix is
writing a file, the refusal names the path.
"""

from __future__ import annotations

from dataclasses import dataclass

from .config import State, Step
from .errors import Refused
from .model import Entity


@dataclass(frozen=True)
class Transition:
    entity: str
    before: str | None
    after: str
    #: True only when `force` actually lifted a refusal. Forcing a move the
    #: workflow already allows overrides nothing, so it is not recorded.
    forced: bool = False

    def __str__(self) -> str:
        return f"{self.entity}: status {self.before} → {self.after}"


@dataclass(frozen=True)
class Gate:
    """One unmet entry condition, with the way to meet it.

    `prefer_remedy` decides what a refusal offers as its `Fix:`. Set it when
    the remedy is the *only* real answer — no legal transition creates a
    missing file — and leave it off when moving somewhere else is a genuine
    alternative. Unfinished tasks are the latter: "go back to executing" is a
    true statement about where the work belongs, whereas "results.md is
    missing, so return to running" is the same bad advice as suggesting the
    caller abandon the work, wearing a legal transition as a disguise.
    """

    reason: str
    remedy: str
    prefer_remedy: bool = False

    def __str__(self) -> str:
        return self.reason


def unmet_gates(entity: Entity, status: str) -> list[Gate]:
    """Which entry conditions of `status` this entity does not yet meet."""
    state: State | None = entity.type.workflow.states.get(status)
    return _unmet(entity, state) if state is not None else []


def gates_between(entity: Entity, status: str) -> list[Gate]:
    """What stops this entity moving to `status`: that status's own gates, and
    those of the step it would leave, where they are checked on leaving.

    Only a move the workflow lists finishes the step. Dropping the work does
    not, and nor does forcing it somewhere else, so neither has to meet them.
    """
    workflow = entity.type.workflow
    step, target = workflow.step_of(entity.status), workflow.states.get(status)
    gates = unmet_gates(entity, status)
    if (step is not None and target is not None and step.gated_on_leaving
            and target.step != step.name and not target.abandoned
            and workflow.can_move(entity.status or "", status)):
        to_author = step.holder == "reviewers" and workflow.steps[target.step].holder == "author"
        if not to_author:  # sent back, the step is not finished: what it needs may be what is missing
            gates = _unmet(entity, step) + gates
        if step.holder == "reviewers":
            from .ops.review import unmet_verdicts

            gates = unmet_verdicts(entity, step, to_author) + gates
    return gates


def _unmet(entity: Entity, required: State | Step) -> list[Gate]:
    gates: list[Gate] = []

    for artifact in required.requires_artifact:
        if entity.has_artifact(artifact):
            continue
        path = entity.artifact_path(artifact)
        if path is not None:
            remedy = f"write {path}, then rerun"
        elif entity.home is not None:
            remedy = f"replace {entity.home / artifact}, a link out of the entity, with a file, then rerun"
        elif entity.type.is_dynamic_layout:
            # It has nowhere to put one *yet*. Needing an artifact is how an
            # entry earns a directory, so the fix is to give it one, not a shrug.
            remedy = f"szsdlc layout {entity.id.text} directory, then write {artifact}"
        else:
            remedy = f"write {artifact} (this type has no directory), then rerun"
        gates.append(Gate(
            reason=f"{artifact} is missing or empty",
            remedy=remedy,
            prefer_remedy=True,
        ))

    if required.requires_tasks_complete:
        progress = entity.progress
        if progress is None:
            gates.append(Gate(
                # A misconfiguration, not a state of the work: no transition
                # anywhere fixes it, so the remedy is the only answer.
                reason=f"{entity.type.name} declares no progress artifact to check",
                remedy=f"set entity_types.{entity.type.name}.progress_artifact",
                prefer_remedy=True,
            ))
        elif not progress.total:
            # "0/0 tasks complete, no unchecked" reads as nothing left to do.
            # An artifact with no tasks is unwritten, so say that instead.
            artifact = entity.type.progress_artifact
            written = entity.has_artifact(artifact)
            gates.append(Gate(
                reason=(f"{artifact} has no tasks" if written
                        else f"{artifact} is missing"),
                remedy=f"write at least one ticked task in "
                       f"{entity.artifact_path(artifact) or artifact}, then rerun",
            ))
        elif not progress.complete:
            gates.append(Gate(
                reason=f"{progress} tasks complete, {progress.remaining} unchecked",
                remedy=f"tick the remaining boxes in "
                       f"{entity.type.progress_artifact}, then rerun",
            ))

    return gates


def _alternative(entity: Entity, blocked: str) -> str | None:
    """A legal transition from here that is not blocked — the best fix line.

    Offering the move the caller *can* make turns a refusal into a next action
    rather than a dead end. Abandoning is excluded: "your design is missing, so
    drop the work item" is worse advice than no advice at all, and a suggestion
    an agent might actually follow.
    """
    workflow = entity.type.workflow
    current = workflow.states.get(entity.status or "")
    if current is None:
        return None
    for candidate in current.to:
        state = workflow.states.get(candidate)
        if candidate == blocked or state is None or state.abandoned:
            continue
        if not gates_between(entity, candidate):
            return candidate
    return None


def suggested_next(entity: Entity) -> str:
    """A status this entity could legally move to right now.

    Every refusal that has to name *some* status uses this rather than the
    workflow's initial one. Suggesting `initial` looks reasonable and is
    usually wrong: an entity sitting at `idea` would be told to move to `idea`,
    and the fix would fail with "already idea" — turning a two-call recovery
    into a loop.
    """
    workflow = entity.type.workflow
    current = workflow.states.get(entity.status or "")
    onward = [name for name in (current.to if current else ())
              if name in workflow.states and not workflow.states[name].abandoned]
    if onward:
        return _handed_over(entity, onward)
    return current.to[0] if current and current.to else workflow.initial


def _handed_over(entity: Entity, legal: list[str]) -> str:
    """The first of `legal`, or its `queued` when work in hand goes to reviewers.

    Whoever is working on it cannot claim the review of it. They hand it over,
    and a reviewer claims it from there.
    """
    workflow = entity.type.workflow
    here, first = workflow.states.get(entity.status or ""), workflow.states[legal[0]]
    queued = f"{first.step}.queued"
    if (here is not None and here.phase == "active" and here.step != first.step
            and workflow.steps[first.step].holder == "reviewers" and queued in legal):
        return queued
    return legal[0]


def step_toward(entity: Entity, target: str) -> str | None:
    """The first hop on the shortest legal path from here to `target`.

    `idea → ready` is two transitions, so telling a caller to "set status=ready"
    produces a refusal rather than progress. Naming the next hop is the
    difference between a fix and a suggestion.
    """
    workflow = entity.type.workflow
    start = entity.status or ""
    if start not in workflow.states or target not in workflow.states:
        return None
    if start == target:
        return None

    frontier = [(start, None)]
    seen = {start}
    while frontier:
        current, first = frontier.pop(0)
        for candidate in workflow.states[current].to:
            if candidate in seen:
                continue
            hop = first or candidate
            if candidate == target:
                return hop
            seen.add(candidate)
            frontier.append((candidate, hop))
    return None


def command_for(entity: Entity, status: str) -> str:
    """What to run to move there: `set`, or taking it where nobody has it yet."""
    from .ops.assignee import lacks_holder

    ref = entity.id.text
    if not lacks_holder(entity, status):
        return f"szsdlc set {ref} status={status}"
    state = entity.type.workflow.states[status]
    if entity.type.workflow.steps[state.step].holder == "reviewers":
        return f"szsdlc review claim {ref} --who <name>"
    return (f"szsdlc assignee set {ref} --who <name> --step {state.step}"
            + (" --queue" if state.phase == "queued" else ""))


def way_on(entity: Entity, wanted: str | None = None) -> str:
    """What to run to get on from here, for a refusal that has to name a move.

    From a status the workflow does not know, as an item's is once its status
    was renamed or given phases, no move is legal: only a forced one works. It
    goes where the caller `wanted`, else into the step that kept the name.
    """
    workflow = entity.type.workflow
    if entity.status in workflow.states:
        return command_for(entity, suggested_next(entity))
    if wanted not in workflow.states:
        step = workflow.phased(wanted or "") or workflow.phased(entity.status or "")
        wanted = step.entries[0] if step else workflow.initial
    return f'szsdlc set {entity.id.text} status={wanted} --force --reason "why this move"'


def check(entity: Entity, status: str, force: bool = False) -> bool:
    """Refuse the move to `status`, or return whether `force` was needed.

    `force` lifts exactly two refusals: a target missing from the current
    state's `to`, and a current status the workflow does not declare. Both are
    statements about the *path*. Everything about the *destination* still
    holds — it must be declared, must differ from where the entity is, and its
    gates must be met — because `--force` is a person's decision about where
    the work belongs, never a way around what a state requires.
    """
    workflow = entity.type.workflow
    ref = entity.id.text

    if (step := workflow.phased(status)) is not None:
        here = workflow.states.get(entity.status or "")
        legal = [s for s in (here.to if here else ()) if s in step.statuses]
        raise Refused(
            f"{ref}: {status} is a step of {entity.type.name}, not a status.",
            fix=command_for(entity, _handed_over(entity, legal)) if legal else way_on(entity, status),
            see=f"its statuses: {', '.join(step.statuses)}",
        )

    if status not in workflow.states:
        here = workflow.states.get(entity.status or "")
        onward = f"from {here.name}: {', '.join(here.to)}; " if here and here.to else ""
        raise Refused(
            f"{ref}: {status!r} is not a status of {entity.type.name}.",
            fix=way_on(entity),
            see=f"{onward}statuses: {', '.join(workflow.states)}",
        )

    if entity.status == status:
        raise Refused(
            f"{ref}: already {status}.",
            fix=f"szsdlc show {ref}",
        )

    overridden = False
    if entity.status not in workflow.states:
        # A hand-edited status loads, but `set` will not move from one: there is
        # no transition graph to consult.
        if force:
            overridden = True
        else:
            raise Refused(
                f"{ref}: current status {entity.status!r} is not in the "
                f"{entity.type.name} workflow, so no transition from it is defined.",
                fix=way_on(entity, status),
                see=f"statuses: {', '.join(workflow.states)}",
            )
    elif not workflow.can_move(entity.status or "", status):
        if force:
            overridden = True
        else:
            legal = workflow.states[entity.status or ""].to
            raise Refused(
                f"{ref}: {entity.status} → {status} is not a legal transition.",
                fix=(command_for(entity, legal[0]) if legal
                     else f"szsdlc show {ref}"),
                see=(f"from {entity.status}: {', '.join(legal)}" if legal
                     else f"{entity.status} is terminal"),
            )

    gates = gates_between(entity, status)
    if gates:
        # Under --force the caller has already said where the work goes, so
        # "move somewhere else instead" is not a fix; only the gate's remedy is.
        alternative = (None if gates[0].prefer_remedy or overridden
                       else _alternative(entity, status))
        raise Refused(
            f"{ref}: status {entity.status} → {status} blocked, {gates[0].reason}.",
            fix=(command_for(entity, alternative) if alternative
                 else gates[0].remedy),
            see=None if len(gates) == 1 else f"also: {gates[1].reason}",
        )
    return overridden


def move(entity: Entity, status: str, force: bool = False) -> Transition:
    """Check, then write. The single path a status may change through."""
    forced = check(entity, status, force=force)
    before = entity.status
    entity.set_status(status)
    return Transition(entity=entity.id.text, before=before, after=status,
                      forced=forced)
