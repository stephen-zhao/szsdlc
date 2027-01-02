"""Bringing a project's files in line with its own config, after the config changed.

A project remembers the config its files last fitted, in `.szsdlc/conforms-to.yml`.
What differs from the config it has now says what was renamed, moved or taken
away; the files say where that matters. :func:`misfits` compares the three. It is
both the check before a write and the plan of `szsdlc migrate`, so that the two
cannot disagree.

Each misfit knows how to change the files, or the question that has to be
answered first. They run in the copy that :mod:`szsdlc.migrate` makes.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import datetime as dt
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from . import atomic, frontmatter, sections
from . import config as config_module
from .config import Config, EntityType, Field, Relation
from .errors import BadInput, ConfigError, Refused, SzsdlcError
from .ids import IdSpace
from .migrations import Ask, Option, Question, Unanswered
from .model import Entity, EntityStore, frontmatter_schema, load_all, relayout
from .render import YAML_BANNER
from .roadmap import Roadmap, needs_placement
from .text import one_line, slugify

FILENAME = "conforms-to.yml"

HEADER = f"""\
{YAML_BANNER}; edit config.yml.
# The config that this project's files last fitted. When config.yml changes,
# szsdlc compares the two to see what has to change with it.
"""

#: The answer that takes the thing away. No type, status or field can be called this.
DROP = "-"


# ---------------------------------------------------------------------------
# The config the files last fitted
# ---------------------------------------------------------------------------


def path_for(root: Path) -> Path:
    return root / config_module.CONFIG_DIRNAME / FILENAME


def remembered(config: Config) -> dict[str, Any] | None:
    """The project's own config as it was when its files last fitted it, or None when that is not known."""
    try:
        own = yaml.safe_load(path_for(config.root).read_bytes())
    except (OSError, yaml.YAMLError, UnicodeDecodeError):  # a merge can leave it unreadable: see `misfits`
        return None
    return own if isinstance(own, dict) else None


def remember(config: Config) -> None:
    """Note that the project's files fit `config`, if that is not what is noted."""
    if remembered(config) != config.own:
        text = HEADER + yaml.safe_dump(config.own, sort_keys=False, allow_unicode=True, width=100)
        atomic.write(path_for(config.root), text.encode("utf-8"), root=config.root)


def earlier(config: Config) -> Config | None:
    """The remembered config, in today's terms; None when it is not known or cannot be read."""
    own = remembered(config)
    if own is None:
        return None
    try:
        return config_module.from_own(own, "", config.root, config.source)
    except SzsdlcError:
        return None


def fits(config: Config) -> bool:
    """Whether every file fits the config. Quick when the config is the remembered one.

    An item edited by hand under an unchanged config is not looked for: that
    would read every item at every write, and is for `validate` to report.
    """
    return remembered(config) == config.own or next(misfits(config), None) is None


# ---------------------------------------------------------------------------
# What does not fit
# ---------------------------------------------------------------------------


@dataclass
class Changes:
    """What is known while misfits are put right: the answers, and what happened to which item."""

    answers: Mapping[str, str]
    #: The config that the files last fitted, when it is known.
    old: Config | None = None
    #: What was done to an item, by its id as it is afterwards.
    notes: dict[str, list[str]] = field(default_factory=dict)
    #: Ids that are no item's any more, since it was deleted or has a new one.
    gone: set[str] = field(default_factory=set)

    def note(self, ref: str, line: str) -> None:
        """One line of the item's journal. What it quotes may come from a file with more than one."""
        self.notes.setdefault(ref, []).append(one_line(line))


@dataclass(frozen=True)
class Misfit:
    title: str
    #: Changes the files. The questions have been answered by then.
    run: Callable[[Changes], None]
    questions: tuple[Question, ...] = ()


def misfits(config: Config) -> Iterator[Misfit]:
    """What in the project's files does not fit `config`, one thing after another.

    Each is worked out from the files as they are. After one has run, ask again.
    """
    if path_for(config.root).exists() and remembered(config) is None:
        yield _unknown()  # the next write would put this config there, and what had to change would never be known
        return
    old = earlier(config)
    store = load_all(config)
    found = False
    if old is not None:
        for misfit in _storage(config, old):
            found = True
            yield misfit
    yield from _statuses(config, old, store)
    yield from _fields(config, old, store)
    yield from _relations(config, old, store)
    yield from _roadmaps(config, old, store)
    if old is not None and not found:
        yield from _unread(config, old)


def _refuse(problem: str, fix: str) -> Callable[[Changes], None]:
    def run(changes: Changes) -> None:
        raise Refused(problem, fix=fix)
    return run


def _unknown() -> Misfit:
    path = f"{config_module.CONFIG_DIRNAME}/{FILENAME}"
    return Misfit(f"{path} cannot be read", _refuse(
        f"{path} cannot be read, so szsdlc cannot tell what changed in the config.",
        f"put {path} back from git, after a merge either side of it; "
        "or delete it, if the config has not changed"))


def _undo(key: str) -> str:
    return f"put {key} back as it was in .szsdlc/config.yml"


def _count(things: Iterable[Any], noun: str) -> str:
    number = len(list(things))
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _some(refs: Iterable[str]) -> str:
    """The first three, and a sign that there are more."""
    refs = list(refs)
    return ", ".join(refs[:3]) + (", …" if len(refs) > 3 else "")


def _only(names: Iterable[str]) -> str | None:
    """The one name there is, which is then the likely new name; None when there are several."""
    names = list(names)
    return names[0] if len(names) == 1 else None


# -- where the items are ----------------------------------------------------


def _storage(config: Config, old: Config) -> Iterator[Misfit]:
    """Items that are not read any more, or not where the config says."""
    yield from _moved_roadmaps(config, old)
    ids, now_ids = IdSpace(old), IdSpace(config)
    found = {was.name: ids.scan(was) for was in old.entity_types.values()}
    unread = [str(entity_id) for entries in found.values() for entity_id, _ in entries
              if config.type_for_prefix(entity_id.prefix) is not None and not _reads(now_ids, str(entity_id))]
    if unread:  # before anything is asked that would be for nothing
        yield _not_read(unread)
    for was in old.entity_types.values():
        entries = found[was.name]
        # The prefix is what an item's file says of its type, so a type under
        # another name with the same prefix is the same one.
        now = config.type_for_prefix(was.prefix)
        if now is not None:
            moves = _moves(old, was, config, now, entries)
            if moves:
                yield Misfit(f"{now.name}: items move to {_place(config, now)}", _mover(config.root, moves))
            elif was.layouts != now.layouts:
                yield from _laid_out(config, was, now)
        elif not entries:
            continue
        elif was.name in config.entity_types:
            key = f"entity_types.{was.name}.prefix"
            yield Misfit(f"{was.name}: another prefix", _refuse(
                f"{key} is now {config.entity_types[was.name].prefix}, and {_count(entries, 'item')} "
                f"have ids with {was.prefix}. Ids are also in commits and texts, so szsdlc does not change them.",
                _undo(key)))
        else:
            yield _type_gone(config, old, was, entries)


def _reads(ids: IdSpace, ref: str) -> bool:
    try:
        ids.parse(ref)
    except BadInput:
        return False
    return True


def _place(config: Config, now: EntityType) -> str:
    return config.dir_for(now).relative_to(config.root.resolve()).as_posix() + "/"


def _moves(old: Config, was: EntityType, config: Config, now: EntityType,
           entries: list[tuple[Any, Path]]) -> list[tuple[Path, Path]]:
    """What has to be renamed, in order, so that `config` finds where `old` has the items of a type.

    All at once, since the earlier config finds nothing any more after the
    first of them.
    """
    source, target = old.dir_for(was), config.dir_for(now)
    shared = old.section_path(was)
    moves = []
    for path in dict.fromkeys(path for _, path in entries):
        if path == shared:
            to = target / (now.section_file if now.holds_sections else was.section_file)
        else:
            to = target / path.relative_to(source)
        if to != path:
            moves.append((path, to))
        if path != shared and old.entity_filename != config.entity_filename and (path / old.entity_filename).is_file():
            moves.append((to / old.entity_filename, to / config.entity_filename))
    return moves


def _laid_out(config: Config, was: EntityType, now: EntityType) -> Iterator[Misfit]:
    reader = _reader(config, now, was)
    wrong = [entity for entity in load_all(reader, IdSpace(reader)).of_type(now.name)
             if entity.layout not in now.layouts]
    if wrong:
        yield Misfit(f"{now.name}: items are laid out as a {now.new_entry_layout}",
                     lambda changes: _lay_out(reader, now, wrong))


def _reader(config: Config, now: EntityType, was: EntityType) -> Config:
    """`config`, finding the items of `now` in whatever layout they still are."""
    loose = dataclasses.replace(now, layout="dynamic",
                                section_file=now.section_file if now.holds_sections else was.section_file)
    return dataclasses.replace(config, entity_types={now.name: loose})


def _mover(root: Path, moves: Iterable[tuple[Path, Path]]) -> Callable[[Changes], None]:
    return lambda changes: _move(root, moves)


def _move(root: Path, moves: Iterable[tuple[Path, Path]]) -> None:
    for source, target in moves:
        if target.exists():
            raise Refused(f"{source.relative_to(root)} has to move to {target.relative_to(root)}, "
                          "and something is there already.",
                          fix=f"move {target.relative_to(root)} away")
        target.parent.mkdir(parents=True, exist_ok=True)
        source.rename(target)


def _lay_out(reader: Config, now: EntityType, entities: list[Entity]) -> None:
    layout = now.new_entry_layout
    ids = IdSpace(reader)
    for entity in entities:
        carried = entity.folder_summary()
        if carried:
            raise Refused(f"{entity.id.text} carries {carried}, which a {layout} has no place for.",
                          fix=_undo(f"entity_types.{now.name}.layout"))
        _, inside = sections.split(entity.render(), lambda name: ids.section_id(entity.type, name) is not None)
        if layout == "section" and inside:
            raise Refused(f"{entity.id.text} has the heading {inside[0].name!r}, which would start another item "
                          "in a shared file.", fix=f"change that heading in {entity.id.text}")
        relayout(reader, ids, entity, layout)
    shared = reader.section_path(now.name)
    if not now.holds_sections and shared.is_file() and not shared.read_bytes().strip():
        shared.unlink()


def _unread(config: Config, old: Config) -> Iterator[Misfit]:
    """Whatever else makes an item disappear."""
    lost = sorted(read(old) - read(config))
    if lost:
        yield _not_read(lost)


def _not_read(refs: list[str]) -> Misfit:
    return Misfit("items that are not read any more", _refuse(
        f"{_count(refs, 'item')} would not be read any more: {', '.join(refs[:3])}"
        f"{', …' if len(refs) > 3 else ''}.", _undo("what was changed")))


def read(config: Config) -> set[str]:
    """The id of every item that `config` finds."""
    return {str(entity_id) for entity_id in IdSpace(config).all_entries()}


# -- a type that is gone ----------------------------------------------------


def _type_gone(config: Config, old: Config, was: EntityType, entries: list[tuple[Any, Path]]) -> Misfit:
    refs = [str(entity_id) for entity_id, _ in entries]
    ask = f"type.{was.name}"
    new = [name for name in config.entity_types if name not in old.entity_types]
    names = [*new, *(name for name in config.entity_types if name not in new)]
    try:
        both = _both(config, old, was)
    except Refused as exc:
        return Misfit(f"type {was.name} is gone", _refuse(exc.problem, exc.fix))
    # Where the new config would have them, had it the type.
    moves = _moves(old, was, both, both.entity_types[was.name], entries)
    store = load_all(old, IdSpace(old)).of_type(was.name)
    first = Question(
        ask, f"The config has no type {was.name} any more, and {_count(refs, 'item')} "
        f"({', '.join(refs[:3])}{', …' if len(refs) > 3 else ''}). What becomes of them?",
        options=(*(Option(name, f"make each a {name}, with a new id") for name in names),
                 Option(DROP, "delete them")),
        recommended=_only(new))

    def questions(answers: Mapping[str, str]) -> Iterator[Question]:
        target = config.entity_types.get(answers.get(ask, ""))
        if target is None:
            return
        for status in sorted({entity.status for entity in store if entity.status}):
            if status not in target.workflow.states:
                yield Question(f"status.{was.name}.{status}",
                               f"A {target.name} has no status {status}. Which one do those items get?",
                               options=tuple(Option(name) for name in target.workflow.states),
                               recommended=target.workflow.initial)

    def run(changes: Changes) -> None:
        answer = changes.answers[ask]
        _move(config.root, moves)
        if answer == DROP:
            there = load_all(both, IdSpace(both)).of_type(was.name)
            for entity in there:
                entity.delete()
            _refer(config, both, {entity.id.text: None for entity in there}, changes)
            _drop_empty(both, was)
            for entity in there:
                changes.note(entity.id.text, f"deleted: {entity.title}")
            return
        _convert(config, both, was, config.entity_types[answer], changes)

    return Misfit(f"type {was.name} is gone", run, _Asked((first,), questions))


class _Asked(tuple):
    """Questions, with those that only an answer to them brings up."""

    def __new__(cls, first: Iterable[Question], then: Callable[[Mapping[str, str]], Iterable[Question]]):
        made = super().__new__(cls, first)
        made.then = then
        return made


def open_questions(misfit: Misfit, ask: Ask) -> list[Question]:
    """What still has to be answered before `misfit` can run.

    Raises:
        BadInput: an answer is not one of the question's options.
    """
    unanswered = []
    for questions in (misfit.questions, _then(misfit, ask.answers)):
        try:
            ask(*questions)
        except Unanswered as exc:
            unanswered += exc.questions
    return unanswered


def _then(misfit: Misfit, answers: Mapping[str, str]) -> Iterator[Question]:
    """Made only once the first ones have been checked."""
    if isinstance(misfit.questions, _Asked):
        yield from misfit.questions.then(answers)


def _both(config: Config, old: Config, was: EntityType) -> Config:
    """`config` with a type of the earlier one added back."""
    data = copy.deepcopy(config.data)
    data["entity_types"][was.name] = copy.deepcopy(old.data["entity_types"][was.name])
    # Only worked out for views, and from a relation that may have gone with the type.
    data["entity_types"][was.name].pop("derived", None)
    # Every link is kept while converting. Where only one may stay, that is a question of its own.
    for name, relation in data["relations"].items():
        if name in old.relations and not old.relations[name].is_single:
            relation["cardinality"] = "many"
    try:
        config_module.check_semantics(data)
    except ConfigError as exc:
        raise Refused(f"the items of {was.name}, which is gone from the config, cannot be read beside the "
                      f"types there are now: {exc.problem}", fix=exc.fix) from exc
    return config_module.build(data, config.root, config.source)


def _convert(config: Config, both: Config, was: EntityType, target: EntityType, changes: Changes) -> None:
    from .ops._project import Project
    from .ops.convert import convert_entity

    renamed: dict[str, str | None] = {}
    project = Project(both)
    for ref in [entity.id.text for entity in project.store.of_type(was.name)]:
        project.forget()
        entity = project.entity(ref)
        status = changes.answers.get(f"status.{was.name}.{entity.status}", entity.status)
        keep = {name: entity.data[name] for name in target.fields if name in entity.data and name in was.fields}
        lost = {name: value for name, value in entity.data.items()
                if name not in config_module.CORE_FIELDS and name not in keep}
        links = {name: targets for name, targets in entity.relations.items()
                 if target.name not in (config.relations[name].source_types if name in config.relations else ())}
        child = convert_entity(project, entity, both.entity_types[target.name], status=status, fields=keep)
        renamed[ref] = child.id.text
        changes.note(child.id.text, f"was {ref}, a {was.name}")
        if status != entity.status:
            changes.note(child.id.text, f"status {entity.status} → {status}")
        for name, value in lost.items():
            changes.note(child.id.text, f"{name} dropped; it was {_shown(value)}")
        for name, targets in links.items():
            changes.note(child.id.text, f"{name} dropped; it was {', '.join(targets)}")
    _refer(config, both, renamed, changes, scheduled=target.schedulable)
    _unschedule([entity for entity in load_all(config) if entity.id.text in renamed.values() and entity.is_terminal],
                changes)
    _drop_empty(both, was)


def _drop_empty(both: Config, was: EntityType) -> None:
    """Remove what is left of a type's folder when nothing is in it but an empty shared file."""
    shared = both.section_path(was.name)
    if was.holds_sections and shared.is_file() and not shared.read_bytes().strip():
        shared.unlink()


def _refer(config: Config, both: Config, renamed: Mapping[str, str | None], changes: Changes, *,
           scheduled: bool = True) -> None:
    """Make links and roadmaps name the new id, or nothing where there is None.

    They may write an id in their own way, as `rcp-1`, so each is read first.
    Without `scheduled` the new ones are of a type that no roadmap takes.
    """
    changes.gone.update(renamed)
    ids = IdSpace(both)

    def named(ref: str) -> str:
        """The id as `renamed` has it, or what is written when it is none."""
        try:
            return ids.parse(ref).text
        except BadInput:
            return ref

    def new(refs: list[str]) -> list[str]:
        found = (renamed.get(named(ref), ref) for ref in refs)
        return list(dict.fromkeys(ref for ref in found if ref is not None))

    def link(match: re.Match[str]) -> str:
        ref, rest = named(match[1].strip()), match[2] or ""
        if ref not in renamed:
            return match[0]
        # What is deleted is still a word in the sentence, but no link.
        return f"[[{renamed[ref]}{rest}]]" if renamed[ref] else rest[1:] if rest.startswith("|") else match[1]

    for entity in load_all(config):
        changed = False
        for kind, targets in entity.relations.items():
            gone = [ref for ref in targets if named(ref) in renamed and renamed[named(ref)] is None]
            if any(named(ref) in renamed for ref in targets):
                _set_links(entity, kind, new(targets))
                changed = True
            if gone:
                changes.note(entity.id.text, f"{kind} to {', '.join(gone)} dropped")
        for path in filter(None, map(entity.artifact_path, entity.type.artifacts)):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", errors="surrogateescape")
                if (new_text := _LINK.sub(link, text)) != text:
                    atomic.write(path, new_text.encode("utf-8", errors="surrogateescape"), root=config.root)
        body = _LINK.sub(link, entity.body)
        if body != entity.body:
            entity.set_body(body)
            changed = True
        if changed:
            entity.save()
    for roadmap in _readable_roadmaps(config, changes.old):
        before = roadmap.render()
        for entries in (*roadmap.buckets.values(), *roadmap.unknown.values()):
            if not scheduled:
                for ref in entries:
                    if renamed.get(named(ref)):
                        changes.note(renamed[named(ref)], f"off the roadmap {roadmap.name}")
                entries[:] = [ref for ref in entries if named(ref) not in renamed]
            entries[:] = new(entries)
        if roadmap.render() != before:
            roadmap.save()


#: A wikilink, and what it is shown as or the heading it leads to.
_LINK = re.compile(r"\[\[([^\]|#]+)([|#][^\]]*)?\]\]")


# -- statuses ---------------------------------------------------------------


def _statuses(config: Config, old: Config | None, store: EntityStore) -> Iterator[Misfit]:
    """Statuses that are gone, and steps that an item's reviews name and that are not its reviewers' any more."""
    from .ops.review import reviewers

    for now in config.entity_types.values():
        was, where = _type_before(old, now), _review_steps(now)
        steps: dict[str, list[Entity]] = {}
        reviewed: dict[str, list[Entity]] = {}
        for entity in store.of_type(now.name):
            if entity.status is not None and entity.status not in now.workflow.states:
                steps.setdefault(entity.status.partition(".")[0], []).append(entity)
            for step in dict.fromkeys(r.step for r in reviewers(entity) if r.step and where and r.step not in where):
                reviewed.setdefault(step, []).append(entity)
        for step, entities in steps.items():
            yield _step_gone(now, was, step, entities, reviewed.pop(step, []))
        for step, entities in reviewed.items():
            yield _reviews_gone(now, was, step, entities)


def _review_steps(now: EntityType) -> list[str]:
    return [name for name, step in now.workflow.steps.items() if step.holder == "reviewers"]


def _type_before(old: Config | None, now: EntityType) -> EntityType | None:
    return old.type_for_prefix(now.prefix) if old is not None else None


def _step_gone(now: EntityType, was: EntityType | None, step: str, entities: list[Entity],
               reviewed: list[Entity]) -> Misfit:
    """`reviewed` are the items with reviews in that step. They may be in any status."""
    states = now.workflow.states
    phases = {entity.status.partition(".")[2] for entity in entities}
    title = f"{now.name}: status {step or '(empty)'}"
    if step in states:  # it has no phases any more
        return Misfit(f"{title} has no phases now", lambda changes: _set_status(
            entities, lambda status: step, changes))

    before = set(was.workflow.states) if was else set(states)
    whole = [name for name in now.workflow.steps if "" not in phases
             and phases <= set(now.workflow.steps[name].phases)]
    options = [*(Option(name, "keeps the phase") for name in whole), *(Option(name) for name in states)]
    new = [name for name in now.workflow.steps
           if not any(status in before for status in now.workflow.steps[name].statuses)]
    likely = _only(new) if step not in now.workflow.steps else step
    if likely and likely not in whole and likely not in states:
        held = all(entity.data.get("assignee") for entity in entities)
        entries = now.workflow.steps[likely].entries or now.workflow.steps[likely].statuses
        likely = entries[0 if held else -1]
    options.sort(key=lambda option: option.value.partition(".")[0] not in new)
    question = Question(
        f"status.{now.name}.{step or 'empty'}",
        f"The workflow of {now.name} has no {step or 'empty status'}, and {_count(entities, 'item')} "
        f"({_some(entity.id.text for entity in entities)}) "
        f"{'has' if len(entities) == 1 else 'have'} it. Which status instead?",
        options=tuple(options), recommended=likely)

    def run(changes: Changes) -> None:
        answer = changes.answers[question.id]
        _set_status(entities, lambda status: f"{answer}.{status.partition('.')[2]}" if answer in whole else answer,
                    changes)
        to = answer.partition(".")[0]
        if to in _review_steps(now):  # else there is no telling where they belong, and that is asked next
            _set_review_step(reviewed, step, to, changes)

    return Misfit(f"{title} is gone", run, (question,))


def _reviews_gone(now: EntityType, was: EntityType | None, step: str, entities: list[Entity]) -> Misfit:
    """Reviews in a step that has no items in it: an approval counts, and reviewers return, by the step's name."""
    where = _review_steps(now)
    new = [name for name in where if was is not None and name not in _review_steps(was)]
    question = Question(
        f"reviews.{now.name}.{step}",
        f"Reviewers of a {now.name} have no step {step} any more, and {_count(entities, 'item')} "
        f"({_some(entity.id.text for entity in entities)}) "
        f"{'has' if len(entities) == 1 else 'have'} reviews in it. Which step are they in now?",
        options=(*(Option(name) for name in (*new, *(name for name in where if name not in new))),
                 Option(DROP, "drop the reviews: a new commit then sends no approved item back")),
        recommended=_only(new))
    return Misfit(f"{now.name}: reviews in {step}", lambda changes: _set_review_step(
        entities, step, changes.answers[question.id], changes), (question,))


def _set_review_step(entities: list[Entity], step: str, to: str, changes: Changes) -> None:
    from .ops import review

    for entity in entities:
        them = review.reviewers(entity)
        mine = [r for r in them if r.step == step]
        review._write(entity, [dataclasses.replace(r, step=to) if r in mine else r for r in them
                               if to != DROP or r not in mine])
        entity.save()
        changes.note(entity.id.text, f"reviews in {step} → {to}" if to != DROP else
                     f"reviews in {step} dropped: {', '.join(f'{r.who} {r.verdict or r.phase}' for r in mine)}")


def _set_status(entities: list[Entity], new: Callable[[str], str], changes: Changes) -> None:
    ended = [entity for entity in entities if entity.type.workflow.is_terminal(new(entity.status))]
    _unschedule(ended, changes)
    for entity in entities:
        before, after = entity.status, new(entity.status)
        entity.set_status(after)
        entity.save()
        changes.note(entity.id.text, f"status {before} → {after}")


def _unschedule(entities: list[Entity], changes: Changes) -> None:
    """Take what is over off every roadmap, as `set` does."""
    for roadmap in _readable_roadmaps(entities[0].config, changes.old) if entities else ():
        gone = [entity.id.text for entity in entities if _take_off(roadmap, entity.id.text)]
        for ref in gone:
            changes.note(ref, f"off the roadmap {roadmap.name}")
        if gone:
            roadmap.save()


def _take_off(roadmap: Roadmap, ref: str) -> bool:
    """Off any of its horizons, also one that the config does not have any more."""
    found = False
    for entries in (*roadmap.buckets.values(), *roadmap.unknown.values()):
        while ref in entries:
            entries.remove(ref)
            found = True
    return found


# -- fields -----------------------------------------------------------------


def _fields(config: Config, old: Config | None, store: EntityStore) -> Iterator[Misfit]:
    for now in config.entity_types.values():
        entities = store.of_type(now.name)
        was = _type_before(old, now)
        unknown: dict[str, list[Entity]] = {}
        for entity in entities:
            for name in entity.data:
                if name not in config_module.CORE_FIELDS and name not in now.fields:
                    unknown.setdefault(name, []).append(entity)
        for name, having in unknown.items():
            yield _field_gone(now, was, name, having)
        for spec in now.fields.values():
            if spec.required:
                missing = [entity for entity in entities if spec.name not in entity.data]
                if missing:
                    yield _field_missing(config, now, spec, missing)
            yield from _field_values(config, now, spec, [e for e in entities if spec.name in e.data])


def _field_gone(now: EntityType, was: EntityType | None, name: str, entities: list[Entity]) -> Misfit:
    title = f"{now.name}: field {name} is gone"
    new = [other for other in now.fields if was and other not in was.fields
           and not any(other in entity.data for entity in entities)]

    def run(changes: Changes) -> None:
        to = changes.answers.get(question.id, DROP)
        for entity in entities:
            value = entity.data[name]
            entity.unset_field(name)
            if to != DROP:
                entity.set_field(to, value)
            entity.save()
            changes.note(entity.id.text, f"{name} is now {to}" if to != DROP
                         else f"{name} dropped; it was {_shown(value)}")

    question = Question(
        f"field.{now.name}.{name}",
        f"A {now.name} has no field {name}, and {_count(entities, 'item')} "
        f"{'has' if len(entities) == 1 else 'have'} a value in it, such as {_shown(entities[0].data[name])}. "
        "Where does it go?",
        options=(*(Option(other, "move it to this field") for other in new), Option(DROP, "drop the values")),
        recommended=_only(new))
    # One that the config used to have was taken away on purpose. One that it
    # never had may be a slip of the pen, so dropping it has to be agreed to.
    sure = not new and was is not None and name in was.fields
    return Misfit(title, run, () if sure else (question,))


def _field_missing(config: Config, now: EntityType, spec: Field, entities: list[Entity]) -> Misfit:
    title = f"{now.name}: field {spec.name} is required"
    question = Question(
        f"field.{now.name}.{spec.name}",
        f"Every {now.name} needs a {spec.name} ({spec.type}), and {_count(entities, 'item')} "
        f"({_some(entity.id.text for entity in entities)}) "
        f"{'has' if len(entities) == 1 else 'have'} none. Which value do they get?",
        options=tuple(Option(str(value)) for value in spec.enum or ()))

    def run(changes: Changes) -> None:
        value = spec.default if spec.default is not None else _parse(config, now, spec, changes.answers[question.id],
                                                                     question.id)
        for entity in entities:
            entity.set_field(spec.name, value)
            entity.save()
            changes.note(entity.id.text, f"{spec.name} set to {_shown(value)}")

    return Misfit(title, run, () if spec.default is not None else (question,))


def _field_values(config: Config, now: EntityType, spec: Field, entities: list[Entity]) -> Iterator[Misfit]:
    """Values that are of another type than the field, or not one of those it may have."""
    wrong: dict[str, list[Entity]] = {}
    plain = []
    for entity in entities:
        value = entity.data[spec.name]
        if _allowed(config, now, spec, value):
            continue
        if _converted(config, now, spec, value) is not None:
            plain.append(entity)
        else:
            wrong.setdefault(_shown(value), []).append(entity)

    def convert(changes: Changes) -> None:
        for entity in plain:
            value = entity.data[spec.name]
            entity.set_field(spec.name, _converted(config, now, spec, value))
            entity.save()

    if plain:
        yield Misfit(f"{now.name}: {spec.name} is written as {spec.type}", convert)
    taken: set[str] = set()
    for shown, having in wrong.items():
        name = base = slugify(shown) or "value"
        number = 2
        while name in taken:
            name, number = f"{base}-{number}", number + 1
        taken.add(name)
        yield _value_gone(config, now, spec, shown, having, f"field.{now.name}.{spec.name}.{name}")


def _value_gone(config: Config, now: EntityType, spec: Field, shown: str, entities: list[Entity],
                ask: str) -> Misfit:
    options = [Option(str(value)) for value in spec.enum or ()]
    if not spec.required:
        options.append(Option(DROP, "drop the value"))
    question = Question(
        ask, f"{shown} is no value for the field {spec.name} of a {now.name} "
        f"({'one of the options' if spec.enum else spec.type}), and {_count(entities, 'item')} "
        f"{'has' if len(entities) == 1 else 'have'} it. Which value instead?",
        options=tuple(options), free=spec.enum is None)

    def run(changes: Changes) -> None:
        answer = changes.answers[ask]
        value = None if answer == DROP and not spec.required else _parse(config, now, spec, answer, ask)
        for entity in entities:
            if value is None:
                entity.unset_field(spec.name)
            else:
                entity.set_field(spec.name, value)
            entity.save()
            changes.note(entity.id.text, f"{spec.name} {shown} → {_shown(value) if value is not None else 'none'}")

    return Misfit(f"{now.name}: {spec.name} cannot be {shown}", run, (question,))


def _allowed(config: Config, now: EntityType, spec: Field, value: Any) -> bool:
    schema = frontmatter_schema(config, now)["properties"][spec.name]
    return Draft202012Validator(schema).is_valid(frontmatter.jsonify(value))


def _converted(config: Config, now: EntityType, spec: Field, value: Any) -> Any:
    """The same value as the field's type writes it, or None when it has none."""
    if spec.type == "array" and not isinstance(value, (list, dict)) and value is not None:
        found: Any = [value]
    elif isinstance(value, (list, dict, bool)) or value is None:
        found = value[0] if isinstance(value, list) and len(value) == 1 else None
    else:
        found = _read(spec, str(value))
    return found if found is not None and _allowed(config, now, spec, found) else None


def _read(spec: Field, text: str) -> Any:
    """`text` as a value of the field's type, or None."""
    with contextlib.suppress(ValueError):
        if spec.type == "integer":
            return int(text)
        if spec.type == "number":
            return float(text)
        if spec.type == "date":
            return dt.date.fromisoformat(text)
        if spec.type == "boolean":
            return {"true": True, "false": False}.get(text.lower())
        if spec.type == "array":
            return [part.strip() for part in text.split(",") if part.strip()]
        return text
    return None


def _parse(config: Config, now: EntityType, spec: Field, text: str, ask: str) -> Any:
    value = next((value for value in spec.enum or () if str(value) == text), None)
    value = _read(spec, text) if value is None else value
    if value is None or value == "" or not _allowed(config, now, spec, value):
        raise BadInput(f"{ask}: {text!r} is no value for {spec.name}, which is of type {spec.type}.",
                       fix=f"answer {ask} with a value of type {spec.type}")
    return value


def _shown(value: Any) -> str:
    return one_line(", ".join(map(str, value)) if isinstance(value, list) else str(value))


# -- relations --------------------------------------------------------------


def _relations(config: Config, old: Config | None, store: EntityStore) -> Iterator[Misfit]:
    ids = IdSpace(config)
    gone: dict[str, list[tuple[Entity, list[str]]]] = {}
    astray: dict[tuple[str, str], list[tuple[Entity, list[str]]]] = {}
    for entity in store:
        allowed = {relation.name: relation for relation in config.relations_from(entity.type.name)}
        for kind, targets in entity.relations.items():
            relation = allowed.get(kind)
            if relation is None:
                gone.setdefault(kind, []).append((entity, targets))
                continue
            for ref in targets:
                name = _type_of(ids, ref)
                if relation.target_types and name and name not in relation.target_types:
                    astray.setdefault((kind, name), []).append((entity, [ref]))
    for kind, having in gone.items():
        known = old is not None and kind in old.relations
        yield _links_gone(config, old, f"relation {kind} is gone", f"relation.{kind}", kind, having, sure=known)
    for (kind, name), having in astray.items():
        yield _links_gone(config, old, f"relation {kind} may not lead to a {name}", f"relation.{kind}.{name}",
                          kind, having, sure=False)
    for relation in config.relations.values():
        if relation.is_single:
            yield from _one_link(relation, store)


def _type_of(ids: IdSpace, ref: str) -> str | None:
    try:
        return ids.type_of(ids.parse(ref)).name
    except SzsdlcError:
        return None  # what it names is not there, which validate reports


def _links_gone(config: Config, old: Config | None, title: str, ask: str, kind: str,
                having: list[tuple[Entity, list[str]]], *, sure: bool) -> Misfit:
    ids = IdSpace(config)
    new = [relation.name for relation in config.relations.values()
           if old is not None and relation.name not in old.relations and relation.name != kind
           and all(entity.type.name in relation.source_types
                   and all(not relation.target_types or _type_of(ids, ref) in relation.target_types
                           for ref in targets)
                   for entity, targets in having)]
    links = [ref for _, targets in having for ref in targets]
    question = Question(
        ask, f"{_count(links, 'link')} {kind} {'does' if len(links) == 1 else 'do'} not fit the config any more, "
        f"such as {having[0][0].id.text} to {having[0][1][0]}. What becomes of "
        f"{'it' if len(links) == 1 else 'them'}?",
        options=(*(Option(name, f"make each a {name}") for name in new), Option(DROP, "drop the links")),
        recommended=_only(new))

    def run(changes: Changes) -> None:
        to = changes.answers.get(ask, DROP)
        for entity, targets in having:
            _set_links(entity, kind, [ref for ref in entity.targets(kind) if ref not in targets])
            if to != DROP:
                _set_links(entity, to, list(dict.fromkeys([*entity.targets(to), *targets])))
            entity.save()
            changes.note(entity.id.text, f"{kind} to {', '.join(targets)} "
                         + (f"is now {to}" if to != DROP else "dropped"))

    return Misfit(title, run, () if sure and not new else (question,))


def _set_links(entity: Entity, kind: str, targets: list[str]) -> None:
    """All of them, also where the relation takes one: which one stays is a question of its own."""
    relation = entity.config.relations.get(kind)
    if relation is None or not relation.is_single or len(targets) < 2:
        entity.set_relation(kind, targets)
        return
    entity.doc.set("relations", {**(entity.data.get("relations") or {}), kind: targets}, flow=False)


def _one_link(relation: Relation, store: EntityStore) -> Iterator[Misfit]:
    listed = [entity for entity in store if relation.name in entity.relations
              and isinstance(entity.data["relations"][relation.name], list)]
    alone = [entity for entity in listed if len(entity.targets(relation.name)) < 2]

    def write(changes: Changes) -> None:
        for entity in alone:
            entity.set_relation(relation.name, entity.targets(relation.name))
            entity.save()

    if alone:
        yield Misfit(f"relation {relation.name} takes one item", write)
    for entity in listed:
        if entity not in alone:
            yield _which_link(relation, entity)


def _which_link(relation: Relation, entity: Entity) -> Misfit:
    targets = entity.targets(relation.name)
    question = Question(f"relation.{relation.name}.{entity.id.text}",
                        f"{relation.name} takes one item, and {entity.id.text} names {len(targets)}. "
                        "Which one stays?", options=tuple(Option(ref) for ref in targets))

    def run(changes: Changes) -> None:
        kept = changes.answers[question.id]
        entity.set_relation(relation.name, [kept])
        entity.save()
        changes.note(entity.id.text, f"{relation.name} to "
                     f"{', '.join(ref for ref in targets if ref != kept)} dropped")

    return Misfit(f"{entity.id.text}: one {relation.name}", run, (question,))


# -- roadmaps ---------------------------------------------------------------


def _moved_roadmaps(config: Config, old: Config) -> Iterator[Misfit]:
    """Each roadmap's file, when the folder they are in has another name now."""
    if old.roadmaps_dir == config.roadmaps_dir:
        return
    moves = [(path, config.roadmaps_dir / path.name) for path in map(old.roadmap_path, old.roadmaps)
             if path.is_file()]
    if moves:
        folder = config.roadmaps_dir.relative_to(config.root.resolve()).as_posix()
        yield Misfit(f"roadmaps move to {folder}/", lambda changes: _move(config.root, moves))


def _roadmaps(config: Config, old: Config | None, store: EntityStore) -> Iterator[Misfit]:
    for name in config.roadmaps:
        roadmap = Roadmap.load(config, name)
        before = old.roadmaps.get(name) if old is not None else None
        if roadmap.error:
            # validate says so. It only stands in the way when its items may have to move.
            if before and set(before.horizons) - set(roadmap.spec.horizons):
                yield _roadmap_unreadable(config, roadmap)
            continue
        new = [horizon for horizon in roadmap.spec.horizons if before and horizon not in before.horizons]
        for horizon, entries in roadmap.unknown.items():
            yield _horizon_gone(roadmap, horizon, entries, new, _needing_a_place(roadmap, entries, store))
    for gone in _roadmaps_gone(config, old):
        yield _roadmap_unreadable(config, gone) if gone.error else _roadmap_gone(config, old, gone)


def _roadmaps_gone(config: Config, old: Config | None) -> Iterator[Roadmap]:
    """The files of roadmaps that the config does not have any more."""
    for name in old.roadmaps if old is not None else ():
        if name not in config.roadmaps:
            roadmap = Roadmap.load(dataclasses.replace(config, roadmaps={name: old.roadmaps[name]}), name)
            if roadmap.path.is_file():
                yield roadmap


def _readable_roadmaps(config: Config, old: Config | None) -> Iterator[Roadmap]:
    """Every roadmap there is a file of, also one that is about to go: its items may move to another."""
    for roadmap in (*(Roadmap.load(config, name) for name in config.roadmaps), *_roadmaps_gone(config, old)):
        if not roadmap.error:
            yield roadmap


def _roadmap_unreadable(config: Config, roadmap: Roadmap) -> Misfit:
    path = roadmap.path.relative_to(config.root).as_posix()
    return Misfit(f"roadmap {roadmap.name} cannot be read", _refuse(
        f"{path} cannot be read, so its items cannot move: {roadmap.error}", f"correct {path}"))


def _needing_a_place(roadmap: Roadmap, refs: list[str], store: EntityStore) -> list[str]:
    """Those of `refs` that `validate` misses on the roadmap when they are not in any of its horizons."""
    found = []
    for entity in store:
        threshold = roadmap.spec.requires_scheduling.get(entity.type.name)
        if (entity.id.text in refs and entity.id.text not in roadmap and threshold is not None
                and not entity.is_terminal and needs_placement(entity.type.workflow, entity.status, threshold)):
            found.append(entity.id.text)
    return found


def _horizon_gone(roadmap: Roadmap, horizon: str, entries: list[str], new: list[str], needing: list[str]) -> Misfit:
    title = f"roadmap {roadmap.name}: {horizon} is gone"
    others = [*new, *(name for name in roadmap.spec.horizons if name not in new)]
    question = Question(
        f"horizon.{roadmap.name}.{horizon}",
        f"The roadmap {roadmap.name} has no {horizon} any more, and {_count(entries, 'item')} "
        f"{'is' if len(entries) == 1 else 'are'} in it. Where {'does it' if len(entries) == 1 else 'do they'} go?",
        options=(*(Option(name) for name in others),
                 Option(DROP, f"off the roadmap {roadmap.name}"
                        + (f", where validate then misses {_some(needing)}" if needing else ""))),
        recommended=_only(new))

    def run(changes: Changes) -> None:
        to = changes.answers.get(question.id, DROP)
        placed = set(roadmap.all_ids())
        refs = roadmap.unknown.pop(horizon)
        for ref in refs:
            if to == DROP:
                changes.note(ref, f"off the roadmap {roadmap.name}; it was in {horizon}")
            elif ref not in placed:
                roadmap.buckets[to].append(ref)
                changes.note(ref, f"{roadmap.name}: {horizon} → {to}")
        roadmap.save()

    return Misfit(title, run, (question,) if entries else ())


def _roadmap_gone(config: Config, old: Config, roadmap: Roadmap) -> Misfit:
    everything = {**roadmap.buckets, **roadmap.unknown}
    refs = [ref for entries in everything.values() for ref in entries]
    new = [name for name in config.roadmaps if name not in old.roadmaps]
    others = [*new, *(name for name in config.roadmaps if name not in new)]
    question = Question(
        f"roadmap.{roadmap.name}",
        f"The config has no roadmap {roadmap.name} any more, and {_count(refs, 'item')} "
        f"{'is' if len(refs) == 1 else 'are'} on it. Where {'does it' if len(refs) == 1 else 'do they'} go?",
        options=(*(Option(name, "to this roadmap, each where its horizon is") for name in others),
                 Option(DROP, "nowhere; the roadmap is deleted")),
        recommended=_only(new))

    def run(changes: Changes) -> None:
        to = changes.answers.get(question.id, DROP)
        if refs and to != DROP:
            target = Roadmap.load(config, to)
            placed = {*target.all_ids(), *(ref for entries in target.unknown.values() for ref in entries)}
            for horizon, entries in everything.items():
                moving = [ref for ref in entries if ref not in placed]
                if moving:  # a horizon it does not have is the next question
                    into = target.buckets if horizon in target.buckets else target.unknown
                    into.setdefault(horizon, []).extend(moving)
            target.save()
        for ref in refs:
            changes.note(ref, f"from the roadmap {roadmap.name} to "
                         + (to if to != DROP else "none"))
        roadmap.path.unlink()

    return Misfit(f"roadmap {roadmap.name} is gone", run, (question,) if refs else ())
