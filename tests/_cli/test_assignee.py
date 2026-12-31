"""szsdlc assignee: a lock on an item, with a heartbeat, and race-safe on git."""

from __future__ import annotations

import datetime as dt
import json
import shlex

import pytest

from szsdlc._cli import assignee as cli
from szsdlc.errors import EXIT_BAD_INPUT, EXIT_REFUSED
from szsdlc.ops import assignee as assignee_ops

from .conftest import entities


@pytest.fixture(autouse=True)
def nobody(monkeypatch):
    """No ambient identity: every test says who it is."""
    for name in ("SZSDLC_AGENT", "SZSDLC_SESSION"):
        monkeypatch.delenv(name, raising=False)


def held(project, ref="WI-0001"):
    entity = entities(project).by_text(ref)
    return {name: entity.field(name) for name in (
        "assignee", "assigned", "assignee_seen", "assignee_session",
        "assignee_worktree", "assignee_branch")}


def journal(project, ref="WI-0001"):
    return entities(project).by_text(ref).read_artifact("journal.md") or ""


# ---------------------------------------------------------------------------
# Taking, and seeing who holds
# ---------------------------------------------------------------------------


def test_set_takes_an_unassigned_item_and_says_so(run, ready, project):
    code, out, err = run("assignee", "set", "WI-0001", "--who", "ana",
                         "--session", "s1", "--worktree", "/w", "--branch", "b")
    assert (code, err) == (0, "")
    assert out == "WI-0001: assigned to ana\n"
    fields = held(project)
    assert fields["assignee"] == "ana"
    assert fields["assigned"] == dt.date.today()
    assert fields["assignee_seen"].endswith("Z")
    assert (fields["assignee_session"], fields["assignee_worktree"],
            fields["assignee_branch"]) == ("s1", "/w", "b")
    assert "assigned to ana" in journal(project)


def test_show_says_who_where_and_since(run, ready):
    run("assignee", "set", "WI-0001", "--who", "ana", "--branch", "b")
    code, out, _ = run("assignee", "show", "WI-0001")
    assert code == 0
    assert out.startswith(f"WI-0001  ana  since {dt.date.today().isoformat()}  seen ")
    assert "branch b" in out


def test_show_json_carries_the_whole_assignment(run, ready):
    run("assignee", "set", "WI-0001", "--who", "ana")
    _, out, _ = run("assignee", "show", "WI-0001", "--json")
    shown = json.loads(out)
    assert shown["assignee"] == "ana" and shown["stale"] is False


def test_an_unassigned_item_shows_as_such(run, ready):
    assert run("assignee", "show", "WI-0001")[1] == "WI-0001  unassigned\n"


def test_the_holder_setting_again_is_a_silent_heartbeat(run, ready, project, monkeypatch):
    clock = [dt.datetime(2026, 12, 25, 9, 0, tzinfo=dt.UTC)]
    monkeypatch.setattr(assignee_ops, "_now", lambda: clock[0])
    run("assignee", "set", "WI-0001", "--who", "ana")
    assert held(project)["assignee_seen"] == "2026-12-25T09:00Z"
    clock[0] = dt.datetime(2026, 12, 25, 9, 10, tzinfo=dt.UTC)
    code, out, _ = run("assignee", "set", "WI-0001", "--who", "ana", "--branch", "later")
    assert (code, out) == (0, "")
    assert held(project)["assignee_seen"] == "2026-12-25T09:10Z"
    assert held(project)["assignee_branch"] == "later"
    assert journal(project).count("assigned to ana") == 1


def test_someone_elses_live_assignment_is_refused_with_the_holder(run, ready, project):
    run("assignee", "set", "WI-0001", "--who", "ana", "--branch", "feat")
    code, _, err = run("assignee", "set", "WI-0001", "--who", "bo")
    assert code == EXIT_REFUSED
    assert "assigned to ana (branch feat)" in err
    assert "--unassigned" in err
    assert held(project)["assignee"] == "ana"


def test_a_stale_assignment_is_taken_over_and_journaled(run, ready, project):
    run("assignee", "set", "WI-0001", "--who", "ana", "--branch", "old")
    entity = entities(project).by_text("WI-0001")
    entity.set_field("assignee_seen", "2020-01-01T00:00Z")
    entity.save()

    code, out, _ = run("assignee", "set", "WI-0001", "--who", "bo")
    assert code == 0
    assert out == "WI-0001: assigned to bo, taking over from ana (stale)\n"
    fields = held(project)
    assert fields["assignee"] == "bo"
    assert fields["assignee_branch"] is None  # nothing of ana's is kept
    assert "taking over from ana" in journal(project)


def test_zero_hours_means_never_stale(run, ready, project):
    config = project.root / ".szsdlc" / "config.yml"
    config.write_text("assignee_stale_after_hours: 0\n")
    run("assignee", "set", "WI-0001", "--who", "ana")
    entity = entities(project).by_text("WI-0001")
    entity.set_field("assignee_seen", "2020-01-01T00:00Z")
    entity.save()
    assert run("assignee", "set", "WI-0001", "--who", "bo")[0] == EXIT_REFUSED


def test_who_defaults_to_the_agent_variable(run, ready, project, monkeypatch):
    monkeypatch.setenv("SZSDLC_AGENT", "session-42")
    monkeypatch.setenv("SZSDLC_SESSION", "s42")
    run("assignee", "set", "WI-0001")
    assert held(project)["assignee"] == "session-42"
    assert held(project)["assignee_session"] == "s42"


def test_an_agent_must_say_who_it_is_and_never_acts_as_the_git_user(run, ready, project, monkeypatch):
    monkeypatch.setattr(cli, "_git", lambda *args: "Sam Person")
    monkeypatch.setenv("CLAUDECODE", "1")
    code, _, err = run("assignee", "set", "WI-0001")
    assert code == EXIT_BAD_INPUT and held(project)["assignee"] is None
    assert "say who you are" in err and "szsdlc assignee set WI-0001 --who <name>" in err

    assert run("assignee", "set", "WI-0001", "--who", "ana")[0] == 0
    code, _, err = run("assignee", "clear", "WI-0001")
    assert code == EXIT_BAD_INPUT and held(project)["assignee"] == "ana"
    assert "szsdlc assignee clear WI-0001 --who <name>" in err
    monkeypatch.setenv("SZSDLC_AGENT", "ana")
    assert run("assignee", "clear", "WI-0001")[0] == 0


def test_a_person_at_a_terminal_acts_as_their_git_user(run, ready, project, monkeypatch):
    monkeypatch.setattr(cli, "_git", lambda *args: "Sam Person")
    assert run("assignee", "set", "WI-0001")[0] == 0
    assert held(project)["assignee"] == "Sam Person"


def test_a_suggested_rerun_keeps_the_name_whatever_is_in_it(run, ready):
    name = 'Sam "$HOME" Person'
    run("assignee", "set", "WI-0001", "--who", "ana")
    _, _, err = run("assignee", "clear", "WI-0001", "--who", name)
    fix = next(line for line in err.splitlines() if line.startswith("Fix: "))
    assert shlex.split(fix)[2:7] == ["assignee", "clear", "WI-0001", "--who", name]


def test_a_type_that_declares_no_assignee_is_refused(run, project):
    run("new", "requirement", "--title", "R")
    code, _, err = run("assignee", "set", "REQ-0001", "--who", "ana")
    assert code == EXIT_BAD_INPUT
    assert "declares no assignee field" in err


def test_a_finished_item_cannot_be_taken(run, seeded):
    run("set", "WI-0001", "status=dropped")
    code, _, err = run("assignee", "set", "WI-0001", "--who", "ana")
    assert code == EXIT_REFUSED and "nothing left to take" in err


@pytest.mark.parametrize("field", ["assignee", "assigned", "assignee_seen", "finished_by"])
def test_set_cannot_write_round_the_lock(run, ready, field):
    code, _, err = run("set", "WI-0001", f"{field}=x")
    assert code == EXIT_BAD_INPUT
    assert "szsdlc assignee set WI-0001" in err


# ---------------------------------------------------------------------------
# Letting go
# ---------------------------------------------------------------------------


def test_the_holder_clears_their_own(run, ready, project):
    run("assignee", "set", "WI-0001", "--who", "ana")
    code, out, _ = run("assignee", "clear", "WI-0001", "--who", "ana")
    assert (code, out) == (0, "WI-0001: unassigned (was ana)\n")
    assert all(value is None for value in held(project).values())


def test_clearing_someone_elses_needs_force_and_a_reason(run, ready, project):
    run("assignee", "set", "WI-0001", "--who", "ana")
    code, _, err = run("assignee", "clear", "WI-0001", "--who", "bo")
    assert code == EXIT_REFUSED and "--force" in err
    code, _, err = run("assignee", "clear", "WI-0001", "--who", "bo", "--force")
    assert code == EXIT_BAD_INPUT and "needs a reason" in err
    assert held(project)["assignee"] == "ana"

    code, _, _ = run("assignee", "clear", "WI-0001", "--who", "bo", "--force",
                     "--reason", "ana's session died")
    assert code == 0
    assert held(project)["assignee"] is None
    assert "unassigned (was ana), by bo: ana's session died" in journal(project)


def test_a_reason_without_force_is_refused(run, ready):
    code, _, err = run("assignee", "clear", "WI-0001", "--who", "ana", "--reason", "r")
    assert code == EXIT_BAD_INPUT and "no --force" in err


def test_reaching_a_terminal_status_clears_it(run, ready, project):
    run("assignee", "set", "WI-0001", "--who", "ana")
    code, out, _ = run("set", "WI-0001", "status=dropped")
    assert code == 0
    assert "unassigned (was ana)" in out
    assert held(project)["assignee"] is None


# ---------------------------------------------------------------------------
# next and list
# ---------------------------------------------------------------------------


@pytest.fixture
def two_ready(run, ready):
    run("new", "work_item", "--title", "Second")
    for status in ("groomed", "ready"):
        run("set", "WI-0002", f"status={status}")
    run("assignee", "set", "WI-0001", "--who", "ana")
    return ready


def test_next_shows_the_holder(run, two_ready):
    out = run("next")[1]
    assert "@ana" in next(line for line in out.splitlines() if line.startswith("WI-0001"))
    rows = {r["id"]: r for r in json.loads(run("next", "--json")[1])}
    assert rows["WI-0001"]["assignee"] == "ana" and rows["WI-0002"]["assignee"] is None


def test_next_unassigned_skips_held_items(run, two_ready):
    out = run("next", "--unassigned")[1]
    assert "WI-0002" in out and "WI-0001" not in out


def test_next_assignee_finds_ones_own(run, two_ready):
    out = run("next", "--assignee", "ana")[1]
    assert "WI-0001" in out and "WI-0002" not in out


def test_next_unassigned_includes_stale_ones(run, two_ready, project):
    entity = entities(project).by_text("WI-0001")
    entity.set_field("assignee_seen", "2020-01-01T00:00Z")
    entity.save()
    out = run("next", "--unassigned")[1]
    line = next(line for line in out.splitlines() if line.startswith("WI-0001"))
    assert line.endswith("@ana (stale)")


def test_list_filters_by_assignee(run, two_ready):
    assert [r["id"] for r in json.loads(run("list", "--assignee", "ana", "--json")[1])] \
        == ["WI-0001"]
    unassigned = [r["id"] for r in json.loads(run("list", "--unassigned", "--json")[1])]
    assert "WI-0002" in unassigned and "WI-0001" not in unassigned
    assert "EPIC-0001" not in unassigned  # epics declare no assignee


def test_an_assignment_with_no_timestamp_never_goes_stale(run, project):
    from szsdlc.ops.assignee import is_stale

    run("new", "work_item", "--title", "T")
    entity = entities(project).by_text("WI-0001")
    entity.set_field("assignee", "ana")
    assert not is_stale(entity, 24)


def test_a_required_assignment_field_is_refused(run, project):
    config = project.root / ".szsdlc" / "config.yml"
    config.write_text("entity_types:\n  work_item:\n    fields:\n"
                      "      assigned:\n        type: date\n        required: true\n")
    run("new", "work_item", "--title", "T")
    code, _, err = run("assignee", "set", "WI-0001", "--who", "ana")
    assert code == EXIT_BAD_INPUT and "required" in err


def test_a_stale_precondition_is_refused(run, ready):
    run("assignee", "show", "WI-0001")
    from szsdlc import ops

    with pytest.raises(ops.StalePrecondition):
        ops.call("assignee_set", {"ref": "WI-0001", "who": "ana", "expect": "nope"},
                 str(ready.root))
