"""szsdlc next: actionable work, in roadmap order, unblocked."""

from __future__ import annotations

import json

import pytest

from szsdlc.cli import main
from szsdlc.errors import EXIT_BAD_INPUT
from szsdlc.roadmap import Roadmap

from .conftest import entities, ids


# ---------------------------------------------------------------------------
# next
# ---------------------------------------------------------------------------
def test_next_draws_only_from_actionable_types(run, world):
    _, output, _ = run("next")
    listed = {line.split()[0] for line in output.strip().splitlines()}
    # Epics, requirements and ideas are not work.
    assert listed <= {"SPK-0001", "WI-0001", "WI-0002"}
    assert "EPIC-0001" not in listed and "REQ-0001" not in listed


def test_next_hides_blocked_work(run, world):
    """WI-0002 depends on WI-0001, which is still executing."""
    _, output, _ = run("next")
    assert "WI-0002" not in output
    assert "WI-0001" in output


def test_next_shows_work_once_its_dependency_is_terminal(run, world, project):
    entity = entities(project).by_text("WI-0001")
    entity.set_status("dropped")
    entity.save()
    _, output, _ = run("next")
    assert "WI-0002" in output


def test_next_follows_roadmap_order_not_a_per_entity_field(run, world, project):
    roadmap = Roadmap.load(project, "roadmap")
    roadmap.place("WI-0001", "later")
    roadmap.place("SPK-0001", "now")
    roadmap.save()

    _, output, _ = run("next")
    listed = [line.split()[0] for line in output.strip().splitlines()]
    assert listed.index("SPK-0001") < listed.index("WI-0001")


def test_next_can_be_filtered_by_horizon_and_parent(run, world, project):
    roadmap = Roadmap.load(project, "roadmap")
    roadmap.place("SPK-0001", "now")
    roadmap.place("WI-0001", "later")
    roadmap.save()

    _, output, _ = run("next", "--horizon", "now")
    assert output.strip().split()[0] == "SPK-0001"
    assert "WI-0001" not in output

    _, output, _ = run("next", "--parent", "EPIC-0001")
    assert "SPK-0001" in output and "WI-0001" in output


# ---------------------------------------------------------------------------
# next --who (WI-0137)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("who,review,expected", [
    ("ada", False, [1, 2, 5, 9]),  # what they have, then what an assignee can take
    ("cy", False, [5, 9]),
    ("mako", True, [4, 3]),        # the review they have started, then the one open to them
    ("bob", True, [3]),            # not their own work
    ("ada", True, [4]),
    ("rose", True, [7, 3, 4]),
])
def test_next_says_what_somebody_should_do(team, who, review, expected):
    assert ids(team("next", "--who", who, *(["--review"] if review else []))) == expected


def test_unassigned_is_what_an_assignee_can_take(team):
    assert ids(team("next", "--unassigned")) == [5, 9]
    assert ids(team("list", "--unassigned")) == [5, 8, 9]  # blocked is still nobody's


def test_next_shows_what_one_has_and_what_is_up_for_review_though_blocked(team):
    for ref in ("WI-0002", "WI-0003", "WI-0009"):
        team("link", ref, "depends_on", "WI-0001")
    assert ids(team("next", "--who", "ada")) == [1, 2, 5]
    assert ids(team("next", "--who", "mako", "--review")) == [4, 3]


def test_nobody_is_offered_the_review_of_what_they_executed(team):
    """bob designed it and ada built it."""
    team("assignee", "set", "WI-0009", "--who", "ada", "--step", team.at("build"))
    team("set", "WI-0009", f"status={team.at('build.finished')}")
    offered = {who: 9 in ids(team("next", "--who", who, "--review")) for who in ("ada", "bob", "mako")}
    assert offered == {"ada": False, "bob": True, "mako": True}


def test_a_finished_review_is_no_longer_the_reviewers_to_do(team):
    team("review", "verdict", "WI-0007", "approve", "--who", "rose", "--at", "a/b#7@1111111")
    assert 7 not in ids(team("next", "--who", "rose", "--review"))
    assert 7 in ids(team("next", "--who", "cy", "--review"))


def test_a_quiet_reviewer_keeps_no_place(team):
    item = entities(team.project).by_text("WI-0007")
    item.doc.set("reviews", [dict(r, seen="2020-01-01T00:00Z") if r["who"] == "cy" else dict(r)
                             for r in item.field("reviews")])
    item.save()
    assert 7 in ids(team("next", "--who", "mako", "--review"))
    team("review", "claim", "WI-0007", "--who", "mako")  # as it says


def test_work_that_comes_back_is_for_those_who_reviewed_it(team):
    team("review", "verdict", "WI-0007", "request-changes", "--who", "rose", "--at", "a/b#7@1111111")
    team("review", "verdict", "WI-0007", "approve", "--who", "cy", "--at", "a/b#7@1111111")
    assert ids(team("next", "--who", "bob"))[0] == 7  # theirs to revise
    assert 7 not in ids(team("next", "--who", "rose", "--review"))
    team("set", "WI-0007", f"status={team.at('revise.active')}")
    team("set", "WI-0007", f"status={team.at('review.queued')}")
    assert ids(team("next", "--who", "rose", "--review"))[0] == 7
    assert 7 not in ids(team("next", "--who", "mako", "--review"))


def test_next_json_says_the_step_the_phase_and_who_reviews(team):
    row = json.loads(team("next", "--who", "mako", "--review", "--json"))[0]
    assert (row["step"], row["phase"], row["reviewers"]) == (team.at("review"), "active", ["mako"])


def test_next_who_is_not_combined_with_a_filter(team):
    assert "--who" in team("next", "--who", "ada", "--unassigned", code=EXIT_BAD_INPUT)


def test_next_review_needs_a_step_for_reviewers(run, world):
    code, _, err = run("next", "--review")
    assert code == EXIT_BAD_INPUT and "holder: reviewers" in err


def test_what_cannot_be_assigned_is_not_free_to_take(make_project, capsys):
    project = make_project({"entity_types": {"spike": {"fields": {"assignee": None}}}})
    main(["-C", str(project.root), "new", "spike", "--title", "Look"])
    capsys.readouterr()
    for argv in (["--who", "ada"], ["--unassigned"]):
        assert main(["-C", str(project.root), "next", *argv]) == 0
        assert capsys.readouterr().out == ""


def test_one_review_after_another(make_project, capsys):
    """A place in the first review is none in the second."""
    two = {"phases": ["queued", "active"], "holder": "reviewers", "max_reviewers": 1}
    project = make_project({"entity_types": {"work_item": {"workflow": {"initial": "build", "states": {
        "_replace": True, "build": {"phases": ["active", "finished"], "to": ["review", "dropped"]},
        "review": {**two, "to": ["revise", "audit", "dropped"]}, "audit": {**two, "to": ["revise", "done", "dropped"]},
        "revise": {"phases": ["active"], "to": ["review", "dropped"], "holder": "author"},
        "done": {"terminal": True}, "dropped": {"terminal": True, "abandoned": True}}}}},
        "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "build"}}}})

    def do(*argv):
        assert main(["-C", str(project.root), *argv]) == 0, capsys.readouterr().err
        return capsys.readouterr().out

    do("new", "work_item", "--title", "Widget")
    do("assignee", "set", "WI-0001", "--who", "ada")
    do("set", "WI-0001", "status=build.finished")
    do("schedule", "WI-0001", "--horizon", "now")
    do("review", "claim", "WI-0001", "--who", "mako")
    assert ids(do("next", "--who", "rose", "--review")) == []
    do("review", "verdict", "WI-0001", "approve", "--who", "mako", "--at", "a/b#1@1111111")
    row = json.loads(do("next", "--who", "rose", "--review", "--json"))[0]
    assert (row["status"], row["reviewers"]) == ("audit.queued", [])
    do("review", "claim", "WI-0001", "--who", "rose")
    assert ids(do("next", "--who", "mako", "--review")) == []


@pytest.fixture
def small(make_project, capsys):
    """WI-0001, not scheduled, in a workflow with one place to review."""
    three = ["queued", "active", "finished"]
    project = make_project({"entity_types": {"work_item": {"workflow": {"initial": "groom", "states": {
        "_replace": True, "groom": {"phases": three, "to": ["build", "dropped"]},
        "build": {"phases": three, "to": ["review", "dropped"]},
        "review": {"phases": three[:2], "holder": "reviewers", "max_reviewers": 1, "to": ["revise", "done", "dropped"]},
        "revise": {"phases": three, "to": ["review", "dropped"], "holder": "author"},
        "done": {"terminal": True}, "dropped": {"terminal": True, "abandoned": True}}}}},
        "roadmaps": {"roadmap": {"requires_scheduling": {"work_item": "groom"}}}})

    def do(*argv):
        assert main(["-C", str(project.root), *argv]) == 0, capsys.readouterr().err
        return capsys.readouterr().out

    do("new", "work_item", "--title", "Widget")
    return do


@pytest.mark.parametrize("asking", [["--who", "ada"], ["--unassigned"]])
def test_what_must_be_scheduled_first_is_not_free_to_take(small, asking):
    assert ids(small("next", *asking)) == [1]  # to groom
    small("assignee", "set", "WI-0001", "--who", "bob")
    small("set", "WI-0001", "status=groom.finished")
    assert ids(small("next", *asking)) == [] and ids(small("next")) == [1]
    small("schedule", "WI-0001", "--horizon", "now")
    assert ids(small("next", *asking)) == [1]
    small("assignee", "set", "WI-0001", "--who", "ada")  # as it says


def test_a_reviewer_who_makes_the_changes_keeps_the_place(small):
    small("assignee", "set", "WI-0001", "--who", "bob")
    small("set", "WI-0001", "status=groom.finished")
    small("schedule", "WI-0001", "--horizon", "now")
    small("assignee", "set", "WI-0001", "--who", "bob", "--step", "build")
    small("set", "WI-0001", "status=build.finished")
    small("review", "claim", "WI-0001", "--who", "mako")
    small("review", "verdict", "WI-0001", "request-changes", "--who", "mako", "--at", "a/b#1@1111111")
    small("assignee", "clear", "WI-0001", "--who", "bob")
    small("assignee", "set", "WI-0001", "--who", "mako")
    small("set", "WI-0001", "status=revise.finished")
    assert ids(small("next", "--who", "rose", "--review")) == []
    assert ids(small("next", "--who", "mako", "--review")) == [1]
    small("review", "claim", "WI-0001", "--who", "mako")  # as it says


# ---------------------------------------------------------------------------
# startable (WI-0133)
# ---------------------------------------------------------------------------
def startable(output: str) -> dict[int, bool]:
    return {int(row["id"].rpartition("-")[2]): row["startable"] for row in json.loads(output)}


def test_next_marks_what_can_be_started_in_a_workflow_with_phases(team):
    """Not what somebody has, nor what waits for a reviewer or the owner."""
    marked = startable(team("next", "--json"))
    assert {n for n, can in marked.items() if can} == {5, 9}
    assert {1, 2, 3, 4, 6, 7} <= set(marked) and 8 not in marked  # blocked
    shown = team("next", "--who", "ada").splitlines()
    assert [line.endswith("(startable)") for line in shown] == [False, False, True, True]


def test_a_review_is_startable_for_whoever_it_is_open_to(team):
    assert startable(team("next", "--who", "mako", "--review", "--json")) == {4: False, 3: True}


def test_what_went_quiet_can_be_started_and_what_was_let_go_too(team):
    item = entities(team.project).by_text("WI-0001")
    item.doc.set("assignee_seen", "2020-01-01T00:00Z")
    item.save()
    assert startable(team("next", "--who", "bob", "--json"))[1]
    team("assignee", "clear", "WI-0001", "--who", "ada")
    assert startable(team("next", "--who", "bob", "--json"))[1]


def test_grooming_is_not_yet_startable_and_scheduling_makes_it_so(small):
    small("assignee", "set", "WI-0001", "--who", "ada")
    small("assignee", "clear", "WI-0001", "--who", "ada")
    assert startable(small("next", "--json")) == {1: False}
    small("assignee", "set", "WI-0001", "--who", "ada")
    small("set", "WI-0001", "status=groom.finished")
    assert startable(small("next", "--json")) == {1: False}
    small("schedule", "WI-0001", "--horizon", "now")
    assert startable(small("next", "--json")) == {1: True}
    assert ids(small("next", "--who", "ada")) == [1]
    small("assignee", "set", "WI-0001", "--who", "ada")  # as it says


@pytest.mark.parametrize("status,scheduled,can", [
    ("idea", True, False), ("groomed", True, False), ("ready", False, False),
    ("ready", True, True), ("designed", True, True),
])
def test_startable_in_a_workflow_without_phases(make_project, write_entity, capsys, status, scheduled, can):
    project = make_project()
    write_entity("work_item", 1, f"title: Widget\nstatus: {status}\nopened: 2026-08-01\n")
    if scheduled:
        roadmap = Roadmap.load(project, "roadmap")
        roadmap.place("WI-0001", "now")
        roadmap.save()
    assert main(["-C", str(project.root), "next", "--json"]) == 0
    assert startable(capsys.readouterr().out) == {1: can}


def test_show_json_says_when_its_type_must_be_scheduled(run, world):
    _, output, _ = run("show", "WI-0001", "--json")
    assert json.loads(output)["requires_scheduling"] == {"roadmap": "ready"}
    _, output, _ = run("show", "REQ-0001", "--json")
    assert json.loads(output)["requires_scheduling"] == {}
