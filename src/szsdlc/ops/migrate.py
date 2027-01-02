"""szsdlc migrate: bring the whole project to another format, or show what that would change."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field

from .. import migrate as core
from ..errors import BadInput, MigrationUnfinished, Refused
from ..text import one_line
from ._project import Project
from ._registry import operation
from ._types import Data
from .render import RenderParams, render


@dataclass(frozen=True)
class MigrateParams(Data):
    #: Write it. Without this, nothing is written and the result is the plan.
    apply: bool = False
    #: The format to end in, older or newer. None is the one this szsdlc writes.
    to: int | None = None
    #: Question id to answer. A question that an answer brings up comes back open.
    answers: dict[str, str] = field(default_factory=dict)
    #: Who gave them. The items' journals and the commit say so. Needed to apply any.
    who: str | None = None


@dataclass(frozen=True)
class MigrateChange(Data):
    """One file: `added`, `changed`, `moved` (from `source`) or `removed`."""

    kind: str
    path: str
    source: str | None = None


@dataclass(frozen=True)
class MigrateStep(Data):
    title: str
    #: The format the project is in after this step.
    to: int
    changes: tuple[MigrateChange, ...]
    #: What it does to which item: a status set, a value dropped.
    notes: tuple[str, ...] = ()
    #: `format` for a step to another format, `config` for a change that the config asks for.
    kind: str = "format"


@dataclass(frozen=True)
class MigrateOption(Data):
    value: str
    #: What it does, where its name does not say.
    text: str


@dataclass(frozen=True)
class MigrateQuestion(Data):
    id: str
    text: str
    #: The answers there are. Without any, or when it is `free`, anything is one.
    options: tuple[MigrateOption, ...] = ()
    recommended: str | None = None
    free: bool = False


@dataclass(frozen=True)
class MigrateResult(Data):
    """The plan, and whether it was carried out."""

    start: int
    to: int
    steps: tuple[MigrateStep, ...] = ()
    #: Journal lines and redrawn views, after the last step.
    after: tuple[MigrateChange, ...] = ()
    #: What has to be answered before anything is applied.
    questions: tuple[MigrateQuestion, ...] = ()
    #: Errors `validate` would find afterwards, and does not now. They prevent applying.
    errors: tuple[str, ...] = ()
    applied: bool = False
    #: A migration that had been cut short was finished; nothing new was planned.
    resumed: bool = False
    #: Why the result could not be sent yet. It is kept locally.
    problem: str | None = None
    #: Once applied, the szsdlc that can change the project, as a requirement
    #: like `<0.5.0`. None when it is this one.
    writable_by: str | None = None
    #: What was decided and by whom, for the commit that holds this. None when
    #: nothing was, or when szsdlc made the commit and it says so.
    message: str | None = None


@operation("migrate", params=MigrateParams, result=MigrateResult, kind="mutation", loads=False)
def migrate(params: MigrateParams, where: str | None) -> MigrateResult:
    """Bring the whole project to another format, as one change; or only plan it.

    Applying first syncs, so that what others did is migrated too, and unsent
    edits are a change of their own. It loads the project by itself, because
    one whose migration was cut short does not load.
    """
    from .. import config as config_module

    who = one_line(params.who or "") or None
    if params.apply and params.answers and who is None:
        raise BadInput("migrate: who gives these answers? The history says who decided.",
                       fix="szsdlc migrate --apply --who <name>, and the answers again")
    root = config_module.root_for(where)
    try:
        core.check_finished(root)
    except MigrationUnfinished:
        if not params.apply:
            raise
        start, to, message = core.finish(root) or (0, 0, "migrate")
        return MigrateResult(start, to, applied=True, resumed=True, writable_by=core.older_szsdlc(to),
                             problem=_send(root, message), message=_for_the_commit(root, message))

    plan = core.plan(config_module.load(where), params.to, params.answers)
    if not params.apply:
        return _result(plan)
    if plan.is_empty:  # a run stopped before its last sync leaves only that to do
        _draw(where)
        return _result(plan, problem=_send(root, "after migrating"))

    _draw(where)
    problem = _send(root, "before migrating")
    if problem:
        raise Refused(f"migrate: what is not sent yet has to be sent first. {problem}", fix="szsdlc sync")
    config = config_module.load(where)  # what arrived may have changed anything
    plan = core.plan(config, params.to, params.answers, who)
    if plan.is_empty:
        return _result(plan)
    if plan.questions:
        raise Refused(f"migrate: {len(plan.questions)} to answer first: "
                      + "; ".join(one_line(f"{question.id}: {question.text}") for question in plan.questions),
                      fix=plan.command)
    if plan.errors:
        raise Refused(f"migrate: the result would have {len(plan.errors)} new "
                      f"error{'s' if len(plan.errors) != 1 else ''}, so nothing was written. {plan.errors[0]}",
                      fix=plan.command)
    core.apply(config, plan)
    return dataclasses.replace(_result(plan, applied=True, problem=_send(root, plan.message)),
                               message=_for_the_commit(root, plan.message))


def _for_the_commit(root, message: str) -> str | None:
    """The message, when it names a decision and szsdlc makes no commit that has it."""
    from .. import backend as backend_module

    backend = backend_module.locate(root)
    return message if "\n" in message and (backend is None or backend.type in ("workdir", "dir")) else None


def _draw(where: str | None) -> None:
    """Draw the views before they are sent, unless the project is in an older format."""
    project = Project(where)
    if core.needed(project.config) is None:
        render(RenderParams(), project)


def _send(root, reason: str) -> str | None:
    """Sync without drawing. Returns why something is still unsent, if it is."""
    from .. import backend as backend_module

    try:
        report = backend_module.sync_at(root, reason)
    except OSError as exc:
        return str(exc)
    if report is not None and not report.ok:
        return report.problem
    backend = backend_module.locate(root)
    return "Some changes could not be sent." if backend is not None and backend.has_unsent_changes() else None


def _result(plan, *, applied: bool = False, problem: str | None = None) -> MigrateResult:
    def changes(found):
        return tuple(MigrateChange(change.kind, change.path, change.source) for change in found)

    return MigrateResult(
        plan.start, plan.to,
        steps=tuple(MigrateStep(step.title, step.to, changes(step.changes), step.notes, step.kind)
                    for step in plan.steps),
        after=changes(plan.after),
        questions=tuple(MigrateQuestion(
            question.id, question.text,
            tuple(MigrateOption(option.value, option.text) for option in question.options),
            question.recommended, question.free or not question.options) for question in plan.questions),
        errors=tuple(plan.errors), applied=applied, problem=problem,
        writable_by=core.older_szsdlc(plan.to) if applied else None)
