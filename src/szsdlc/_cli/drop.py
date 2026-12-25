"""szsdlc drop: abandon an entity, with a reason."""

from __future__ import annotations

import argparse
import sys

from ..ops import Project, drop
from ._output import out


def add_parser(subparsers) -> None:
    drop = subparsers.add_parser("drop", prog="szsdlc drop")
    drop.add_argument("ref")
    drop.add_argument("--reason", default=None)
    drop.set_defaults(run=run, op="drop", to_params=to_params)


def to_params(args: argparse.Namespace) -> drop.DropParams:
    return drop.DropParams(ref=args.ref, reason=args.reason or "")


def run(args: argparse.Namespace) -> int:
    if args.reason is None and not sys.stdin.isatty():
        args.reason = sys.stdin.read()
    dropped = drop.drop(to_params(args), Project(args.project))
    move = f"{dropped.before} → {dropped.after} (reason: {' '.join(dropped.reason.split())})"
    out(f"{dropped.id}: " + "; ".join([move, *dropped.notes]))
    return 0
