"""szsdlc migrate: show what bringing the project to another format changes; `--apply` does it."""

from __future__ import annotations

import argparse
import sys

from ..ops import migrate
from ..text import one_line
from ._output import bound_note, emit_json, out
from ._parser import DEFAULT_LIMIT


def add_parser(subparsers) -> None:
    migrate = subparsers.add_parser("migrate", prog="szsdlc migrate")
    migrate.add_argument("--apply", action="store_true", help="make the changes, as one change")
    migrate.add_argument("--to", type=int, default=None, metavar="FORMAT",
                         help="another format than the newest, to go back to")
    migrate.add_argument("--limit", type=int, default=DEFAULT_LIMIT)
    migrate.add_argument("--json", action="store_true", dest="as_json")
    migrate.set_defaults(run=run, op="migrate", to_params=to_params)


def to_params(args: argparse.Namespace) -> migrate.MigrateParams:
    return migrate.MigrateParams(apply=args.apply, to=args.to)


def run(args: argparse.Namespace) -> int:
    result = migrate.migrate(to_params(args), args.project)
    if args.as_json:
        emit_json(result.to_dict())
    elif result.applied:
        out((f"migrated from format {result.start} to {result.to}" if result.start != result.to
             else "migrated: the project's files fit its config again")
            + (", finishing what had been cut short" if result.resumed else ""))
        if result.writable_by:
            out(f"This szsdlc can only read it now. One that can change it: "
                f"uv tool install 'zhaostephen-szsdlc{result.writable_by}'")
    elif result.start == result.to and not result.steps and not result.questions:
        out(f"nothing to migrate: the project is in format {result.to}")
    else:
        _show(result, args.limit, to=args.to)
    if result.problem:
        print(f"szsdlc migrate: not sent yet, and kept locally: {result.problem}\nFix: szsdlc sync",
              file=sys.stderr)
    return 0


def _show(result: migrate.MigrateResult, limit: int, *, to: int | None) -> None:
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
            out("  " + one_line(f"{option.value}" + (f": {option.text}" if option.text else ""))
                + (" (recommended)" if option.value == question.recommended else ""))
    if result.errors:
        out("errors it would cause, so it cannot be applied:")
        _bounded([f"  {one_line(error)}" for error in result.errors], limit)
    if not result.questions and not result.errors:
        out("Nothing is written yet. Once the others have sent their changes: szsdlc migrate --apply"
            + ("" if to is None else f" --to {to}"))


def _list(changes: tuple[migrate.MigrateChange, ...], limit: int) -> None:
    _bounded([f"  {change.kind:<7} {change.source + ' → ' if change.source else ''}{change.path}"
              for change in changes], limit)


def _bounded(lines: list[str], limit: int) -> None:
    for line in lines[:limit] if limit > 0 else lines:
        out(line)
    note = bound_note(len(lines), limit)
    if note:
        out(f"  {note}")
