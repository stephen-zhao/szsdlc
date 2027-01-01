"""Reviewers claim an item, and their verdicts move it on (WI-0136)."""

from __future__ import annotations

import shlex

import pytest

from szsdlc.cli import main
from szsdlc.errors import EXIT_BAD_INPUT, EXIT_REFUSED, ConfigError
from szsdlc.ops import review

from .conftest import entities

STATES = {
    "build": {"phases": ["queued", "active", "finished"], "to": ["review", "dropped"]},
    "review": {"phases": ["queued", "active"], "to": ["revise", "merge", "dropped"], "holder": "reviewers"},
    "revise": {"phases": ["queued", "active"], "to": ["review", "dropped"], "holder": "author"},
    "merge": {"phases": ["queued"], "to": ["done", "dropped"], "holder": "owner"},
    "done": {"terminal": True},
    "dropped": {"terminal": True, "abandoned": True},
}

ONE, TWO = "a/b#1@1111111", "a/b#1@2222222"


def workflow(**changes) -> dict:
    return {"entity_types": {"work_item": {"workflow": {
        "initial": "build", "states": {"_replace": True, **STATES, **changes}}}},
        "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "build"}}}}


@pytest.fixture
def make(make_project, capsys, monkeypatch):
    """A project whose WI-0001 ada has built, and a way to run commands on it."""
    monkeypatch.delenv("SZSDLC_AGENT", raising=False)

    def build(**changes):
        project = make_project(workflow(**changes))

        def do(*argv: str, code: int = 0) -> str:
            found = main(["-C", str(project.root), *argv])
            captured = capsys.readouterr()
            assert found == code, captured.err or captured.out
            return (captured.out + captured.err).strip()

        do("new", "work_item", "--title", "Widget")
        do("assignee", "set", "WI-0001", "--who", "ada")
        do("set", "WI-0001", "status=build.finished")
        do("schedule", "WI-0001", "--horizon", "now")
        do.project = project
        return do
    return build


@pytest.fixture
def do(make):
    return make()


def now(do):
    entity = entities(do.project).by_text("WI-0001")
    return entity.status, {r.who: r.verdict or r.phase for r in review.reviewers(entity)}


def claim(do, *who, **kw):
    return [do("review", "claim", "WI-0001", "--who", name, **kw) for name in who][-1]


def verdict(do, who, what, *at, **kw):
    return do("review", "verdict", "WI-0001", what, "--who", who, *(x for a in at or [ONE] for x in ("--at", a)), **kw)


def update(do, *argv, **kw):
    return do("review", "update", "WI-0001", *argv, **kw)


def gone_quiet(do, who):
    entity = entities(do.project).by_text("WI-0001")
    listed = [dict(r) for r in entity.field("reviews")]
    for r in listed:
        if r["who"] == who:
            r["seen"] = "2020-01-01T00:00Z"
    entity.doc.set("reviews", listed)
    entity.save()


# ---------------------------------------------------------------------------
# Claiming
# ---------------------------------------------------------------------------


def test_a_claim_starts_the_review(do):
    assert claim(do, "mako") == "WI-0001: mako is reviewing it, status build.finished → review.active"
    assert now(do) == ("review.active", {"mako": "active"})
    gone_quiet(do, "mako")
    assert claim(do, "mako") == ""  # a heartbeat
    assert "seen 2020" not in do("review", "show", "WI-0001")


def test_reviewers_up_to_the_most_allowed(do):
    claim(do, "mako", "rose")
    assert "mako, rose already have it, and review takes 2" in claim(do, "cy", code=EXIT_REFUSED)
    do("review", "leave", "WI-0001", "--who", "rose")
    claim(do, "cy")
    assert now(do) == ("review.active", {"mako": "active", "cy": "active"})


def test_nobody_reviews_their_own_work(do):
    assert "ada executed it" in claim(do, "ada", code=EXIT_REFUSED)
    assert now(do) == ("build.finished", {})


def test_the_execution_stays_its_assignees_after_a_revision(do):
    """ada built it. bob starts on the changes and lets go, and cy finishes them."""
    claim(do, "mako")
    verdict(do, "mako", "request-changes")
    do("assignee", "clear", "WI-0001", "--who", "ada")
    do("assignee", "set", "WI-0001", "--who", "bob")
    do("assignee", "clear", "WI-0001", "--who", "bob")
    do("assignee", "set", "WI-0001", "--who", "cy")
    do("set", "WI-0001", "status=review.queued")
    assert "ada executed it" in claim(do, "ada", code=EXIT_REFUSED)
    claim(do, "cy")
    assert now(do) == ("review.active", {"mako": "queued", "cy": "active"})


def test_everyone_who_had_it_in_execution_is_kept_out(make):
    """Sent back to be built again, by a reviewer who then lets go; bob only has it queued."""
    do = make(revise={**STATES["revise"], "to": ["review", "build", "dropped"]})
    claim(do, "mako", "rose")
    for who in ("mako", "rose"):
        verdict(do, who, "request-changes")
    do("assignee", "clear", "WI-0001", "--who", "ada")
    do("assignee", "set", "WI-0001", "--who", "rose")
    do("assignee", "set", "WI-0001", "--who", "rose", "--step", "build")
    do("assignee", "clear", "WI-0001", "--who", "rose")
    do("assignee", "set", "WI-0001", "--who", "bob", "--queue")
    do("assignee", "clear", "WI-0001", "--who", "bob")
    do("assignee", "set", "WI-0001", "--who", "cy")
    do("set", "WI-0001", "status=build.finished")
    for who in ("ada", "rose", "cy"):
        assert f"{who} executed it" in claim(do, who, code=EXIT_REFUSED)
    claim(do, "bob")


def test_what_lies_between_the_execution_and_the_review_hides_nobody(make):
    do = make(build={**STATES["build"], "to": ["built", "dropped"]},
              built={"phases": ["queued"], "to": ["review", "dropped"], "holder": "owner"})
    do("set", "WI-0001", "status=built.queued")
    assert "ada executed it" in claim(do, "ada", code=EXIT_REFUSED)
    claim(do, "bob")


def test_work_still_in_someones_hands_is_not_up_for_review(do):
    do("set", "WI-0001", "status=build.active", "--force", "--reason", "one more thing")
    do("assignee", "set", "WI-0001", "--who", "ada")
    assert "assigned to ada; it is not up for review" in claim(do, "mako", code=EXIT_REFUSED)


def test_a_status_no_reviewer_is_behind_is_refused(do):
    err = do("set", "WI-0001", "status=review.active", code=EXIT_REFUSED)
    assert "Fix: szsdlc review claim WI-0001 --who <name>" in err
    # Handing it over is not claiming it, so that goes through.
    assert "open to reviewers" in do("set", "WI-0001", "status=review.queued")
    assert "nobody is reviewing it" in do("validate")


def test_the_fields_are_not_set_by_hand(do):
    assert "'reviews' is not settable" in do("set", "WI-0001", "reviews=x", code=EXIT_BAD_INPUT)


def test_a_type_nobody_reviews_says_so(do):
    do("new", "spike", "--title", "Flat")
    assert "no step of spike" in do("review", "claim", "SPK-0001", "--who", "mako", code=EXIT_BAD_INPUT)


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("what", ["approve", "approve-with-comments"])
def test_an_approval_sends_it_on(do, what):
    claim(do, "mako")
    assert "status review.active → merge.queued" in verdict(do, "mako", what)
    assert now(do) == ("merge.queued", {"mako": what})
    do("set", "WI-0001", "status=done")


def test_it_waits_for_everyone_and_any_request_for_changes_wins(do):
    claim(do, "mako", "rose")
    assert "waiting for rose" in verdict(do, "mako", "approve")
    assert "rose has not finished" in do("set", "WI-0001", "status=merge.queued", code=EXIT_REFUSED)
    assert "assigned to ada, its author" in verdict(do, "rose", "request-changes")
    assert now(do)[0] == "revise.queued"


def test_only_a_verdict_sends_it_back_to_the_author(do):
    claim(do, "mako")
    assert "mako has not finished" in do("set", "WI-0001", "status=revise.queued", code=EXIT_REFUSED)
    assert now(do) == ("review.active", {"mako": "active"})


def test_each_review_has_its_own_reviewers(make):
    """Two reviews of one item, approved into the same place."""
    second = {**STATES["review"], "to": ["revise", "merge", "dropped"], "max_reviewers": 1}
    do = make(build={**STATES["build"], "to": ["review", "audit", "dropped"]}, audit=second)
    do("review", "claim", "WI-0001", "--who", "mako", "--step", "audit")
    verdict(do, "mako", "approve")
    assert "→ audit.queued" in update(do, "--at", TWO)
    do("set", "WI-0001", "status=build.active", "--force", "--reason", "rebuilt")
    do("assignee", "set", "WI-0001", "--who", "ada")
    do("set", "WI-0001", "status=build.finished")
    do("review", "claim", "WI-0001", "--who", "rose", "--step", "review")
    assert now(do) == ("review.active", {"rose": "active"})


def test_revise_returns_to_the_same_reviewers(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    verdict(do, "rose", "request-changes")
    do("assignee", "set", "WI-0001", "--who", "ada")
    update(do, "--at", TWO)
    assert now(do)[0] == "revise.active"
    assert "back to mako, rose" in do("set", "WI-0001", "status=review.queued")
    assert now(do) == ("review.queued", {"mako": "queued", "rose": "queued"})
    claim(do, "rose")
    assert now(do) == ("review.active", {"mako": "queued", "rose": "active"})
    verdict(do, "rose", "approve", TWO)
    assert now(do)[0] == "review.queued"  # mako has not started
    verdict(do, "mako", "approve", TWO)
    assert now(do)[0] == "merge.queued"


def test_too_few_approvals_leave_it_open_to_another(make):
    do = make(review={**STATES["review"], "approvals": 2, "max_reviewers": 3})
    claim(do, "mako")
    assert "1 of 2 approvals" in verdict(do, "mako", "approve")
    assert now(do)[0] == "review.active"
    err = do("set", "WI-0001", "status=merge.queued", code=EXIT_REFUSED)
    assert "1 of 2 approvals" in err and "szsdlc review claim" in err
    claim(do, "rose")
    verdict(do, "rose", "approve")
    assert now(do)[0] == "merge.queued"


def test_an_approval_is_not_forced_but_the_owner_can_end_it(do):
    """As every gate: `--force` is about where the work goes."""
    claim(do, "mako")
    do("set", "WI-0001", "status=merge.queued", "--force", "--reason", "urgent", code=EXIT_REFUSED)
    assert now(do) == ("review.active", {"mako": "active"})
    do("set", "WI-0001", "status=done", "--force", "--reason", "merged without waiting")
    assert now(do)[0] == "done"


def test_a_verdict_is_a_claimants_and_one_of_three(do):
    claim(do, "mako")
    assert "review claim WI-0001 --who rose" in verdict(do, "rose", "approve", code=EXIT_REFUSED)
    assert "verdict WI-0001 approve " in verdict(do, "mako", "aprove", code=EXIT_BAD_INPUT)


def test_claiming_again_takes_a_verdict_back(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    assert "taking back approve" in claim(do, "mako")
    assert now(do) == ("review.active", {"mako": "active", "rose": "active"})


def test_work_is_sent_back_without_what_the_review_needs_to_end(make):
    do = make(review={**STATES["review"], "requires_artifact": ["design.md"]})
    claim(do, "mako")
    verdict(do, "mako", "request-changes")
    assert now(do) == ("revise.queued", {"mako": "request-changes"})


def test_what_stands_in_the_way_does_not_lose_the_verdict(make):
    do = make(merge={"to": ["done", "dropped"], "requires_artifact": ["design.md"]})
    claim(do, "mako")
    assert "cannot go on yet" in verdict(do, "mako", "approve")
    assert now(do) == ("review.active", {"mako": "approve"})
    assert "szsdlc review update WI-0001" in do("validate")
    (entities(do.project).by_text("WI-0001").home / "design.md").write_text("x\n", encoding="utf-8")
    update(do)
    assert now(do)[0] == "merge"


# ---------------------------------------------------------------------------
# The commits a verdict covers
# ---------------------------------------------------------------------------


def test_new_commits_after_approval_send_it_back(do):
    claim(do, "mako")
    verdict(do, "mako", "approve")
    assert update(do, "--at", ONE) == ""  # nothing new
    assert update(do, "--at", ONE + "abc") == ""  # the same commit, in more digits
    assert "status merge.queued → review.queued" in update(do, "--at", TWO)
    assert now(do) == ("review.queued", {"mako": "queued"})


def test_new_commits_during_review_undo_only_what_is_finished(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    update(do, "--at", TWO)
    assert now(do) == ("review.active", {"mako": "queued", "rose": "active"})


def test_a_verdict_on_an_older_commit_is_refused(do):
    claim(do, "mako")
    update(do, "--at", TWO)
    err = verdict(do, "mako", "approve", ONE, code=EXIT_REFUSED)
    assert "a/b#1 is at 2222222, and the verdict covers 1111111" in err
    assert now(do) == ("review.active", {"mako": "active"})


def test_a_verdict_covers_every_pull_request(do):
    claim(do, "mako", "rose")
    assert "say which commit" in do("review", "verdict", "WI-0001", "approve", "--who", "mako", code=EXIT_BAD_INPUT)
    verdict(do, "mako", "approve", ONE)
    assert "a/b#1" in verdict(do, "rose", "approve", "c/d#9@3333333", code=EXIT_BAD_INPUT)
    # One that is not the item's is added first, and then mako looks at it too.
    both = (ONE, "c/d#9@3333333")
    err = verdict(do, "rose", "approve", *both, code=EXIT_REFUSED)
    assert "c/d#9 is not one of its pull requests" in err
    assert "Fix: szsdlc review update WI-0001 --at 'c/d#9@3333333'" in err
    update(do, "--at", both[1])
    verdict(do, "rose", "approve", *both)
    assert now(do) == ("review.queued", {"mako": "queued", "rose": "approve"})
    update(do, "--without", "c/d#9")
    verdict(do, "mako", "approve", ONE)
    assert now(do)[0] == "merge.queued"


@pytest.mark.parametrize("at", ["a/b#1", "a/b#1@xyz", "@1111111", "a/b#1@111"])
def test_a_commit_is_named_as_pr_at_sha(do, at):
    assert "is not <pr>@<sha>" in update(do, "--at", at, code=EXIT_BAD_INPUT)


def test_an_author_is_told_to_hand_it_over_not_to_claim_it(do):
    """Whoever did the work is refused the claim, so naming it would be a dead end."""
    claim(do, "mako")
    verdict(do, "mako", "request-changes")
    do("assignee", "set", "WI-0001", "--who", "ada")
    for asked in ("?", "review"):
        assert "Fix: szsdlc set WI-0001 status=review.queued" in do("set", "WI-0001", f"status={asked}", code=EXIT_REFUSED)
    do("set", "WI-0001", "status=review.queued")
    assert now(do) == ("review.queued", {"mako": "queued"})


def follow(do, said: str, **names: str) -> str:
    """Run what a refusal's `Fix:` says, as the people who are to run it."""
    fix = next(line for line in said.splitlines() if line.startswith("Fix: szsdlc "))[len("Fix: szsdlc "):]
    for name, value in names.items():
        fix = fix.replace(f"<{name}>", value)
    do(*shlex.split(fix))
    return fix


def test_taking_it_back_from_review_names_the_verdict_that_does(do):
    def take_back(who="ada"):
        said = do("assignee", "set", "WI-0001", "--who", who, "--step", "revise", code=EXIT_REFUSED)
        assert "when a reviewer asks for changes" in said
        return said

    do("set", "WI-0001", "status=review.queued")
    assert follow(do, take_back(), reviewer="mako") == "review claim WI-0001 --who mako"  # nobody has yet
    assert ("Fix: szsdlc review verdict WI-0001 request-changes --who <reviewer> --at '<pr>@<sha>'"
            in take_back().splitlines())
    update(do, "--at", ONE)
    assert "--who mako" in take_back("mako")
    assert follow(do, take_back(), reviewer="mako") == f"review verdict WI-0001 request-changes --who mako --at '{ONE}'"
    assert now(do)[0] == "revise.queued"


def test_whoever_did_the_work_is_never_told_to_claim_the_review(do):
    """Before the review the way on is to hand it over; in it, there is only waiting."""
    def refusals():
        return [claim(do, "ada", code=EXIT_REFUSED),
                do("assignee", "set", "WI-0001", "--who", "ada", "--step", "review", code=EXIT_REFUSED)]

    assert all("Fix: szsdlc set WI-0001 status=review.queued" in said.splitlines() for said in refusals())
    follow(do, refusals()[0])
    assert now(do)[0] == "review.queued"
    for said in [*refusals(), do("assignee", "set", "WI-0001", "--who", "ada", code=EXIT_REFUSED),
                 verdict(do, "ada", "approve", code=EXIT_REFUSED)]:
        assert follow(do, said) == "review show WI-0001"


def test_nobody_is_told_to_hand_over_what_somebody_else_is_working_on(do):
    """Ada built it, and bob does what the review asked for."""
    claim(do, "mako")
    verdict(do, "mako", "request-changes")
    do("assignee", "clear", "WI-0001", "--who", "ada")
    do("assignee", "set", "WI-0001", "--who", "bob")
    assert follow(do, claim(do, "ada", code=EXIT_REFUSED)) == "review show WI-0001"
    assert now(do)[0] == "revise.active"


def test_others_are_told_to_claim_it_while_there_is_a_place(do):
    assert follow(do, do("assignee", "set", "WI-0001", "--who", "mako", "--step", "review", code=EXIT_REFUSED)) \
        == "review claim WI-0001 --who mako"
    assert follow(do, verdict(do, "rose", "approve", code=EXIT_REFUSED)) == "review claim WI-0001 --who rose"
    assert follow(do, do("assignee", "set", "WI-0001", "--who", "rose", code=EXIT_REFUSED)) \
        == "review claim WI-0001 --who rose"  # a heartbeat
    assert follow(do, verdict(do, "cy", "approve", code=EXIT_REFUSED)) == "review show WI-0001"


def test_the_claim_named_is_for_a_review_with_a_place(make):
    """Two reviews may follow. Those who did the first have it again, so it is full."""
    do = make(build={"phases": ["queued", "active", "finished"], "to": ["review", "audit", "dropped"]},
              review={**STATES["review"], "max_reviewers": 1},
              audit={**STATES["review"], "to": ["revise", "done", "dropped"]},
              revise={"phases": ["active", "finished"], "to": ["review", "audit", "dropped"], "holder": "author"})
    do("review", "claim", "WI-0001", "--who", "mako", "--step", "review")
    verdict(do, "mako", "request-changes")
    do("assignee", "set", "WI-0001", "--who", "ada")
    do("set", "WI-0001", "status=revise.finished")
    def asks_for(step):
        return do("assignee", "set", "WI-0001", "--who", "rose", "--step", step, code=EXIT_REFUSED)
    assert follow(do, asks_for("review")) == "review show WI-0001"
    assert follow(do, asks_for("audit")) == "review claim WI-0001 --who rose --step audit"
    assert now(do) == ("audit.active", {"rose": "active"})  # mako's place was in the other review


def test_what_waits_for_the_owner_is_not_taken_from_them(do):
    claim(do, "mako")
    verdict(do, "mako", "approve")
    said = do("assignee", "set", "WI-0001", "--who", "ada", "--step", "revise", code=EXIT_REFUSED)
    assert "merge.queued, which is for its owner" in said and follow(do, said) == "show WI-0001"


# ---------------------------------------------------------------------------
# Going quiet
# ---------------------------------------------------------------------------


def test_a_quiet_reviewer_drops_out_and_the_rest_decide(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    gone_quiet(do, "rose")
    assert "Fix" not in do("validate") and "szsdlc review update WI-0001" in do("validate")
    said = update(do)
    assert "rose dropped out" in said and "→ merge.queued" in said
    assert now(do) == ("merge.queued", {"mako": "approve"})


def test_a_quiet_reviewer_gives_their_place_to_another(do):
    claim(do, "mako", "rose")
    gone_quiet(do, "rose")
    claim(do, "cy")
    assert now(do)[1] == {"mako": "active", "cy": "active"}


def test_a_refusal_drops_nobody(do):
    claim(do, "mako", "rose")
    gone_quiet(do, "rose")
    verdict(do, "cy", "approve", code=EXIT_REFUSED)
    assert now(do)[1] == {"mako": "active", "rose": "active"}
    journal = (entities(do.project).by_text("WI-0001").home / "journal.md").read_text(encoding="utf-8")
    assert "dropped out" not in journal


def test_a_quiet_reviewer_does_not_come_back_with_the_item(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    gone_quiet(do, "rose")
    do("set", "WI-0001", "status=merge.queued")
    update(do, "--at", TWO)
    assert now(do) == ("review.queued", {"mako": "queued"})


def test_leaving_does_not_take_an_approval_out_of_the_record(do):
    claim(do, "mako")
    verdict(do, "mako", "approve")
    assert "mako approved it" in do("review", "leave", "WI-0001", "--who", "mako", code=EXIT_REFUSED)


def test_leaving_does_not_drop_a_request_for_changes(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "request-changes")
    err = do("review", "leave", "WI-0001", "--who", "mako", code=EXIT_REFUSED)
    assert "mako asked for changes" in err and "szsdlc review claim WI-0001 --who mako" in err
    verdict(do, "rose", "approve")
    assert now(do)[0] == "revise.queued"


def test_a_reviewer_may_leave_while_the_author_works_on_it(do):
    claim(do, "mako")
    verdict(do, "mako", "request-changes")
    do("review", "leave", "WI-0001", "--who", "mako")
    assert now(do) == ("revise.queued", {})


def test_ones_own_command_is_a_sign_of_life(do):
    claim(do, "mako")
    gone_quiet(do, "mako")
    verdict(do, "mako", "approve")
    assert now(do)[0] == "merge.queued"


# ---------------------------------------------------------------------------
# Showing, and configuring
# ---------------------------------------------------------------------------


def test_show(do):
    claim(do, "mako", "rose")
    verdict(do, "mako", "approve")
    shown = do("review", "show", "WI-0001")
    assert shown.splitlines()[0] == "WI-0001  review.active  1/1 approvals  author ada"
    assert "  mako  approve  seen " in shown and "  at a/b#1@1111111" in shown


@pytest.mark.parametrize("changes,says", [
    ({"review": {**STATES["review"], "phases": ["active"]}}, "review.phases"),
    ({"review": {**STATES["review"], "approvals": 3}}, "review.approvals"),
    ({"review": {**STATES["review"], "to": ["merge", "dropped"]}, "build": {
        **STATES["build"], "to": ["review", "revise", "dropped"]}}, "asks for changes"),
    ({"review": {**STATES["review"], "to": ["revise", "dropped"]}, "build": {
        **STATES["build"], "to": ["review", "merge", "dropped"]}}, "once it is approved"),
    ({"build": {**STATES["build"], "max_reviewers": 1}}, "build.max_reviewers"),
    ({"build": {**STATES["build"], "to": ["dropped"]}}, "no step with an assignee comes before it"),
    # The work is done in a step that does not know who does it, whoever had the step before.
    ({"build": {**STATES["build"], "to": ["execute"]}, "execute": {"to": ["review", "dropped"]}},
     "states.execute.phases: review follows it"),
    ({"build": {**STATES["build"], "phases": ["queued", "finished"]}}, "states.build.phases: review follows it"),
    # One way round a step that does know is enough to hide somebody.
    ({"hotfix": {"to": ["review", "dropped"]}}, "states.hotfix.phases: review follows it"),
])
def test_a_review_that_leads_nowhere_is_refused(make_project, changes, says):
    with pytest.raises(ConfigError) as excinfo:
        make_project(workflow(**changes))
    assert says in f"{excinfo.value.problem} {excinfo.value.fix}"


def test_a_review_field_that_cannot_hold_one_is_refused(make_project):
    config = workflow()
    config["entity_types"]["work_item"]["fields"] = {"reviews": {"type": "text"}}
    with pytest.raises(ConfigError) as excinfo:
        make_project(config)
    assert "fields.reviews.type" in f"{excinfo.value.problem} {excinfo.value.fix}"
