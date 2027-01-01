"""Who holds an item, in a workflow whose steps have phases (WI-0135)."""

from __future__ import annotations

import datetime as dt

import pytest

from szsdlc.cli import main
from szsdlc.errors import EXIT_BAD_INPUT, EXIT_INVALID, EXIT_REFUSED

from .conftest import entities

WORKFLOW = {
    "initial": "open",
    "states": {
        "_replace": True,
        "open": {"to": ["design", "build", "dropped"]},
        "design": {"phases": ["queued", "active", "finished"], "to": ["build", "dropped"],
                   "requires_artifact": ["design.md"]},
        "build": {"phases": ["queued", "active", "finished"], "to": ["review", "dropped"]},
        "review": {"phases": ["queued", "active"], "to": ["revise", "merge", "dropped"], "holder": "reviewers"},
        "revise": {"phases": ["queued", "active"], "to": ["review", "dropped"], "holder": "author"},
        "merge": {"phases": ["queued"], "to": ["done", "dropped"], "holder": "owner"},
        "done": {"terminal": True},
        "dropped": {"terminal": True, "abandoned": True},
    }}


@pytest.fixture
def project(make_project):
    return make_project({"entity_types": {"work_item": {"workflow": WORKFLOW}},
                         "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "design"}}}})


@pytest.fixture
def do(project, capsys, monkeypatch):
    monkeypatch.delenv("SZSDLC_AGENT", raising=False)

    def invoke(*argv: str, code: int = 0) -> str:
        found = main(["-C", str(project.root), *argv])
        captured = capsys.readouterr()
        assert found == code, captured.err or captured.out
        return (captured.out + captured.err).strip()

    invoke("new", "work_item", "--title", "Widget")
    return invoke


def now(project):
    entity = entities(project).by_text("WI-0001")
    return entity.status, entity.field("assignee"), entity.field("finished_by")


def take(do, who, *more, **kw):
    return do("assignee", "set", "WI-0001", "--who", who, *more, **kw)


@pytest.fixture
def built(do, project):
    """Built by ada, waiting for a review."""
    take(do, "ada", "--step", "build")
    do("set", "WI-0001", "status=build.finished")
    assert now(project) == ("build.finished", None, "ada")


# ---------------------------------------------------------------------------
# Taking and giving
# ---------------------------------------------------------------------------


def test_taking_it_for_yourself_starts_it(do, project):
    assert take(do, "ada", "--step", "design") == "WI-0001: assigned to ada, status open → design.active"
    assert now(project)[:2] == ("design.active", "ada")
    assert take(do, "ada") == ""  # a heartbeat, as ever


def test_giving_it_to_someone_queues_it_until_they_start(do, project):
    take(do, "ada", "--step", "design", "--queue")
    assert now(project)[:2] == ("design.queued", "ada")
    assert "assigned to ada" in take(do, "bob", code=EXIT_REFUSED)
    assert take(do, "ada") == "WI-0001: status design.queued → design.active"


def test_the_giver_is_not_recorded_as_where_the_work_is(do, project, monkeypatch):
    monkeypatch.setenv("SZSDLC_SESSION", "the-giver")
    take(do, "ada", "--step", "design", "--queue")
    entity = entities(project).by_text("WI-0001")
    assert entity.field("assignee_session") is None and entity.field("assignee_seen") is None


def test_putting_ones_own_work_back_says_nothing_of_where_it_was(do, project):
    take(do, "ada", "--step", "design", "--session", "s1", "--branch", "b1")
    take(do, "ada", "--queue")
    item = entities(project).by_text("WI-0001")
    assert (item.status, item.field("assignee")) == ("design.queued", "ada")
    assert [item.field(f"assignee_{name}") for name in ("seen", "session", "worktree", "branch")] == [None] * 4


def test_the_step_is_asked_for_when_there_is_more_than_one(do, project):
    err = take(do, "ada", code=EXIT_BAD_INPUT)
    assert "design, build" in err and "--step design" in err
    assert now(project)[:2] == ("open", None)


@pytest.mark.parametrize("step,code,says", [
    ("nonsense", EXIT_BAD_INPUT, "not a step"),
    ("done", EXIT_BAD_INPUT, "not a step"),
    ("review", EXIT_REFUSED, "for its reviewers"),
    ("merge", EXIT_REFUSED, "for the owner"),
])
def test_a_step_that_cannot_be_assigned_is_refused(do, project, step, code, says):
    assert says in take(do, "ada", "--step", step, code=code)
    assert now(project)[:2] == ("open", None)


def test_the_move_obeys_the_workflow(do, project):
    take(do, "ada", "--step", "design")
    assert "design.md is missing" in take(do, "ada", "--step", "build", code=EXIT_REFUSED)
    assert now(project) == ("design.active", "ada", None)
    (entities(project).by_text("WI-0001").home / "design.md").write_text("x\n", encoding="utf-8")
    assert "must be scheduled" in take(do, "ada", "--step", "build", code=EXIT_REFUSED)
    assert now(project) == ("design.active", "ada", None)


# ---------------------------------------------------------------------------
# Finishing
# ---------------------------------------------------------------------------


def test_finishing_releases_it(do, project):
    take(do, "ada", "--step", "build")
    assert "released (was ada)" in do("set", "WI-0001", "status=build.finished")
    assert now(project) == ("build.finished", None, "ada")


def test_carrying_straight_on_keeps_it(do, project):
    take(do, "ada", "--step", "design")
    (entities(project).by_text("WI-0001").home / "design.md").write_text("x\n", encoding="utf-8")
    do("set", "WI-0001", "status=design.finished")
    do("schedule", "WI-0001", "--horizon", "now")
    take(do, "ada", "--step", "design", code=EXIT_REFUSED)  # it is finished
    assert take(do, "ada").endswith("design.finished → build.active")

    # In one go, from `active`, which finishes the step on the way.
    do("set", "WI-0001", "status=design.active", "--force", "--reason", "one more thing")
    assert take(do, "ada", "--step", "build") == "WI-0001: status design.active → build.active"
    assert now(project) == ("build.active", "ada", "ada")


def test_someone_elses_step_is_not_finished_for_them(do, project):
    take(do, "ada", "--step", "design")
    do("assignee", "clear", "WI-0001", "--who", "ada")
    assert "take it there before" in take(do, "bob", "--step", "build", code=EXIT_REFUSED)


@pytest.mark.usefixtures("built")
def test_the_author_is_remembered_and_gets_it_back(do, project):
    assert "no step after it is an assignee's" in take(do, "bob", code=EXIT_REFUSED)
    do("review", "claim", "WI-0001", "--who", "mako")
    assert now(project) == ("review.active", None, "ada")
    assert "assigned to ada, its author" in do("review", "verdict", "WI-0001", "request-changes", "--who", "mako",
                                                "--at", "a/b#1@1111111")
    assert now(project) == ("revise.queued", "ada", "ada")
    take(do, "ada")
    assert "released (was ada)" in do("set", "WI-0001", "status=review.queued")
    assert now(project) == ("review.queued", None, "ada")


# ---------------------------------------------------------------------------
# Phases and holders agree
# ---------------------------------------------------------------------------


def test_a_phase_that_needs_a_holder_is_not_entered_without_one(do, project):
    err = do("set", "WI-0001", "status=build.active", code=EXIT_REFUSED)
    assert "nobody holds it" in err
    assert "Fix: szsdlc assignee set WI-0001 --who <name> --step build" in err


def test_a_forced_move_goes_through_and_says_who_is_missing(do, project):
    take(do, "ada", "--step", "build")
    do("set", "WI-0001", "status=build.finished")
    assert "nobody holds it" in do("set", "WI-0001", "status=build.active", "--force", "--reason", "reopened")
    assert "is build.active but nobody holds it" in do("validate", code=EXIT_INVALID)  # and unscheduled
    take(do, "bob")
    assert now(project) == ("build.active", "bob", "ada")  # going back finished nothing


def test_an_item_held_where_nobody_has_it_is_reported(do, project):
    """Two clones of an older szsdlc could leave it so, and so can an edit by hand."""
    take(do, "ada", "--step", "build")
    do("set", "WI-0001", "status=build.finished")
    assert "assigned to" not in do("validate", code=EXIT_INVALID)
    entity = entities(project).by_text("WI-0001")
    entity.set_field("assignee", "carol d")
    entity.save()
    assert ("is build.finished, where nobody holds it, but it is assigned to carol d — "
            "szsdlc assignee clear WI-0001 --who 'carol d'") in do("validate", code=EXIT_INVALID)
    do("assignee", "clear", "WI-0001", "--who", "carol d")
    assert now(project)[:2] == ("build.finished", None)


def given_long_ago(project, assignee_seen=False):
    entity = entities(project).by_text("WI-0001")
    old = dt.datetime.now(dt.UTC) - dt.timedelta(days=3)
    entity.set_field("assigned", old.date())
    if assignee_seen:
        entity.set_field("assignee_seen", old.strftime("%Y-%m-%dT%H:%MZ"))
    entity.save()


@pytest.mark.parametrize("queue,stale", [([], True), (["--queue"], False)])
def test_only_an_active_item_goes_stale(do, project, queue, stale):
    take(do, "ada", "--step", "build", *queue)
    given_long_ago(project, assignee_seen=True)
    assert ("(stale)" in do("assignee", "show", "WI-0001")) is stale
    take(do, "bob", code=0 if stale else EXIT_REFUSED)


def test_a_suggested_move_names_a_way_to_hold_it(do, project):
    err = do("schedule", "WI-0001", "--horizon", "now", code=EXIT_REFUSED)
    assert "Fix: szsdlc assignee set WI-0001 --who <name> --step design" in err


def test_starting_what_one_was_given_is_a_sign_of_life(do, project):
    take(do, "ada", "--step", "design", "--queue")
    given_long_ago(project)
    do("set", "WI-0001", "status=design.active")
    assert "(stale)" not in do("assignee", "show", "WI-0001")
    take(do, "bob", code=EXIT_REFUSED)


@pytest.mark.parametrize("phases", [["queued", "active"], ["active"]])
def test_an_author_who_gets_it_back_is_heard_from_when_it_is_active(make_project, capsys, phases):
    states = {**WORKFLOW["states"], "revise": {**WORKFLOW["states"]["revise"], "phases": phases}}
    project = make_project({"entity_types": {"work_item": {"workflow": {**WORKFLOW, "states": states}}},
                            "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "design"}}}})

    def do(*argv):
        assert main(["-C", str(project.root), *argv]) == 0, capsys.readouterr().err

    do("new", "work_item", "--title", "Widget")
    do("assignee", "set", "WI-0001", "--who", "ada", "--step", "build")
    for status in ("build.finished", "review.queued", *(f"revise.{phase}" for phase in phases)):
        do("set", "WI-0001", f"status={status}", "--force", "--reason", "x")
    item = entities(project).by_text("WI-0001")
    assert (item.status, item.field("assignee")) == ("revise.active", "ada") and item.field("assignee_seen")


def test_refining_remembers_who_had_the_idea(make_project, capsys):
    project = make_project({"entity_types": {"idea": {
        "fields": {"assignee": {"type": "string"}, "finished_by": {"type": "string"}},
        "workflow": {"initial": "look", "states": {
            "_replace": True, "look": {"phases": ["queued", "active"], "to": ["refined", "dropped"]},
            "refined": {"terminal": True}, "dropped": {"terminal": True, "abandoned": True}}}}}})
    for argv in (["capture", "A thought"], ["assignee", "set", "IDEA-0001", "--who", "ada"],
                 ["refine", "IDEA-0001", "--into", "work_item"]):
        assert main(["-C", str(project.root), *argv]) == 0, capsys.readouterr().err
    idea = entities(project).by_text("IDEA-0001")
    assert (idea.status, idea.field("assignee"), idea.field("finished_by")) == ("refined", None, "ada")


def test_ticked_tasks_are_only_questioned_while_someone_should_still_move_it(team):
    """Once built it waits for a review or a merge, where all of them ticked is right."""
    def questioned():
        return [n for n in range(1, 10) if f"WI-000{n}  every task is ticked" in team("validate")]

    for home in (team.project.root / "work-items").iterdir():
        (home / "plan.md").write_text("- [x] it\n", encoding="utf-8")
    team("render")
    assert questioned() == [1, 2, 5, 8, 9]  # not 3, 4, 6 and 7: made, in review, approved
