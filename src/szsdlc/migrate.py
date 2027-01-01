"""A project's format, and moving the whole project from one to another (WI-0152).

The format is `version` in the project's own config; a config without it is in
format 1. szsdlc writes one format, the newest it knows. A project in an older
one can be read, and every write is refused until `szsdlc migrate` has run; one
in a newer format is refused altogether, since its config may hold what this
version cannot understand.

A :class:`Step` leads from one format to the next, and back. Steps work on a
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
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from . import __version__, atomic, config_text
from .errors import BadInput, MigrationUnfinished, NeedsMigrating, NewerProject, Refused, SzsdlcError

if TYPE_CHECKING:  # pragma: no cover
    from .config import Config

#: What `validate` calls a project that needs migrating.
FINDING = "needs-migrating"

UPGRADE = "uv tool upgrade zhaostephen-szsdlc"


@dataclass(frozen=True)
class Question:
    """Something a step cannot decide. While one is open, nothing is applied."""

    id: str
    text: str


def _unchanged(config: dict[str, Any]) -> dict[str, Any]:
    return config


@dataclass(frozen=True)
class Step:
    """From the format before `format` to it, and back.

    `up` and `down` get the root of a copy of the project and change the files
    in it. They use none of szsdlc's operations: those follow the newest format,
    and will have moved on by the time an old step runs. They need not set the
    format number, and may return the questions they have.

    `read` is how a project still in the format before is read: it gets that
    project's own config, before the defaults are merged in, and returns it as
    this format says the same. It also pins any default this format changes.
    """

    format: int
    #: The first szsdlc that knows this format.
    szsdlc: str
    title: str
    up: Callable[[Path], Iterable[Question] | None]
    down: Callable[[Path], Iterable[Question] | None]
    read: Callable[[dict[str, Any]], dict[str, Any]] = _unchanged


#: Every step, in order: the first leads to format 2. Never changed once released.
STEPS: tuple[Step, ...] = ()


def current() -> int:
    """The format this szsdlc writes."""
    return STEPS[-1].format if STEPS else 1


def _needs(number: int) -> str | None:
    """The first szsdlc that knows format `number`; None for format 1, which all do."""
    return next((step.szsdlc for step in STEPS if step.format == number), None)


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
    return None


def check_writable(config: Config) -> None:
    """Refuse a write to a project that has to be migrated first."""
    why = needed(config)
    if why:
        raise NeedsMigrating(why, fix="szsdlc migrate")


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


@dataclass
class Plan:
    """What migrating would do. Holds the new content, so applying it decides nothing."""

    start: int
    to: int
    steps: list[StepPlan] = field(default_factory=list)
    #: The journal lines and redrawn views that come after the last step.
    after: tuple[Change, ...] = ()
    questions: list[Question] = field(default_factory=list)
    #: What `validate` would report as errors, and does not now.
    errors: list[str] = field(default_factory=list)
    before: dict[str, bytes] = field(default_factory=dict, repr=False)
    result: dict[str, bytes] = field(default_factory=dict, repr=False)

    @property
    def is_empty(self) -> bool:
        return self.start == self.to


def plan(config: Config, to: int | None = None) -> Plan:
    """Run the steps from this project's format to `to`, on a copy."""
    to = current() if to is None else to
    if not 1 <= to <= current():
        raise BadInput(f"--to {to}: szsdlc {__version__} knows formats 1 to {current()}.",
                       fix=f"szsdlc migrate --to {current()}")
    made = Plan(config.version, to)
    if made.is_empty:
        return made

    with tempfile.TemporaryDirectory(prefix="szsdlc-migrate-") as folder:
        root = Path(folder).resolve()
        _copy(config, root)
        state = made.before = _snapshot(root)
        errors_before = _errors(root)

        up = to > config.version
        for step in STEPS if up else reversed(STEPS):
            if not min(config.version, to) < step.format <= max(config.version, to):
                continue
            number = step.format if up else step.format - 1
            made.questions = list((step.up if up else step.down)(root) or ())
            if made.questions:  # what comes after it would be a guess
                return made
            _set_number(root, number)
            state, earlier = _snapshot(root), state
            made.steps.append(StepPlan(step.title, number, _changes(earlier, state)))

        try:
            _finish_copy(root, made, state)
            new = _errors(root)
        except SzsdlcError as exc:
            raise Refused(f"migrating to format {to} gives a project that cannot be read: {exc.problem}",
                          fix="szsdlc validate, then correct what it finds") from exc
        made.errors = [message for key, message in new.items() if key not in errors_before]
        made.result = _snapshot(root)
        made.after = _changes(state, made.result)
    return made


def _finish_copy(root: Path, made: Plan, state: dict[str, bytes]) -> None:
    """Journal the items that changed, and redraw the views, in the copy."""
    from . import render as render_module
    from .graph import Graph
    from .ops._journal import append_journal
    from .ops._project import Project

    project = Project(_load(root))
    changed = [root / change.path for change in _changes(made.before, state)]
    for entity in project.store:
        home = entity.home
        if home is not None and any(path.is_relative_to(home) for path in changed):
            append_journal(entity, f"Migrated from format {made.start} to {made.to}.")
    project.forget()
    render_module.render(project.config, project.store,
                         Graph(project.config, project.store, project.ids))


def _errors(root: Path) -> dict[tuple[str, str], str]:
    """The copy's validation errors, by kind and item.

    Judged in the copy both before and after: it lacks the code that lies beside
    the project, so a link to that is broken in both, and is not news.
    """
    from . import validate as validate_module
    from .graph import Graph
    from .ops._project import Project

    project = Project(_load(root))
    found = validate_module.run(project.config, project.store,
                                Graph(project.config, project.store, project.ids))
    return {(f.kind, f.ref): f"{f.ref}  {f.message}" for f in found if f.is_error and f.kind != FINDING}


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
    yield root / CONFIG_DIRNAME
    yield root / ".gitattributes"
    yield from (config.roadmaps_dir, config.views_dir, config.records_dir, config.standards_dir,
                config.templates_dir)
    yield from map(config.roadmap_path, config.roadmaps)
    yield from map(config.view_path, config.views)
    yield from map(config.record_path, config.records)
    yield from ((root / record.data).parent for record in config.records.values())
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


def _copy(config: Config, to: Path) -> None:
    root = config.root.resolve()
    for source in _own_files(config):
        if source.resolve() == root:
            continue  # a folder setting of `.`: its files are named one by one above
        for path in _files(source, root):
            target = to / path.relative_to(root)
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


def apply(config: Config, made: Plan) -> None:
    """Write what `made` holds. The caller holds the store's lock."""
    root = config.root.resolve()
    writes = [path for path, data in made.result.items() if made.before.get(path) != data]
    removes = sorted(made.before.keys() - made.result.keys())
    for path in (*writes, *removes):
        target = root / path
        atomic.check_inside(target, root)
        now = target.read_bytes() if target.is_file() else None
        if now != made.before.get(path):
            raise Refused(f"{path} changed while the migration was being worked out."
                          if path in made.before else f"{path} is in the way of a file the migration adds.",
                          fix="szsdlc migrate --apply" if path in made.before else f"move {path} away")

    pending = _pending(root)
    staged = pending.with_name(pending.name + ".new")
    shutil.rmtree(staged, ignore_errors=True)
    staged.mkdir(parents=True)
    for number, path in enumerate(writes):
        atomic.write(staged / str(number), made.result[path], root=None)
    record = {"root": str(root), "start": made.start, "to": made.to, "write": writes, "remove": removes}
    atomic.write(staged / "plan.json", json.dumps(record, indent=2).encode("utf-8"), root=None)
    shutil.rmtree(pending, ignore_errors=True)  # without a plan.json, or this would not have loaded
    os.replace(staged, pending)
    finish(root)


def finish(root: Path) -> tuple[int, int] | None:
    """Replace the project's files with a result that is waiting, and forget it.

    Returns:
        The formats it led from and to, or None when nothing was waiting.
    """
    root = root.resolve()
    pending = _pending(root)
    try:
        record = json.loads((pending / "plan.json").read_bytes())
    except FileNotFoundError:
        return None
    for number, path in enumerate(record["write"]):
        atomic.write(root / path, (pending / str(number)).read_bytes(), root=root)
    for path in record["remove"]:
        target = root / path
        atomic.check_inside(target, root)
        target.unlink(missing_ok=True)
        _remove_empty(target.parent, root)
    # In one move, so that what is left of it can never be taken for a plan.
    done = pending.with_name(pending.name + ".done")
    shutil.rmtree(done, ignore_errors=True)
    os.replace(pending, done)
    shutil.rmtree(done, ignore_errors=True)
    return record["start"], record["to"]


def _remove_empty(directory: Path, root: Path) -> None:
    """Remove the folder of a file that went, and those above it, while they are empty.

    Never one at the top: the folders a project starts with stay, empty or not.
    """
    with contextlib.suppress(OSError):
        while len(PurePosixPath(directory.relative_to(root).as_posix()).parts) > 1:
            directory.rmdir()
            directory = directory.parent
