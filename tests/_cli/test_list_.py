"""szsdlc list: bounded, filtered listings."""

from __future__ import annotations

import json

import pytest

from szsdlc.errors import EXIT_BAD_INPUT

from .conftest import ids


# ---------------------------------------------------------------------------
# list
# ---------------------------------------------------------------------------
def test_list_filters_compose(run, world):
    _, output, _ = run("list", "--type", "work_item", "--tag", "valkey")
    assert {line.split()[0] for line in output.strip().splitlines()} == \
        {"WI-0001", "WI-0002"}

    _, output, _ = run("list", "--type", "work_item", "--tag", "tls")
    assert output.strip().split()[0] == "WI-0001"

    _, output, _ = run("list", "--status", "approved")
    assert len(output.strip().splitlines()) == 2


def test_list_by_parent(run, world):
    _, output, _ = run("list", "--parent", "EPIC-0001")
    assert len(output.strip().splitlines()) == 3


def test_uncovered_is_a_graph_query(run, world):
    """An approved requirement nobody has implemented is impossible to lose."""
    _, output, _ = run("list", "--uncovered")
    assert output.strip().split()[0] == "REQ-0002"


def test_unscheduled_excludes_terminal_and_non_schedulable(run, world):
    _, output, _ = run("list", "--unscheduled")
    listed = {line.split()[0] for line in output.strip().splitlines()}
    assert "REQ-0001" not in listed and "IDEA-0001" not in listed
    assert "EPIC-0001" in listed and "WI-0001" in listed


def test_a_tag_filter_normalizes_its_input(run, world):
    _, output, _ = run("list", "--tag", "  VALKEY  ")
    assert len(output.strip().splitlines()) == 2


def test_list_json_carries_the_declared_fields(run, world):
    _, output, _ = run("list", "--type", "requirement", "--json")
    listed = {e["id"]: e["fields"] for e in json.loads(output)}
    assert listed == {"REQ-0001": {"forced_reason": None, "opened": "2026-08-01"},
                      "REQ-0002": {"forced_reason": None, "opened": "2026-08-01"}}


def test_an_unknown_type_filter_lists_the_known_ones(run, world):
    code, _, err = run("list", "--type", "ticket")
    assert code == 5
    assert "work_item" in err


@pytest.mark.parametrize("argv,expected", [
    (["--step", "build"], [1, 2, 3]),
    (["--phase", "queued"], [2, 6]),
    (["--step", "build", "--phase", "finished"], [3]),
    (["--phase", "queued", "--assignee", "ada"], [2]),
    (["--step", "todo"], [5, 8]),  # a plain status is a step of its own
])
def test_list_by_step_and_phase(team, argv, expected):
    assert ids(team("list", *(team.at(a) for a in argv))) == expected


@pytest.mark.parametrize("option,known", [("--step", "design"), ("--phase", "active")])
def test_an_unknown_step_or_phase_is_refused(team, option, known):
    err = team("list", option, team.at(known) + "x", code=EXIT_BAD_INPUT)
    assert f"Fix: szsdlc list {option} {team.at(known)}" in err
