"""A project's format, and moving the whole project from one to another (WI-0152).

The format is `version` in the project's own config; a config without it is in
format 1. szsdlc writes one format, the newest it knows. A project in an older
one can be read, and every write is refused until `szsdlc migrate` has run; one
in a newer format is refused altogether, since its config may hold what this
version cannot understand.

A :class:`Step` leads from one format to the next, and back; they are in
`migrations`, one module each. Steps work on a
copy of the project's files, and what then differs from the project is the
plan: shown by a preview, and written by `--apply`. So a preview cannot
promise something else than what is done, and a step that fails has changed
nothing.

**Interruption.** The finished result is first put, whole, beside the store's
lock. Only then are the project's files replaced. Until the last one is, every
load is refused, and `szsdlc migrate --apply` copies the rest. So no step ever
meets a project that is half changed.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
from collections import Counter
from collections.abc import Iterator, Mapping, Set
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

import jinja2
import jinja2.meta
import yaml

from . import __version__, atomic, config_text
from .errors import BadInput, InternalError, MigrationUnfinished, NeedsMigrating, NewerProject, Refused, SzsdlcError
from .migrations import STEPS, Ask, Question, Unanswered
from .text import one_line

if TYPE_CHECKING:  # pragma: no cover
    from .config import Config

#: What `validate` calls a project that needs migrating.
FINDING = "needs-migrating"

UPGRADE = "uv tool upgrade zhaostephen-szsdlc"


def current() -> int:
    """The format this szsdlc writes."""
    return STEPS[-1].format if STEPS else 1


def _needs(number: int) -> str | None:
    """The first szsdlc that knows format `number`; None for format 1, which all do."""
    return next((step.szsdlc for step in STEPS if step.format == number), None)


def older_szsdlc(number: int) -> str | None:
    """Which released szsdlc writes format `number`, as a requirement; None for the current one's."""
    until = _needs(number + 1)
    since = _needs(number)
    return ",".join(filter(None, (since and f">={since}", until and f"<{until}"))) if until else None


def version_line() -> str:
    """The line a new project's config starts with."""
    return config_text.version_line(current(), _needs(current()))


# ---------------------------------------------------------------------------
# What loading and writing a project ask
# ---------------------------------------------------------------------------


def readable(own: dict[str, Any], text: str) -> dict[str, Any]:
    """A project's own config as the current format says it, with its number kept.

    Raises:
        NewerProject: the project's format is newer than any this version knows.
    """
    number = own.get("version", 1)
    if isinstance(number, float) and number.is_integer():
        number = int(number)  # the schema takes `2.0` for 2, so it has to mean it here too
    if not isinstance(number, int) or isinstance(number, bool):
        return own  # the schema says what is wrong with it
    if number > current():
        wanted = config_text.needs(text)
        raise NewerProject(
            f"this project is in format {number}, which needs "
            + (f"szsdlc {wanted} or newer" if wanted else "a newer szsdlc") + f"; this is {__version__}.",
            fix=UPGRADE)
    for step in STEPS:
        if step.format > number >= 1:
            own = step.read(own)
    return {**own, "version": number}


def needed(config: Config) -> str | None:
    """Why this project has to be migrated before szsdlc writes to it, or None."""
    if config.version < current():
        return (f"this project is in format {config.version}, and szsdlc {__version__} "
                f"writes only format {current()}.")
    from . import conform

    if not conform.fits(config):
        misfit = next(conform.misfits(config))
        return f"the project's files do not fit its config any more: {misfit.title}."
    return None


def has_moved(config: Config) -> bool:
    """Whether the project was migrated, or is being, since `config` was read."""
    from .config import config_path_for

    if (_pending(config.root) / "plan.json").is_file():
        return True
    own = yaml.safe_load(config_path_for(config.root).read_bytes()) or {}
    return own.get("version", 1) != config.version


def check_writable(config: Config) -> None:
    """Refuse a write to a project that has to be migrated first."""
    why = needed(config)
    if why:
        raise NeedsMigrating(why, fix="szsdlc migrate", see=(
            "putting .szsdlc/config.yml back as it was works too" if config.version == current() else None))


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    """One file: `added`, `changed`, `moved` or `removed`."""

    kind: str
    path: str
    #: Where a moved file was.
    source: str | None = None


@dataclass(frozen=True)
class StepPlan:
    title: str
    #: The format the project is in after it.
    to: int
    changes: tuple[Change, ...]
    #: What it does to which item, where the files do not show it at a glance.
    notes: tuple[str, ...] = ()
    #: `format` for one of the steps between formats, `config` for bringing the files in line.
    kind: str = "format"


@dataclass
class Plan:
    """What migrating would do. Holds the new content, so applying it decides nothing."""

    start: int
    to: int
    #: The command that shows it. With `--apply` after it, what is applied is this plan.
    command: str = "szsdlc migrate"
    steps: list[StepPlan] = field(default_factory=list)
    #: The journal lines and redrawn views that come after the last step.
    after: tuple[Change, ...] = ()
    questions: list[Question] = field(default_factory=list)
    #: What `validate` would report as errors, and does not now.
    errors: list[str] = field(default_factory=list)
    #: What was done to which item, for its journal.
    notes: dict[str, list[str]] = field(default_factory=dict)
    #: Who gave the answers, for the journals and the history.
    who: str | None = None
    #: Every question, with its answer.
    answered: dict[str, str] = field(default_factory=dict)
    #: What the steps between formats asked, with the answers.
    decided: dict[str, str] = field(default_factory=dict)
    #: The items that an answer about the config was for.
    chosen: set[str] = field(default_factory=set)
    before: dict[str, bytes] = field(default_factory=dict, repr=False)
    result: dict[str, bytes] = field(default_factory=dict, repr=False)

    @property
    def is_empty(self) -> bool:
        return self.start == self.to and not self.steps and not self.questions

    @property
    def message(self) -> str:
        """For the history, where it is the one place that names every decision.

        An item that an answer deletes has no journal any more, and not every
        type has one.
        """
        subject = f"migrate to format {self.to}" if self.to != self.start else "migrate after a change of the config"
        if not self.answered:
            return subject
        return "\n".join([subject, "", f"Decided by {one_line(self.who or 'nobody named')}:",
                          *(one_line(f"- {id_} = {answer}") for id_, answer in self.answered.items())])


def plan(config: Config, to: int | None = None, answers: Mapping[str, str] | None = None,
         who: str | None = None) -> Plan:
    """Run the steps from this project's format to `to`, on a copy, and bring it in line with its config.

    That needs today's format, the one this szsdlc knows: it comes after the
    last step up, and before the first step down.
    """
    from . import conform

    command = "szsdlc migrate" + ("" if to is None else f" --to {to}")
    to = current() if to is None else to
    if not 1 <= to <= current():
        raise BadInput(f"--to {to}: szsdlc {__version__} knows formats 1 to {current()}.",
                       fix=f"szsdlc migrate --to {current()}")
    made = Plan(config.version, to, command, who=who)
    answers = answers or {}
    ask = Ask(answers)
    if made.is_empty and next(conform.misfits(config), None) is None:
        _check_asked(made, answers, set())
        return made

    with tempfile.TemporaryDirectory(prefix="szsdlc-migrate-") as folder:
        root = Path(folder).resolve()
        _copy(config, root)
        state = made.before = _snapshot(root)
        errors_before = _errors(root)

        up = to > config.version
        in_line = conform.remembered(config) == config.own
        if config.version == current():
            state = _bring_in_line(root, made, state, ask)
            if made.questions:
                return made
            in_line = True
        for step in STEPS if up else reversed(STEPS):
            if not min(config.version, to) < step.format <= max(config.version, to):
                continue
            number = step.format if up else step.format - 1
            asked = set(ask.asked)
            try:
                (step.up if up else step.down)(root, ask)
            except Unanswered as exc:  # what comes after it would be a guess
                made.questions = exc.questions
                return made
            decided = {id_: answer for id_, answer in ask.asked.items() if id_ not in asked}
            made.decided.update(decided)
            _set_number(root, number)
            state, earlier = _snapshot(root), state
            made.steps.append(StepPlan(step.title, number, _changes(earlier, state),
                                       tuple(f"{id_} = {answer}" for id_, answer in decided.items())))

        if up and to == current():
            try:
                _load(root)
            except SzsdlcError as exc:
                raise _unreadable(to, exc) from exc
            state = _bring_in_line(root, made, state, ask)
            if made.questions:
                return made
            in_line = True
        _check_asked(made, answers, ask.asked.keys())
        # Another answer can make an earlier question pointless, and then it has none.
        made.answered = {id_: answers[id_] for id_ in ask.asked if id_ in answers}
        try:
            if in_line:
                conform.remember(_load(root))
            _finish_copy(root, made, state)
            new = _errors(root)
        except SzsdlcError as exc:
            raise _unreadable(to, exc) from exc
        made.errors = [message for key, messages in new.items()
                       if len(messages) > len(errors_before.get(key, ()))
                       for message in messages if message not in errors_before.get(key, ())]
        made.result = _snapshot(root)
        made.after = _changes(state, made.result)
    return made


def _unreadable(to: int, exc: SzsdlcError) -> Refused:
    return Refused(f"migrating to format {to} gives a project that cannot be read: {exc.problem}",
                   fix="szsdlc validate, then correct what it finds")


def _bring_in_line(root: Path, made: Plan, state: dict[str, bytes], ask: Ask) -> dict[str, bytes]:
    """Put right, in the copy, what does not fit the config. Questions without an answer end up in `made`.

    One thing at a time, and then it looks again: what is changed can be what
    the next thing is about, and can bring up a question of its own.
    """
    from . import conform

    config = _load(root)
    had, gone = conform.read(conform.earlier(config) or config), set()
    while True:
        open_questions: dict[str, Question] = {}
        for misfit in conform.misfits(_load(root)):
            wanted = conform.open_questions(misfit, ask)
            if not wanted:
                break
            open_questions.update((question.id, question) for question in wanted)
        else:
            made.questions = list(open_questions.values())
            if not made.questions:
                lost = sorted(had - gone - conform.read(_load(root)))
                if lost:
                    raise InternalError(f"after the changes {', '.join(lost)} would not be read any more")
            return state
        changes = conform.Changes(ask.answers, conform.earlier(_load(root)))
        try:
            misfit.run(changes)
        except SzsdlcError as exc:  # says where in the project, not where in the copy
            exc.problem = exc.problem.replace(f"{root}{os.sep}", "")
            exc.fix = exc.fix.replace(f"{root}{os.sep}", "") if exc.fix else None
            raise
        state, earlier = _snapshot(root), state
        if state == earlier:
            raise InternalError(f"bringing the project in line did nothing about: {misfit.title}")
        notes = tuple(f"{ref}: {line}" for ref, lines in changes.notes.items() for line in lines)
        gone |= changes.gone
        made.steps.append(StepPlan(misfit.title, current(), _changes(earlier, state), notes, "config"))
        for ref, lines in changes.notes.items():
            made.notes.setdefault(ref, []).extend(lines)
        if misfit.questions:
            made.chosen.update(changes.notes)


def _check_asked(made: Plan, answers: Mapping[str, str], asked: Set[str]) -> None:
    unknown = sorted(answers.keys() - asked)
    if unknown:
        raise BadInput(f"migrate: {unknown[0]} is not a question of this migration.", fix=made.command)


def _finish_copy(root: Path, made: Plan, state: dict[str, bytes]) -> None:
    """Journal the items that changed, and redraw the views, in the copy."""
    from . import render as render_module
    from .graph import Graph
    from .ops._journal import append_journal
    from .ops._project import Project

    project = Project(_load(root))
    by = f", decided by {made.who}" if made.who else ""
    changed = [root / change.path for change in _changes(made.before, state)]
    for entity in project.store:
        home = entity.home
        if made.start != made.to and home is not None and any(path.is_relative_to(home) for path in changed):
            decided = "; ".join(one_line(f"{id_} = {answer}") for id_, answer in made.decided.items())
            append_journal(entity, f"Migrated from format {made.start} to {made.to}"
                           + (f", with {decided}{by}." if decided else "."))
        if entity.id.text in made.notes:
            append_journal(entity, f"After a change of the config: {'; '.join(made.notes[entity.id.text])}"
                           f"{by if entity.id.text in made.chosen else ''}.")
    project.forget()
    render_module.render(project.config, project.store,
                         Graph(project.config, project.store, project.ids))


def _errors(root: Path) -> dict[tuple[str, str], list[str]]:
    """The copy's validation errors, by kind and item.

    Compared by how many there are of each: a message can name a path, and so
    read differently afterwards although the error is the old one.

    Judged in the copy both before and after: it lacks the code that lies beside
    the project, so a link to that is broken in both, and is not news.
    """
    from . import validate as validate_module
    from .graph import Graph
    from .ops._project import Project

    project = Project(_load(root))
    found = validate_module.run(project.config, project.store,
                                Graph(project.config, project.store, project.ids))
    errors: dict[tuple[str, str], list[str]] = {}
    for finding in found:
        if finding.is_error and finding.kind != FINDING:
            errors.setdefault((finding.kind, finding.ref), []).append(f"{finding.ref}  {finding.message}")
    return errors


def _load(root: Path) -> Config:
    from . import config as config_module

    return config_module.load_root(root)


def _set_number(root: Path, number: int) -> None:
    from .config import config_path_for

    path = config_path_for(root)
    text = path.read_bytes().decode("utf-8")
    atomic.write(path, config_text.set_version(text, number, _needs(number)).encode("utf-8"), root=root)


# ---------------------------------------------------------------------------
# The copy
# ---------------------------------------------------------------------------


def _own_files(config: Config) -> Iterator[Path]:
    """The files and folders that are the project's, not the code it may lie beside."""
    from .config import CONFIG_DIRNAME
    from .ids import IdSpace

    root = config.root.resolve()  # as every path the config gives is
    records = config.records.values()
    yield root / CONFIG_DIRNAME
    yield root / ".gitattributes"
    yield from (config.roadmaps_dir, config.views_dir, config.records_dir, config.standards_dir,
                config.templates_dir)
    yield from map(config.roadmap_path, config.roadmaps)
    yield from map(config.view_path, config.views)
    yield from map(config.record_path, config.records)
    yield from (root / record.data for record in records)
    yield from (Path(os.path.normpath(root / record.schema)) for record in records
                if record.schema and not Path(record.schema).is_absolute())
    if config.templates_dir == root:
        yield from _templates(config)
    ids = None
    for entity_type in config.entity_types.values():
        directory = config.dir_for(entity_type)
        if not root.is_relative_to(directory):
            yield directory
            continue
        # A type kept at the root itself: only what is named as its items are.
        yield config.section_path(entity_type)
        ids = ids or IdSpace(config)
        yield from (path for _, path in ids.scan(entity_type) if path.parent == directory)


def _templates(config: Config) -> Iterator[Path]:
    """The project's own templates when they lie at its root: those that are drawn, and what they include.

    Raises:
        Refused: one of them works out the name of another while it is drawn,
            so which files are templates cannot be told.
    """
    names = [spec.template for spec in (*config.views.values(), *config.records.values())]
    environment = jinja2.Environment(loader=jinja2.ChoiceLoader([
        jinja2.FileSystemLoader(config.templates_dir), jinja2.PackageLoader("szsdlc")]))
    seen = set()
    while names:
        name = names.pop()
        if name in seen:
            continue
        seen.add(name)
        yield config.templates_dir / name
        try:
            source, _, _ = environment.loader.get_source(environment, name)
            named = list(jinja2.meta.find_referenced_templates(environment.parse(source)))
        except (jinja2.TemplateError, UnicodeDecodeError):
            continue  # drawing it says what is wrong
        if None in named:
            raise Refused(f"template {name} works out the name of another one while it is drawn. Beside everything "
                          "else at the project's root, that one cannot be told from the code.",
                          fix="move the templates to a folder of their own, and name it in paths.templates")
        names += named


def _linked_folder(config: Config) -> Path | None:
    """A folder the config names that is, or lies in, a link within the project.

    The paths the config gives have links followed, so the copy would have the
    files where the link leads, and nothing where the config says they are.
    """
    root, paths = config.root.resolve(), config.data["paths"]
    named = [paths[key] for key in ("roadmaps", "views", "records", "standards", "templates")]
    named += [Path(paths["entities"]) / entity_type.dir for entity_type in config.entity_types.values()]
    return next((link for name in named if (link := _link_on(root, root / name)) is not None), None)


def _link_on(root: Path, path: Path) -> Path | None:
    """The first link on the way from `root` down to `path`, or `path` itself when it is one."""
    return next((part for part in (*reversed(path.parents), path)
                 if part != root and part.is_relative_to(root) and atomic.is_link(part)), None)


def _project_files(config: Config) -> dict[str, Path]:
    """Every file of the project, by its path in it.

    Raises:
        Refused: one of its folders is a link, or something of it is outside.
            Left out, its items would stay in the old format without a word.
    """
    from . import conform

    root = config.root.resolve()
    link = _linked_folder(config)
    if link is not None:
        raise Refused(f"{link} is a link to {os.path.realpath(link)}, so it cannot be migrated with the project.",
                      fix=f"replace {link} with the folder itself")
    # Items of a type that is gone, or whose folder has another name now, are
    # where the earlier config says.
    old = conform.earlier(config)
    found = {}
    for source in (*_own_files(config), *(_own_files(old) if old is not None else ())):
        if source.resolve() == root:
            continue  # a folder setting of `.`: its files are named one by one above
        if source.name != ".gitattributes" and atomic.is_outside(source, root):
            raise Refused(f"{os.path.realpath(source)} is out of the project, so it cannot be migrated with it.",
                          fix=f"move it into the project, {root}, and name it there in .szsdlc/config.yml")
        found.update((path.relative_to(root).as_posix(), path) for path in _files(source, root))
    return found


def _copy(config: Config, to: Path) -> None:
    for name, path in _project_files(config).items():
        target = to / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def _files(path: Path, root: Path) -> Iterator[Path]:
    """Every file at or below `path`. Links that szsdlc would not write through are left out."""
    if atomic.is_link(path):
        target = Path(os.path.realpath(path))
        if atomic.is_outside(path, root) or path.is_relative_to(target):
            return
    if path.is_dir():
        if path.name != ".git":
            for child in sorted(path.iterdir()):
                yield from _files(child, root)
    elif path.is_file() and not atomic.is_temporary(path):
        yield path


def _snapshot(root: Path) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in _files(root, root)}


def _changes(before: dict[str, bytes], after: dict[str, bytes]) -> tuple[Change, ...]:
    """What differs, by path. A file gone from one place and new in another, the same, moved."""
    gone = Counter(before[path] for path in before.keys() - after.keys())
    sources: dict[bytes, str] = {before[path]: path for path in before.keys() - after.keys()
                                 if gone[before[path]] == 1}
    found, moved = [], set()
    for path in sorted(after.keys() - before.keys()):
        source = sources.pop(after[path], None)
        if source is not None:
            moved.add(source)
        found.append(Change("moved", path, source) if source else Change("added", path))
    found += [Change("removed", path) for path in before.keys() - after.keys() - moved]
    found += [Change("changed", path) for path in before.keys() & after.keys() if before[path] != after[path]]
    return tuple(sorted(found, key=lambda change: change.path))


# ---------------------------------------------------------------------------
# Applying it
# ---------------------------------------------------------------------------


def _pending(root: Path) -> Path:
    from . import backend

    name = hashlib.sha256(str(root.resolve()).encode("utf-8")).hexdigest()[:16]
    return backend.home() / "migrations" / name


def check_finished(root: Path) -> None:
    """Refuse a project whose migration was cut short, or is being written right now."""
    if (_pending(root) / "plan.json").is_file():
        raise MigrationUnfinished("a migration of this project has started and is not finished.",
                                  fix="szsdlc migrate --apply")


def check_forgotten(root: Path) -> None:
    """Refuse a new project where an unfinished migration of an earlier one would be finished into it."""
    pending = _pending(root)
    if (pending / "plan.json").is_file():
        raise MigrationUnfinished(
            f"a migration of the project that was at {root} is not finished. {pending} holds its result.",
            fix=f"delete {pending} to give it up, then szsdlc init")


def apply(config: Config, made: Plan) -> None:
    """Write what `made` holds. The caller holds the store's lock.

    Raises:
        Refused: the project is not as it was planned on, or something is where
            a new file goes. Nothing is written then.
    """
    root = config.root.resolve()
    writes = [path for path, data in made.result.items() if made.before.get(path) != data]
    removes, links = _removals(root, made)
    for path in (*writes, *removes):
        atomic.check_inside(root / path, root)
    now = {path: source.read_bytes() for path, source in _project_files(config).items()}
    for path in sorted(now.keys() | made.before.keys()):
        if now.get(path) != made.before.get(path):
            raise Refused(f"{path} changed while the migration was being worked out.",
                          fix=f"{made.command} --apply")
    old = {path: _digest(made.before[path]) for path in (*writes, *removes) if path in made.before}
    for path in writes:
        found = _in_the_way(root, path, {old.get(path)}, {*removes, *links})
        if found:
            raise Refused(f"{found} is in the way of a file the migration adds.", fix=f"move {found} away")

    pending = _pending(root)
    staged = pending.with_name(pending.name + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    for number, path in enumerate(writes):
        atomic.write(staged / str(number), made.result[path], root=None)
    record = {"root": str(root), "start": made.start, "to": made.to, "write": writes, "remove": removes,
              "unlink": links, "old": old, "message": made.message}
    atomic.write(staged / "plan.json", json.dumps(record, indent=2).encode("utf-8"), root=None)
    shutil.rmtree(pending, ignore_errors=True)  # without a plan.json, or this would not have loaded
    os.replace(staged, pending)
    finish(root)


def _removals(root: Path, made: Plan) -> tuple[list[str], list[str]]:
    """The files to remove, and the links to remove in place of what is seen through them.

    A file below a link is somebody else's as well: removing it there would
    delete it where it really is. So only the link goes, once nothing of the
    result is at or below it.
    """
    kept = {str(part) for path in made.result for part in (PurePosixPath(path), *PurePosixPath(path).parents)}
    files, links = [], set()
    for path in sorted(made.before.keys() - made.result.keys()):
        link = _link_on(root, root / path)
        if link is None:
            files.append(path)
        elif (name := link.relative_to(root).as_posix()) not in kept:
            links.add(name)
    return files, sorted(links)


def finish(root: Path) -> tuple[int, int, str] | None:
    """Replace the project's files with a result that is waiting, and forget it.

    Returns:
        The formats it led from and to, and its message for the history; or
        None when nothing was waiting.

    Raises:
        Refused: a file is neither what the migration started from nor what it
            writes, so somebody edited it since. It is not written over.
    """
    root = root.resolve()
    pending = _pending(root)
    try:
        record = json.loads((pending / "plan.json").read_bytes())
    except FileNotFoundError:
        return None
    old, removes, links = record["old"], record["remove"], record["unlink"]
    going = {*removes, *links}
    results = [(path, pending / str(number)) for number, path in enumerate(record["write"])]

    def check_write(path: str, data: bytes) -> None:
        _check_unedited(_in_the_way(root, path, {old.get(path), _digest(data)}, going))

    def check_remove(path: str) -> None:
        target = root / path
        atomic.check_inside(target, root)
        _check_unedited(path if target.is_file() and _digest(target.read_bytes()) != old[path] else None)

    for path, result in results:
        check_write(path, result.read_bytes())
    for path in removes:
        check_remove(path)
    for name in links:
        link = root / name
        atomic.check_inside(link.parent, root)
        if atomic.is_link(link):
            link.unlink()
            _remove_empty(link.parent, root)
    # Removed first: a file may give way to a folder of its name, or a folder to a file.
    for path in removes:
        check_remove(path)
        target = root / path
        if target.is_file():
            target.unlink()
            _remove_empty(target.parent, root)
    for path, result in results:
        data = result.read_bytes()
        check_write(path, data)
        _remove_folders(root / path)
        atomic.write(root / path, data, root=root)
    # In one move, so that what is left of it can never be taken for a plan.
    done = pending.with_name(pending.name + ".done")
    shutil.rmtree(done, ignore_errors=True)
    os.replace(pending, done)
    shutil.rmtree(done, ignore_errors=True)
    return record["start"], record["to"], record.get("message") or f"migrate to format {record['to']}"


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _check_unedited(path: str | None) -> None:
    if path is not None:
        raise Refused(f"{path} changed after the migration was cut short, and finishing it would lose that.",
                      fix=f"move {path} away, then szsdlc migrate --apply")


def _in_the_way(root: Path, path: str, expected: set[str | None], going: set[str]) -> str | None:
    """What stands where the file `path` is to be written, unless it is `expected` or will be removed."""
    target = root / path
    for parent in target.parents:
        if parent == root:
            break
        if os.path.lexists(parent) and not parent.is_dir():
            name = parent.relative_to(root).as_posix()
            return None if name in going else name
    if target.is_dir() and not atomic.is_link(target):
        inside = (found.relative_to(root).as_posix() for found in target.rglob("*")
                  if atomic.is_link(found) or not found.is_dir())
        return next((name for name in inside if name not in going), None)
    if not os.path.lexists(target):
        return None
    return None if target.is_file() and _digest(target.read_bytes()) in expected else path


def _remove_folders(path: Path) -> None:
    """Remove `path` if it is a folder with nothing but folders in it."""
    if path.is_dir() and not atomic.is_link(path):
        for child in path.iterdir():
            _remove_folders(child)
        path.rmdir()


def _remove_empty(directory: Path, root: Path) -> None:
    """Remove the folder of a file that went, and those above it, while they are empty.

    Never one at the top: the folders a project starts with stay, empty or not.
    """
    with contextlib.suppress(OSError):
        while len(PurePosixPath(directory.relative_to(root).as_posix()).parts) > 1:
            directory.rmdir()
            directory = directory.parent
