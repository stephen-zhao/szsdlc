"""szsdlc body: write an entity's body, from an argument, stdin or $EDITOR."""

from __future__ import annotations

import argparse
import os
import tempfile

from ..errors import StalePrecondition
from ..ops import Project, body
from ._input import read_from_editor, read_text_input, wants_editor
from ._output import out


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("body", prog="szsdlc body")
    actions = parser.add_subparsers(dest="subcommand", metavar="{set}", required=True)

    write = actions.add_parser("set", prog="szsdlc body set")
    write.add_argument("ref")
    write.add_argument("text", nargs="?", default=None)
    write.set_defaults(run=run_set, op="body_set", to_params=set_params, expect=None)


def set_params(args: argparse.Namespace) -> body.BodySetParams:
    return body.BodySetParams(ref=args.ref, body=args.text or "", expect=args.expect)


def run_set(args: argparse.Namespace) -> int:
    entity = Project(args.project).entity(args.ref)  # refused before anything is read
    if not wants_editor(args.text):
        args.text = read_text_input(args.text)
        return _write(args)
    # The editor shows the body as it is now, so this caller does pass the hash
    # of what it showed: a change made while the editor was open is refused.
    args.expect = entity.content_hash()
    args.text = read_from_editor(
        entity.body.strip("\r\n"), nothing_to="write",
        fix=f"szsdlc body set {entity.id.text} <text>")
    try:
        return _write(args)
    except StalePrecondition as exc:
        raise StalePrecondition(f"{exc.problem} Your text is kept in {_keep(args.text)}",
                                fix=exc.fix) from exc


def _write(args: argparse.Namespace) -> int:
    done = body.body_set(set_params(args), Project(args.project))
    lines = len(done.body.strip().splitlines())
    out(f"{done.id}: body set, {lines} line{'' if lines == 1 else 's'}")
    return 0


def _keep(text: str) -> str:
    """Save what somebody typed, so a refusal does not lose it."""
    handle, name = tempfile.mkstemp(suffix=".md", prefix="szsdlc-body-")
    with os.fdopen(handle, "w", encoding="utf-8") as kept:
        kept.write(text)
    return name
