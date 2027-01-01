"""szsdlc review: reviewers claim an item, and their verdicts move it on.

For a workflow with a step whose `holder` is `reviewers`. Several may review
one item, up to the step's `max_reviewers`, each with a heartbeat and a verdict
of their own. Whoever executed it may not. Verdicts are kept here because
agents that share one forge account cannot approve each other's work there.

The item moves once everyone who claimed it has finished: to its author's step
if anyone asked for changes, and otherwise on, given enough `approvals`. A
reviewer who has not finished and has gone quiet for `assignee_stale_after_hours`
drops out, started or not, or an item could wait for ever for one who never came
back. After the author's changes the same reviewers have it again.

A verdict covers the commit each pull request is at. szsdlc does not watch the
forge, so it is told: `review update` takes the new commits, and then whoever
had finished looks again. What keeps an approval honest is that a verdict naming
any other commit than the known ones is refused: an approval that stands always
covers `review_commits`.

Changes reach the backend at once and are race-safe as an assignment is
(`ops.assignee`), except that the losing side decides again on the latest: there
may still be a place. Other edits to the item are merged by git as text, so the
two fields of a review are one line each, side by side: then a clash conflicts.
"""

from __future__ import annotations

import datetime as dt
import re
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..config import Step
from ..errors import BadInput, Refused
from ..model import Entity
from ..text import nearest
from ..workflow import Gate
from . import _journal, _status, _views
from . import assignee as holding
from ._precondition import check, entity_for
from ._project import Project
from ._registry import operation
from ._types import Data

REVIEWS = "reviews"
COMMITS = "review_commits"
FIELDS = (REVIEWS, COMMITS)

APPROVALS = ("approve", "approve-with-comments")
CHANGES = "request-changes"
VERDICTS = (*APPROVALS, CHANGES)

#: How often to decide again after losing a race, before giving up.
ATTEMPTS = 4

_AT = re.compile(r"^(?P<pr>\S+)@(?P<sha>[0-9a-fA-F]{7,64})$")


@dataclass(frozen=True)
class ReviewParams(Data):
    ref: str


@dataclass(frozen=True)
class ReviewClaimParams(Data):
    ref: str
    who: str
    #: The step to review it in, where more than one may follow.
    step: str | None = None
    expect: str | None = None


@dataclass(frozen=True)
class ReviewVerdictParams(Data):
    ref: str
    who: str
    #: One of `VERDICTS`.
    verdict: str
    #: The commits reviewed, one `<pr>@<sha>` per pull request of the item.
    at: tuple[str, ...] = ()
    expect: str | None = None


@dataclass(frozen=True)
class ReviewUpdateParams(Data):
    ref: str
    #: What each of these pull requests is at now, as `<pr>@<sha>`.
    at: tuple[str, ...] = ()
    #: Pull requests that are no longer the item's.
    without: tuple[str, ...] = ()
    expect: str | None = None


@dataclass(frozen=True)
class ReviewLeaveParams(Data):
    ref: str
    who: str
    expect: str | None = None


@dataclass(frozen=True)
class Reviewer(Data):
    who: str
    #: `queued`, `active` or `finished`.
    phase: str
    #: The last heartbeat, UTC to the minute.
    seen: str | None = None
    #: The step they review it in: a workflow may have more than one.
    step: str | None = None
    verdict: str | None = None


@dataclass(frozen=True)
class ReviewResult(Data):
    id: str
    status: str | None
    #: Whose work it is: who last finished a step of it.
    author: str | None
    reviewers: tuple[Reviewer, ...]
    #: What an approval covers, one `<pr>@<sha>` each.
    commits: tuple[str, ...]
    approvals: int
    approvals_needed: int
    max_reviewers: int
    #: What this call did, for people to read.
    notes: tuple[str, ...] = ()
    #: The status before this call, when the call moved it.
    status_before: str | None = None


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def reviewers(entity: Entity) -> list[Reviewer]:
    """Everyone who has claimed it, in the order they did. Forgiving of a hand edit."""
    listed = entity.field(REVIEWS) if REVIEWS in entity.type.fields else None
    found = []
    for raw in listed if isinstance(listed, list) else ():
        if isinstance(raw, dict) and raw.get("who"):
            verdict = raw.get("verdict") if raw.get("verdict") in VERDICTS else None
            phase = "finished" if verdict else "active" if raw.get("phase") == "active" else "queued"
            seen, step = raw.get("seen"), raw.get("step")
            found.append(Reviewer(str(raw["who"]), phase, str(seen) if seen else None,
                                  str(step) if step else None, verdict))
    return found


def commits(entity: Entity) -> dict[str, str]:
    """Pull request → the commit it is at, as last told."""
    listed = entity.field(COMMITS) if COMMITS in entity.type.fields else None
    matches = [_AT.match(str(raw)) for raw in (listed if isinstance(listed, list) else ())]
    return {m["pr"]: m["sha"].lower() for m in matches if m}


def _is_quiet(reviewer: Reviewer, hours: int) -> bool:
    if reviewer.phase == "finished" or hours <= 0 or not reviewer.seen:
        return False
    try:
        seen = dt.datetime.fromisoformat(reviewer.seen)
    except ValueError:
        return False
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=dt.UTC)
    return holding._now() - seen > dt.timedelta(hours=hours)


def _waiting_for(entity: Entity) -> list[str]:
    hours = entity.config.assignee_stale_after_hours
    return [r.who for r in reviewers(entity) if r.phase != "finished" and not _is_quiet(r, hours)]


def _approvals(entity: Entity) -> int:
    return sum(r.verdict in APPROVALS for r in reviewers(entity))


def _here(entity: Entity) -> Step | None:
    """The reviewers' step it is in, or None."""
    step = entity.type.workflow.step_of(entity.status)
    return step if step is not None and step.holder == "reviewers" else None


def _steps(entity: Entity) -> list[Step]:
    steps = [s for s in entity.type.workflow.steps.values() if s.holder == "reviewers"]
    if not steps:
        raise BadInput(f"no step of {entity.type.name} is its reviewers', so nothing of that type can be claimed.",
                       fix=f"set holder: reviewers on a step of entity_types.{entity.type.name}.workflow.states")
    return steps


def _steps_to_claim(entity: Entity) -> list[Step]:
    """The step a claim is for: the one it is in, or those that may follow."""
    if (step := _here(entity)) is not None:
        return [step]
    workflow = entity.type.workflow
    here = workflow.step_of(entity.status)
    if here is None or holding.holder(entity) is not None or holding.wants_holder(entity):
        return []
    return [workflow.steps[name] for name in here.to if workflow.steps[name].holder == "reviewers"]


def has_to_finish(entity: Entity, who: str) -> bool:
    """Has `who` a review of it to start or to finish?"""
    return _here(entity) is not None and any(r.who == who and r.phase != "finished" for r in reviewers(entity))


def is_open_to(entity: Entity, who: str | None) -> bool:
    """Could `who`, or just anybody, claim a review of it that they are not doing yet?"""
    return bool(_open_steps(entity, who))


def _open_steps(entity: Entity, who: str | None) -> list[str]:
    """The steps such a claim could be for."""
    if who is not None and holding.did_the_work(entity, who):
        return []
    here, them, found = _here(entity), reviewers(entity), []
    if here is not None:  # the claim drops the quiet ones
        them = [r for r in them if not _is_quiet(r, entity.config.assignee_stale_after_hours)]
    for step in _steps_to_claim(entity):
        # On coming back, the places are first of all for those who had them,
        # but for whoever has executed it since: they lose theirs.
        taken = [r.who for r in them if r.step in (None, step.name) and not holding.did_the_work(entity, r.who)]
        if (here is None) if who in taken else len(taken) < step.max_reviewers:
            found.append(step.name)
    return found


def way_in(entity: Entity, who: str, step: str | None = None) -> str:
    """What `who` can run to get it reviewed, for a refusal: never a claim that would be refused too."""
    ref, here = entity.id.text, _here(entity)
    claimable = _open_steps(entity, who)
    if here is not None and who in [r.who for r in reviewers(entity)] and not holding.did_the_work(entity, who):
        claimable = [here.name]  # a heartbeat
    if claimable and step in (None, *claimable):
        which = f" --step {step or claimable[0]}" if len(_steps_to_claim(entity)) > 1 else ""
        return f"szsdlc review claim {ref} --who {shlex.quote(who)}{which}"
    if here is None and holding.did_the_work(entity, who) and holding.holder(entity) in (None, who):
        # They hand it over, unless somebody else is at work on it, and another claims it from there.
        workflow = entity.type.workflow
        left = workflow.step_of(entity.status)
        for name in [step] if step else left.to if left else ():
            if workflow.steps[name].holder == "reviewers" and workflow.can_move(entity.status, f"{name}.queued"):
                return f"szsdlc set {ref} status={name}.queued"
    return f"szsdlc review show {ref}"


def way_back(entity: Entity, who: str) -> str:
    """What sends an item in review back to its author: a reviewer asking for changes."""
    them = [r.who for r in reviewers(entity)]
    name = shlex.quote(who) if who in them else "<reviewer>"
    return (_verdict_command(entity, CHANGES, name) if them
            else f"szsdlc review claim {entity.id.text} --who {name}")


def _verdict_command(entity: Entity, verdict: str, name: str) -> str:
    named = commits(entity) or {"<pr>": "<sha>"}
    return (f"szsdlc review verdict {entity.id.text} {verdict} --who {name} "
            + " ".join(f"--at {shlex.quote(f'{pr}@{sha}')}" for pr, sha in named.items()))


def unmet_verdicts(entity: Entity, step: Step, to_author: bool) -> list[Gate]:
    """What a review still wants before the item goes on, or back to its author."""
    ref = entity.id.text
    if waiting := _waiting_for(entity):
        return [Gate(f"{', '.join(waiting)} has not finished reviewing it", f"szsdlc review show {ref}", True)]
    against = [r.who for r in reviewers(entity) if r.verdict == CHANGES]
    if to_author:
        return [] if against else [
            Gate("no reviewer has asked for changes", f"szsdlc review claim {ref} --who <name>", True)]
    if against:
        target = entity.type.workflow.after_review(step, changes=True)
        return [Gate(f"{', '.join(against)} asked for changes", f"szsdlc set {ref} status={target}", True)]
    count = _approvals(entity)
    if count < step.approvals:
        return [Gate(f"it has {count} of {step.approvals} approvals", f"szsdlc review claim {ref} --who <name>", True)]
    return []


def idle(entity: Entity) -> str | None:
    """What to run on an item in review that nobody is reviewing, or None."""
    step = _here(entity)
    if step is None or _waiting_for(entity):
        return None
    them = reviewers(entity)
    decided = (any(r.phase != "finished" or r.verdict == CHANGES for r in them)
               or _approvals(entity) >= step.approvals)
    return (f"szsdlc review update {entity.id.text}" if them and decided
            else f"szsdlc review claim {entity.id.text} --who <name>")


# ---------------------------------------------------------------------------
# Changing
# ---------------------------------------------------------------------------


def _write(entity: Entity, them: list[Reviewer] | None = None, at: dict[str, str] | None = None) -> None:
    """Write both fields together, last and one line each: see the module's docstring."""
    them = reviewers(entity) if them is None else them
    at = commits(entity) if at is None else at
    for field in FIELDS:
        entity.unset_field(field)
    if at:
        entity.doc.set(COMMITS, [f"{pr}@{sha}" for pr, sha in at.items()], flow=True)
    if them:
        entity.doc.set(REVIEWS, [{k: v for k, v in r.to_dict().items() if v is not None} for r in them], flow=True)


def _put(entity: Entity, mine: Reviewer) -> None:
    them = reviewers(entity)
    known = [r.who for r in them]
    if mine.who in known:
        them[known.index(mine.who)] = mine
    else:
        them.append(mine)
    _write(entity, them)


def _again(them: list[Reviewer]) -> list[Reviewer]:
    """Each has it to look at again, from now."""
    now = holding._stamp(holding._now())
    return [Reviewer(r.who, "queued", now, r.step) for r in them]


def follow_status(entity: Entity, before: str | None) -> list[str]:
    """An item that comes back for review goes to the same reviewers."""
    step, left = _here(entity), entity.type.workflow.step_of(before)
    if left is not None and step is not None and left.name == step.name:
        return []
    if step is None:  # whoever went quiet does not come back with it
        return _drop_quiet(entity) if left is not None and left.holder == "reviewers" else []
    past = reviewers(entity)
    them = _again([r for r in past if not holding.did_the_work(entity, r.who) and r.step in (None, step.name)])
    if past:
        _write(entity, them)
    if them:
        return [f"back to {', '.join(r.who for r in them)}"]
    return [f"open to reviewers — szsdlc review claim {entity.id.text} --who <name>"]


def _drop_quiet(entity: Entity, but: str | None = None) -> list[str]:
    """Reviewers who have gone quiet lose their place; the caller is not quiet."""
    hours = entity.config.assignee_stale_after_hours
    them = reviewers(entity)
    quiet = [r for r in them if r.who != but and _is_quiet(r, hours)]
    if not quiet:
        return []
    _write(entity, [r for r in them if r not in quiet])
    return [f"{r.who} dropped out (no heartbeat for over {hours}h)" for r in quiet]


def _settle(project: Project, entity: Entity) -> list[str]:
    """Bring the status in line with where its reviewers are."""
    from .. import workflow as workflow_module

    step, them = _here(entity), reviewers(entity)
    if step is None:
        return []
    unfinished = [r for r in them if r.phase != "finished"]
    if unfinished or not them:
        started = any(r.phase == "active" for r in unfinished)
        entity.set_status(f"{step.name}.{'active' if started else 'queued'}")
        done = len(unfinished) < len(them)
        return [f"waiting for {', '.join(r.who for r in unfinished)}"] if unfinished and done else []

    entity.set_status(f"{step.name}.active")  # the phase it is left from
    changes = any(r.verdict == CHANGES for r in them)
    if not changes and _approvals(entity) < step.approvals:
        return [f"{_approvals(entity)} of {step.approvals} approvals, open to another reviewer"]
    target = entity.type.workflow.after_review(step, changes)
    before = entity.status
    try:
        workflow_module.check(entity, target)
        _status.check_scheduled(project, entity, target)
    except Refused as refusal:
        # The verdict stands. What is in the way is not the reviewer's to fix.
        return [f"cannot go on yet: {refusal.problem} — {refusal.fix}"]
    workflow_module.move(entity, target)
    return _status.after_status_change(project, entity, before)


def _parse(ref: str, given: tuple[str, ...]) -> dict[str, str]:
    at = {}
    for text in given:
        match = _AT.match(text)
        if match is None:
            raise BadInput(f"review: {text!r} is not <pr>@<sha>, with 7 or more digits of the commit.",
                           fix=f"szsdlc review update {ref} --at owner/repo#1@<sha>")
        at[match["pr"]] = match["sha"].lower()
    return at


def _same(one: str | None, other: str) -> bool:
    """Is it the same commit, one of them perhaps shortened?"""
    return one is not None and (one.startswith(other) or other.startswith(one))


def _merge(known: dict[str, str], at: dict[str, str]) -> tuple[dict[str, str], bool]:
    """`known` with `at` taken in, and whether that brought a commit nobody knew."""
    merged, new = dict(known), False
    for pr, sha in at.items():
        if _same(known.get(pr), sha):
            merged[pr] = max(known[pr], sha, key=len)
        else:
            merged[pr], new = sha, True
    return merged, new


# ---------------------------------------------------------------------------
# Operations
# ---------------------------------------------------------------------------


def _result(entity: Entity, notes: list[str] | None = None, before: str | None = None) -> ReviewResult:
    step = _here(entity) or _reviewed_in(entity) or _steps(entity)[0]
    return ReviewResult(
        entity.id.text, entity.status, holding._text(entity, holding.AUTHOR), tuple(reviewers(entity)),
        tuple(f"{pr}@{sha}" for pr, sha in commits(entity).items()),
        _approvals(entity), step.approvals, step.max_reviewers, tuple(notes or ()),
        before if before != entity.status else None)


def _change(params: Any, project: Project, reason: str,
            decide: Callable[[Project, Entity], list[str]]) -> ReviewResult:
    """Take in the latest, `decide` on it, save and send; again if somebody was first.

    `decide` changes the entity and returns what it did, for the journal.
    """
    entity = entity_for(project, params.ref, params.expect)
    _steps(entity)
    ref = entity.id.text
    who = getattr(params, "who", None)
    for _ in range(ATTEMPTS):
        project = holding._take_in(project, ref)
        entity = project.entity(ref)
        check(entity, params.expect)
        if entity.is_terminal:
            raise Refused(f"{ref} is {entity.status}; there is nothing left to review.", fix=f"szsdlc show {ref}")
        before = entity.status
        notes = _drop_quiet(entity, but=who) if _here(entity) is not None else []
        notes += decide(project, entity)
        for note in notes:  # only now: a refusal above has changed nothing
            _journal.append_journal(entity, f"review: {note}")
        notes += _settle(project, entity)
        entity.save()
        _views.redraw(project)
        report = holding._send(project, f"{reason} {ref}", entity.path)
        if report is None or report.exchanged(entity.path):
            return _result(entity, notes, before)
        holding._withdraw(project, ref, report.problem)
    raise Refused(f"{ref}: the review could not be sent, so nothing was changed: {report.problem}",
                  fix="szsdlc sync, then rerun")


@operation("review", params=ReviewParams, result=ReviewResult, kind="query")
def review(params: ReviewParams, project: Project) -> ReviewResult:
    """Who is reviewing an item, their verdicts, and the commits they cover."""
    entity = project.entity(params.ref)
    _steps(entity)
    return _result(entity)


@operation("review_claim", params=ReviewClaimParams, result=ReviewResult, kind="mutation")
def review_claim(params: ReviewClaimParams, project: Project) -> ReviewResult:
    """Start reviewing an item, or beat the heart of a review.

    Claiming again after a verdict takes the verdict back.
    """
    who = holding._who(params.who)

    def decide(project: Project, entity: Entity) -> list[str]:
        ref = entity.id.text
        if holding.did_the_work(entity, who):
            raise Refused(f"{ref}: {who} executed it, so somebody else reviews it.",
                          fix=way_in(entity, who, params.step if params.step in entity.type.workflow.steps else None))
        step = _to_review(entity, params, who)
        if _here(entity) is None:
            _enter(project, entity, step)
        them = {r.who: r for r in reviewers(entity)}
        if who not in them and len(them) >= step.max_reviewers:
            raise Refused(f"{ref}: {', '.join(them)} already {'have' if len(them) > 1 else 'has'} it, "
                          f"and {step.name} takes {step.max_reviewers}.", fix=f"szsdlc review show {ref}")
        mine = them.get(who)
        _put(entity, Reviewer(who, "active", holding._stamp(holding._now()), step.name))
        if mine is not None and mine.phase == "active":
            return []
        return [f"{who} is reviewing it" + (f", taking back {mine.verdict}" if mine and mine.verdict else "")]

    return _change(params, project, "review", decide)


def _to_review(entity: Entity, params: ReviewClaimParams, who: str) -> Step:
    """The step a claim is for: the one it is in, or the one that follows."""
    if (step := _here(entity)) is not None:
        return step
    ref, options, held = entity.id.text, [s.name for s in _steps_to_claim(entity)], holding.holder(entity)
    if not options:
        raise Refused(f"{ref} is {entity.status}" + (f", assigned to {held}" if held else "")
                      + "; it is not up for review.", fix=f"szsdlc review show {ref}")
    if params.step is None and len(options) > 1 or params.step not in (None, *options):
        raise BadInput(f"{ref} is {entity.status}; which review is it: {', '.join(options)}?",
                       fix=f"szsdlc review claim {ref} --who {shlex.quote(who)} --step {options[0]}")
    return entity.type.workflow.steps[params.step or options[0]]


def _enter(project: Project, entity: Entity, step: Step) -> None:
    from .. import workflow as workflow_module

    before, target = entity.status, f"{step.name}.queued"
    workflow_module.check(entity, target)
    _status.check_scheduled(project, entity, target)
    workflow_module.move(entity, target)
    _status.after_status_change(project, entity, before)


@operation("review_verdict", params=ReviewVerdictParams, result=ReviewResult, kind="mutation")
def review_verdict(params: ReviewVerdictParams, project: Project) -> ReviewResult:
    """Finish a review. The last one to finish moves the item on."""
    who = holding._who(params.who)
    ref = entity_for(project, params.ref, params.expect).id.text
    if params.verdict not in VERDICTS:
        raise BadInput(f"review verdict: {params.verdict!r} is not one of {', '.join(VERDICTS)}.",
                       fix=f"szsdlc review verdict {ref} {nearest(params.verdict, VERDICTS) or VERDICTS[0]} "
                           f"--who {shlex.quote(who)} --at <pr>@<sha>")
    at = _parse(ref, params.at)

    def rerun(entity: Entity) -> str:
        return _verdict_command(entity, params.verdict, shlex.quote(who))

    def decide(project: Project, entity: Entity) -> list[str]:
        step = _here(entity)
        if step is None:
            raise Refused(f"{ref} is {entity.status}, not in review.", fix=f"szsdlc review show {ref}")
        if who not in [r.who for r in reviewers(entity)]:
            raise Refused(f"{ref}: {who} is not reviewing it.", fix=way_in(entity, who))
        known = commits(entity)
        if missing := [pr for pr in known if pr not in at] or ([] if at else ["the pull request"]):
            raise BadInput(f"{ref}: say which commit of {', '.join(missing)} the verdict covers.",
                           fix=f"rerun with every commit you reviewed: {rerun(entity)}")
        for pr, sha in at.items():
            told = f"szsdlc review update {ref} --at {shlex.quote(f'{pr}@{sha}')}"
            if known and pr not in known:
                raise Refused(f"{ref}: {pr} is not one of its pull requests.", fix=told,
                              see=f"known: {', '.join(known)}")
            if known and not _same(known[pr], sha):
                raise Refused(f"{ref}: {pr} is at {known[pr][:12]}, and the verdict covers {sha[:12]}.",
                              fix=f"review what changed since, then: {rerun(entity)}",
                              see=f"if {pr} is really at {sha[:12]}: {told}")
        _write(entity, at=_merge(known, at)[0])
        _put(entity, Reviewer(who, "finished", holding._stamp(holding._now()), step.name, params.verdict))
        covered = ", ".join(f"{pr}@{sha[:12]}" for pr, sha in at.items())
        return [f"{params.verdict} by {who} ({covered})"]

    return _change(params, project, "review", decide)


@operation("review_update", params=ReviewUpdateParams, result=ReviewResult, kind="mutation")
def review_update(params: ReviewUpdateParams, project: Project) -> ReviewResult:
    """Take in new commits and quiet reviewers, and move the item if that decides it.

    A new commit is one no verdict covers: whoever had finished looks again,
    and an item already approved comes back.
    """
    ref = entity_for(project, params.ref, params.expect).id.text
    at = _parse(ref, params.at)

    def decide(project: Project, entity: Entity) -> list[str]:
        known = commits(entity)
        for pr in params.without:
            if pr not in known:
                raise BadInput(f"{ref}: {pr!r} is not one of its pull requests.", fix=f"szsdlc review show {ref}",
                               see=f"known: {', '.join(known) or 'none'}")
        merged, new = _merge({pr: sha for pr, sha in known.items() if pr not in params.without}, at)
        if merged != known:
            _write(entity, at=merged)
        if not new:
            return []
        notes = [f"now at {', '.join(f'{pr}@{sha[:12]}' for pr, sha in at.items())}"]
        them = reviewers(entity)
        if _here(entity) is not None:
            _write(entity, [r if r.phase != "finished" else _again([r])[0] for r in them])
        elif (step := _approved_in(entity)) is not None:
            before = entity.status
            entity.set_status(f"{step.name}.queued")  # no move of the workflow's: the approval is void
            notes += _status.after_status_change(project, entity, before)
        return notes

    return _change(params, project, "review", decide)


def _reviewed_in(entity: Entity) -> Step | None:
    """The step its reviewers had it in, or None."""
    named = {r.step for r in reviewers(entity)}
    return next((step for step in _steps(entity) if step.name in named), None)


def _approved_in(entity: Entity) -> Step | None:
    """The review whose approval brought it to where it is, or None."""
    step = _reviewed_in(entity)
    approved = step is not None and entity.type.workflow.after_review(step, changes=False) == entity.status
    return step if approved else None


@operation("review_leave", params=ReviewLeaveParams, result=ReviewResult, kind="mutation")
def review_leave(params: ReviewLeaveParams, project: Project) -> ReviewResult:
    """Give up a place, or free that of someone who will not be back."""
    who = holding._who(params.who)

    def decide(project: Project, entity: Entity) -> list[str]:
        them = reviewers(entity)
        rest = [r for r in them if r.who != who]
        if len(rest) == len(them):
            return []
        if _approved_in(entity) is not None and any(r.who == who and r.verdict for r in them):
            raise Refused(f"{entity.id.text}: {who} approved it, and that is why it is {entity.status}.",
                          fix=f"szsdlc review show {entity.id.text}")
        if _here(entity) is not None and any(r.who == who and r.verdict == CHANGES for r in them):
            raise Refused(f"{entity.id.text}: {who} asked for changes, and that stands until the review ends.",
                          fix=f"if {who} no longer asks for them: "
                              f"szsdlc review claim {entity.id.text} --who {shlex.quote(who)}")
        _write(entity, rest)
        return [f"{who} left"]

    return _change(params, project, "review", decide)
