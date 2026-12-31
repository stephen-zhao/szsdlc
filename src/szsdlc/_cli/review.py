"""szsdlc review: claim an item to review, give a verdict, say what changed."""

from __future__ import annotations

import argparse

from ..ops import Project, review
from ._output import emit_json, out
from .assignee import who


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser("review", prog="szsdlc review")
    actions = parser.add_subparsers(dest="subcommand", metavar="{show,claim,verdict,update,leave}",
                                    required=True)

    show = actions.add_parser("show", prog="szsdlc review show")
    show.add_argument("ref")
    show.add_argument("--json", action="store_true", dest="as_json")
    show.set_defaults(run=run_show, op="review", to_params=lambda args: review.ReviewParams(args.ref))

    claim = actions.add_parser("claim", prog="szsdlc review claim")
    claim.add_argument("ref")
    claim.add_argument("--who", default=None)
    claim.add_argument("--step", default=None)
    claim.set_defaults(run=run_change, call=review.review_claim, op="review_claim", to_params=lambda args:
                       review.ReviewClaimParams(args.ref, who(args), step=args.step))

    verdict = actions.add_parser("verdict", prog="szsdlc review verdict")
    verdict.add_argument("ref")
    verdict.add_argument("verdict", metavar="{" + ",".join(review.VERDICTS) + "}")
    verdict.add_argument("--who", default=None)
    verdict.add_argument("--at", action="append", default=[], metavar="PR@SHA")
    verdict.set_defaults(run=run_change, call=review.review_verdict, op="review_verdict", to_params=lambda args:
                         review.ReviewVerdictParams(args.ref, who(args), args.verdict, at=tuple(args.at)))

    update = actions.add_parser("update", prog="szsdlc review update")
    update.add_argument("ref")
    update.add_argument("--at", action="append", default=[], metavar="PR@SHA")
    update.add_argument("--without", action="append", default=[], metavar="PR")
    update.set_defaults(run=run_change, call=review.review_update, op="review_update", to_params=lambda args:
                        review.ReviewUpdateParams(args.ref, at=tuple(args.at), without=tuple(args.without)))

    leave = actions.add_parser("leave", prog="szsdlc review leave")
    leave.add_argument("ref")
    leave.add_argument("--who", default=None)
    leave.set_defaults(run=run_change, call=review.review_leave, op="review_leave", to_params=lambda args:
                       review.ReviewLeaveParams(args.ref, who(args)))


def describe(shown: review.ReviewResult) -> str:
    lines = [f"{shown.id}  {shown.status}  {shown.approvals}/{shown.approvals_needed} approvals"
             + (f"  author {shown.author}" if shown.author else "")]
    lines += [f"  {r.who}  {r.verdict or r.phase}  seen {r.seen or '?'}" for r in shown.reviewers]
    lines += [f"  at {commit}" for commit in shown.commits]
    return "\n".join(lines)


def run_show(args: argparse.Namespace) -> int:
    shown = review.review(args.to_params(args), Project(args.project))
    if args.as_json:
        emit_json(shown.to_dict())
    else:
        out(describe(shown))
    return 0


def run_change(args: argparse.Namespace) -> int:
    """Silent on a heartbeat; one line when anything changed."""
    done = args.call(args.to_params(args), Project(args.project))
    moved = [f"status {done.status_before} → {done.status}"] if done.status_before else []
    if said := [*done.notes, *moved]:
        out(f"{done.id}: {', '.join(said)}")
    return 0
