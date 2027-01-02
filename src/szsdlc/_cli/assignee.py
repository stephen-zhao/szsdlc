"""szsdlc assignee: show, set or clear who holds an item."""

from __future__ import annotations

import argparse
import os
import subprocess

from .. import backend
from ..errors import BadInput
from ..ops import Project, assignee
from ._output import emit_json, out

#: Who a command acts as when `--who` is not given.
WHO_VARIABLE = "SZSDLC_AGENT"
#: The session to record when `--session` is not given.
SESSION_VARIABLE = "SZSDLC_SESSION"


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("assignee", prog="szsdlc assignee")
    actions = parser.add_subparsers(dest="subcommand", metavar="{show,set,clear}",
                                    required=True)

    show = actions.add_parser("show", prog="szsdlc assignee show")
    show.add_argument("ref")
    show.add_argument("--json", action="store_true", dest="as_json")
    show.set_defaults(run=run_show, op="assignee", to_params=show_params)

    take = actions.add_parser("set", prog="szsdlc assignee set")
    take.add_argument("ref")
    take.add_argument("--who", default=None)
    take.add_argument("--session", default=None)
    take.add_argument("--worktree", default=None)
    take.add_argument("--branch", default=None)
    take.add_argument("--step", default=None)
    take.add_argument("--queue", action="store_true")
    take.set_defaults(run=run_set, op="assignee_set", to_params=set_params)

    clear = actions.add_parser("clear", prog="szsdlc assignee clear")
    clear.add_argument("ref")
    clear.add_argument("--who", default=None)
    clear.add_argument("--force", action="store_true")
    clear.add_argument("--reason", default=None)
    clear.set_defaults(run=run_clear, op="assignee_clear", to_params=clear_params)


# ---------------------------------------------------------------------------
# Who and where, when not given
# ---------------------------------------------------------------------------


def _git(*args: str) -> str | None:
    """One line from git in the working directory, or None outside a repo."""
    try:
        done = subprocess.run(["git", *args], capture_output=True, text=True,
                              timeout=10, check=False,
                              # As in the git backend: no console window of its own on Windows.
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    line = done.stdout.strip()
    return line if done.returncode == 0 and line else None


def who(args: argparse.Namespace) -> str:
    """Who the command acts as; see :func:`acting_as`."""
    verdict = f" {args.verdict}" if getattr(args, "verdict", None) else ""
    return acting_as(args.who, args.command, f"szsdlc {args.command} {args.subcommand} {args.ref}{verdict} --who <name>")


def acting_as(given: str | None, command: str, fix: str) -> str:
    """`--who`, else $SZSDLC_AGENT, else, for a person, git's user.name; refused with none.

    Never git's inside an agent's turn: every agent on a machine shares it, so
    two of them would both hold the same item (WI-0115).
    """
    found = given or os.environ.get(WHO_VARIABLE)
    if found:
        return found
    if backend.in_claude_turn():
        raise BadInput(f"{command}: inside an agent's turn, say who you are: no --who or ${WHO_VARIABLE}.", fix=fix)
    found = _git("config", "user.name")
    if not found:
        raise BadInput(f"{command}: no name to act as: no --who, ${WHO_VARIABLE} or git user.name.", fix=fix)
    return found


def show_params(args: argparse.Namespace) -> assignee.AssigneeParams:
    return assignee.AssigneeParams(ref=args.ref)


def set_params(args: argparse.Namespace) -> assignee.AssigneeSetParams:
    """Where the work is defaults to this working directory's worktree and branch,
    unless it is given to someone, who will start it wherever they work."""
    if args.queue:
        return assignee.AssigneeSetParams(ref=args.ref, who=who(args), session=args.session, worktree=args.worktree,
                                          branch=args.branch, step=args.step, queue=True)
    return assignee.AssigneeSetParams(
        ref=args.ref, who=who(args), step=args.step,
        session=args.session or os.environ.get(SESSION_VARIABLE),
        worktree=args.worktree or _git("rev-parse", "--show-toplevel"),
        branch=args.branch or _git("branch", "--show-current"),
    )


def clear_params(args: argparse.Namespace) -> assignee.AssigneeClearParams:
    return assignee.AssigneeClearParams(ref=args.ref, who=who(args),
                                        force=args.force, reason=args.reason)


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def describe(shown: assignee.AssigneeResult) -> str:
    if shown.assignee is None:
        return f"{shown.id}  unassigned"
    where = "  ".join(f"{label} {value}" for label, value in (
        ("session", shown.session), ("worktree", shown.worktree),
        ("branch", shown.branch)) if value)
    return (f"{shown.id}  {shown.assignee}  since {shown.assigned}  "
            f"seen {shown.seen or '?'}" + ("  (stale)" if shown.stale else "")
            + (f"\n  {where}" if where else ""))


def run_show(args: argparse.Namespace) -> int:
    shown = assignee.assignee(show_params(args), Project(args.project))
    if args.as_json:
        emit_json(shown.to_dict())
        return 0
    out(describe(shown))
    return 0


def run_set(args: argparse.Namespace) -> int:
    """Silent on a heartbeat; one line when the holder or the status changed."""
    done = assignee.assignee_set(set_params(args), Project(args.project))
    moved = f"status {done.status_before} → {done.status}" if done.status_before else ""
    if done.took_over:
        said = f"assigned to {done.assignee}, taking over from {done.before} (stale)"
    else:
        said = f"assigned to {done.assignee}" if done.before != done.assignee else ""
    if said or moved:
        out(f"{done.id}: {', '.join(filter(None, (said, moved)))}")
    return 0


def run_clear(args: argparse.Namespace) -> int:
    done = assignee.assignee_clear(clear_params(args), Project(args.project))
    if done.before is not None:
        out(f"{done.id}: unassigned (was {done.before})")
    return 0
