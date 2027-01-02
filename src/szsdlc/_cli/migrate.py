"""szsdlc migrate: show what bringing the project to another format changes; `--apply` does it."""

from __future__ import annotations

import argparse
import dataclasses
import shlex
import sys
from pathlib import Path

import yaml

from .. import backend
from ..errors import BadInput, Refused
from ..ops import migrate
from ..text import one_line
from .assignee import acting_as
from ._output import bound_note, emit_json, out
from ._parser import DEFAULT_LIMIT


def add_parser(subparsers) -> None:
    migrate = subparsers.add_parser("migrate", prog="szsdlc migrate")
    migrate.add_argument("--apply", action="store_true", help="make the changes, as one change")
    migrate.add_argument("--to", type=int, default=None, metavar="FORMAT",
                         help="another format than the newest, to go back to")
    migrate.add_argument("--answer", action="append", default=[], metavar="ID=VALUE",
                         help="answer one of the open questions; repeat it for more")
    migrate.add_argument("--answers", default=None, metavar="FILE",
                         help="a YAML or JSON file with a value for each question id; - is stdin")
    migrate.add_argument("--who", default=None, help="who gives the answers")
    migrate.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    migrate.add_argument("--json", action="store_true", dest="as_json")
    migrate.set_defaults(run=run, op="migrate", to_params=to_params)


def to_params(args: argparse.Namespace) -> migrate.MigrateParams:
    answers = {**_from_file(args.answers), **_from_flags(args.answer)}
    return migrate.MigrateParams(apply=args.apply, to=args.to, answers=answers,
                                 who=_who(args) if args.apply and answers else None)


def run(args: argparse.Namespace) -> int:
    params = to_params(args)
    result = _apply_asking(args, params) if _can_ask(args) else migrate.migrate(params, args.project)
    if args.as_json:
        emit_json(result.to_dict())
    elif result.applied:
        out((f"migrated from format {result.start} to {result.to}" if result.start != result.to
             else "migrated: the project's files fit its config again")
            + (", finishing what had been cut short" if result.resumed else ""))
        if result.writable_by:
            out(f"This szsdlc can only read it now. One that can change it: "
                f"uv tool install 'zhaostephen-szsdlc{result.writable_by}'")
        if result.message:
            out("For the message of your commit, as not every item has a journal:")
            for line in filter(None, result.message.splitlines()):
                out(f"  {line}")
    elif result.start == result.to and not result.steps and not result.questions:
        out(f"nothing to migrate: the project is in format {result.to}")
    else:
        _show(result, args)
    if result.problem:
        print(f"szsdlc migrate: not sent yet, and kept locally: {result.problem}\nFix: szsdlc sync",
              file=sys.stderr)
    return 0


# -- answers ----------------------------------------------------------------


def _from_flags(given: list[str]) -> dict[str, str]:
    answers: dict[str, str] = {}
    for one in given:
        id_, equals, value = one.partition("=")
        if not equals or not id_:
            raise BadInput(f"migrate: --answer {one!r} does not say which question it is for.",
                           fix="szsdlc migrate --answer <id>=<value>")
        if answers.setdefault(id_, value) != value:
            raise BadInput(f"migrate: {id_} is answered twice, with {answers[id_]} and with {value}.",
                           fix=f"give --answer {id_}=<value> once")
    return answers


def _from_file(name: str | None) -> dict[str, str]:
    """Everything in it is read as text: `no` and `12` are answers as they stand."""
    if name is None:
        return {}
    fix = "write a line `<id>: <value>` for each question that szsdlc migrate lists"
    try:
        text = sys.stdin.read() if name == "-" else Path(name).read_text(encoding="utf-8")
        found = yaml.load(text, Loader=yaml.BaseLoader)  # noqa: S506 - makes nothing but text, lists and mappings
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise BadInput(f"migrate: cannot read answers from {name}: {' '.join(str(exc).split())}", fix=fix) from exc
    if found in (None, ""):
        return {}
    if not isinstance(found, dict) or not all(isinstance(value, str) for value in found.values()):
        raise BadInput(f"migrate: {name} is not a value for each question id.", fix=fix)
    return found


def _who(args: argparse.Namespace) -> str:
    return acting_as(args.who, "migrate", "szsdlc migrate --apply --who <name>"
                     + (", and the answers again" if args.answer or args.answers else ""))


def _can_ask(args: argparse.Namespace) -> bool:
    return (args.apply and not args.as_json and not backend.in_claude_turn()
            and sys.stdin.isatty() and sys.stdout.isatty())


def _apply_asking(args: argparse.Namespace, params: migrate.MigrateParams) -> migrate.MigrateResult:
    """Apply, and ask whatever is open first. What comes in with the sync can bring up more."""
    while True:
        try:
            return migrate.migrate(params, args.project)
        except Refused:
            asked = _ask(args, params)
            if asked == params:
                raise
            params = asked


def _ask(args: argparse.Namespace, params: migrate.MigrateParams) -> migrate.MigrateParams:
    """`params` with an answer to every question, or as it is when none is open."""
    answers, typed, who = dict(params.answers), set(), params.who
    while True:
        try:
            plan = migrate.migrate(dataclasses.replace(params, apply=False, answers=answers), args.project)
        except BadInput as exc:  # a free answer shows only now that it is no value
            wrong = next((id_ for id_ in typed if exc.problem.startswith(f"{id_}:")), None)
            # Another answer to one question may mean that a later one is not asked at all.
            idle = next((id_ for id_ in typed if exc.problem.startswith(f"migrate: {id_} is not a question")), None)
            if wrong is None and idle is None:
                raise
            if wrong is not None:
                out(one_line(exc.problem))
            del answers[wrong or idle]
            typed.discard(wrong or idle)
            continue
        if not plan.questions:
            break
        who = who or _who(args)  # before anybody answers for nothing
        for question in plan.questions:
            typed.add(question.id)
            answers[question.id] = _answer(question)
    if answers == params.answers:
        return params
    return dataclasses.replace(params, answers=answers, who=who)


def _answer(question: migrate.MigrateQuestion) -> str:
    values = [option.value for option in question.options]
    numbered = not any(value.isdigit() for value in values)  # else a number would be two answers
    out("")
    out(one_line(question.text))
    for number, option in enumerate(question.options, 1):
        out(f"  {f'{number}  ' if numbered else ''}{_described(question, option)}")
    prompt = f"Answer [{one_line(question.recommended)}]: " if question.recommended else "Answer: "
    while True:
        try:
            given = input(prompt).strip() or question.recommended or ""
        except (EOFError, KeyboardInterrupt):
            out("")
            raise Refused("migrate: stopped at a question, so nothing was written.", fix="szsdlc migrate") from None
        if given in values:
            return given
        if numbered and given.isdecimal() and 0 < int(given) <= len(values):
            return values[int(given) - 1]
        if given and question.free:
            return given
        out("One of these, please: " + one_line(", ".join(values)) if values else "An answer is needed.")


def _described(question: migrate.MigrateQuestion, option: migrate.MigrateOption) -> str:
    return (one_line(option.value + (f": {option.text}" if option.text else ""))
            + (" (recommended)" if option.value == question.recommended else ""))


def _command(args: argparse.Namespace) -> str:
    """What applies what was just shown: the same, with `--apply`."""
    words = ["szsdlc", "migrate", "--apply"]
    if args.to is not None:
        words += ["--to", str(args.to)]
    if args.answers is not None:
        words += ["--answers", args.answers]
    for answer in args.answer:
        words += ["--answer", answer]
    return shlex.join(words)


# -- what it prints ---------------------------------------------------------


def _show(result: migrate.MigrateResult, args: argparse.Namespace) -> None:
    limit = args.limit
    if result.start != result.to:
        out(f"format {result.start} → {result.to}")
    for step in result.steps:
        out((f"to format {step.to}: " if step.kind == "format" else "to fit the config: ") + one_line(step.title))
        _list(step.changes, limit)
        _bounded([f"  {one_line(note)}" for note in step.notes], limit)
    if result.after:
        out("then journals and views:")
        _list(result.after, limit)
    for question in result.questions:
        out(f"to answer first: {one_line(question.id)}: {one_line(question.text)}")
        for option in question.options:
            out(f"  {_described(question, option)}")
    if result.questions:
        out("Answer with --answer <id>=<value>, or in a terminal when asked: " + _command(args))
    if result.errors:
        out("errors it would cause, so it cannot be applied:")
        _bounded([f"  {one_line(error)}" for error in result.errors], limit)
    if not result.questions and not result.errors:
        out(f"Nothing is written yet. Once the others have sent their changes: {_command(args)}")


def _list(changes: tuple[migrate.MigrateChange, ...], limit: int) -> None:
    _bounded([f"  {change.kind:<7} {change.source + ' → ' if change.source else ''}{change.path}"
              for change in changes], limit)


def _bounded(lines: list[str], limit: int) -> None:
    for line in lines[:limit] if limit > 0 else lines:
        out(line)
    note = bound_note(len(lines), limit)
    if note:
        out(f"  {note}")
