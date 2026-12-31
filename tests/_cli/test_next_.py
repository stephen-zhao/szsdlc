"""szsdlc next: actionable work, in roadmap order, unblocked."""

from __future__ import annotations

import json

import pytest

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
