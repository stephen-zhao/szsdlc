"""szsdlc drop: closing an idea that went nowhere, with a reason."""

from __future__ import annotations

import json

import pytest

from szsdlc.cli import main
from szsdlc.errors import EXIT_BAD_INPUT

from .conftest import entities


@pytest.fixture
def scheduled(make_project, capsys):
    """A ready work item placed on two roadmaps, and a CLI to drive it."""
    config = make_project({"roadmaps": {"release-1": {
        "title": "Release 1", "horizons": ["in", "out"],
        "requires_scheduling": {}}}})

    def invoke(*argv: str):
        code = main(["-C", str(config.root), *argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    invoke("new", "work_item", "--title", "Doomed")
    for status in ("groomed", "ready"):
        invoke("set", "WI-0001", f"status={status}")
    assert invoke("schedule", "WI-0001", "--horizon", "now", "--roadmap", "roadmap")[0] == 0
    assert invoke("schedule", "WI-0001", "--horizon", "in", "--roadmap", "release-1")[0] == 0
    return invoke


# ---------------------------------------------------------------------------
# drop
# ---------------------------------------------------------------------------
def test_drop_records_the_reason_and_never_deletes(run, project):
    run("capture", "a duplicate thought")
    code, output, _ = run("drop", "IDEA-0001", "--reason", "already covered by WI-0001")
    assert code == 0
    assert output.strip() == "IDEA-0001: inbox → dropped (reason: already covered by WI-0001)"

    idea = entities(project).by_text("IDEA-0001")
    assert idea.status == "dropped"
    assert idea.field("dropped_reason") == "already covered by WI-0001"
    assert idea.path.exists()


def test_drop_reads_the_reason_from_stdin(run, project, stdin):
    run("capture", "a thought")
    stdin("a longer explanation\nover two lines\n")
    assert run("drop", "IDEA-0001")[0] == 0
    assert "over two lines" in entities(project).by_text("IDEA-0001").field("dropped_reason")


def test_dropping_without_a_reason_is_refused(run, no_stdin):
    run("capture", "a thought")
    code, _, err = run("drop", "IDEA-0001")
    assert code == EXIT_BAD_INPUT
    assert "needs a reason" in err
    assert 'Fix: szsdlc drop IDEA-0001 --reason "' in err


def test_dropping_twice_is_refused(run, no_stdin):
    run("capture", "a thought")
    run("drop", "IDEA-0001", "--reason", "no")
    code, _, err = run("drop", "IDEA-0001", "--reason", "still no")
    assert code == EXIT_BAD_INPUT
    assert "already dropped" in err


# ---------------------------------------------------------------------------
# drop changes status through the same path as set (WI-0053)
# ---------------------------------------------------------------------------


def test_dropping_a_scheduled_item_takes_it_off_every_roadmap(scheduled, no_stdin):
    code, output, err = scheduled("drop", "WI-0001", "--reason", "not needed after all")
    assert code == 0, err
    assert output == ("WI-0001: ready → dropped (reason: not needed after all); "
                      "off roadmap; off release-1\n")
    # The validate error this used to leave behind, until a manual unschedule.
    code, output, _ = scheduled("validate")
    assert code == 0 and "still on roadmap" not in output


def test_dropping_an_unscheduled_item_reports_only_the_move(run, no_stdin):
    run("capture", "a thought")
    code, output, _ = run("drop", "IDEA-0001", "--reason", "no")
    assert code == 0 and output == "IDEA-0001: inbox → dropped (reason: no)\n"


def test_drop_follows_the_workflow_from_a_terminal_state(run, project, no_stdin):
    """A finished item has no edge to `dropped`. `drop` used to override the
    workflow there silently; that exception is `set --force` now."""
    run("capture", "a thought")
    run("refine", "IDEA-0001", "--into", "work_item", "--title", "W")
    code, _, err = run("drop", "IDEA-0001", "--reason", "changed my mind")
    assert code == 3, err
    assert "not a legal transition" in err
    assert entities(project).by_text("IDEA-0001").status == "refined"


# ---------------------------------------------------------------------------
# the reason is kept wherever the type has room (WI-0079)
# ---------------------------------------------------------------------------


def _ready_item(invoke):
    invoke("new", "work_item", "--title", "Doomed")
    for status in ("groomed", "ready"):
        invoke("set", "WI-0001", f"status={status}")


def test_dropping_a_type_with_a_journal_writes_the_reason_there(run, project, no_stdin):
    _ready_item(run)
    code, _, err = run("drop", "WI-0001", "--reason", "covered by\nWI-0002")
    assert code == 0, err
    journal = entities(project).by_text("WI-0001").artifact_path("journal.md").read_text()
    assert journal.splitlines()[-1].endswith(" dropped (ready → dropped): covered by WI-0002")


def test_show_reports_the_reason_from_the_journal(run, no_stdin):
    _ready_item(run)
    run("drop", "WI-0001", "--reason", "covered by WI-0002")
    code, output, _ = run("show", "WI-0001", "--json")
    assert code == 0 and json.loads(output)["dropped_reason"] == "covered by WI-0002"


def test_show_reports_the_reason_from_the_field(run, no_stdin):
    run("capture", "a thought")
    run("drop", "IDEA-0001", "--reason", "duplicate")
    assert json.loads(run("show", "IDEA-0001", "--json")[1])["dropped_reason"] == "duplicate"


def test_show_reports_no_reason_for_what_was_never_dropped(run, no_stdin):
    _ready_item(run)
    assert json.loads(run("show", "WI-0001", "--json")[1])["dropped_reason"] is None


def test_a_type_with_nowhere_to_keep_it_still_echoes_the_reason(make_project, capsys, no_stdin):
    config = make_project({"entity_types": {"work_item": {"journal_artifact": None}}})

    def invoke(*argv):
        code = main(["-C", str(config.root), *argv])
        return code, capsys.readouterr().out

    _ready_item(invoke)
    code, output = invoke("drop", "WI-0001", "--reason", "not needed")
    assert code == 0
    assert output == "WI-0001: ready → dropped (reason: not needed)\n"
    assert json.loads(invoke("show", "WI-0001", "--json")[1])["dropped_reason"] is None


@pytest.fixture
def journalled(make_project, capsys):
    """A dynamic type that keeps a journal: the shipped `idea` does not."""
    config = make_project({"entity_types": {"idea": {
        "artifacts": ["journal.md"], "journal_artifact": "journal.md"}}})

    def invoke(*argv):
        code = main(["-C", str(config.root), *argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    invoke.config = config
    return invoke


def test_a_reason_earns_a_dynamic_entity_its_directory(journalled, no_stdin):
    journalled("capture", "a thought")
    code, _, err = journalled("drop", "IDEA-0001", "--reason", "covered elsewhere")
    assert code == 0, err
    idea = entities(journalled.config).by_text("IDEA-0001")
    assert idea.layout == "directory"
    assert idea.read_artifact("journal.md").rstrip().endswith(
        "dropped (inbox → dropped): covered elsewhere")


def test_a_refused_drop_moves_nothing(journalled, no_stdin):
    journalled("capture", "a thought")
    journalled("refine", "IDEA-0001", "--into", "work_item", "--title", "W")
    layout = entities(journalled.config).by_text("IDEA-0001").layout
    code, _, _ = journalled("drop", "IDEA-0001", "--reason", "changed my mind")
    assert code == 3
    assert entities(journalled.config).by_text("IDEA-0001").layout == layout


def test_show_survives_a_journal_with_bad_bytes(run, project, no_stdin):
    _ready_item(run)
    run("drop", "WI-0001", "--reason", "covered")
    path = entities(project).by_text("WI-0001").artifact_path("journal.md")
    path.write_bytes(b"- 2026-01-01 \xff\xfe broken\n" + path.read_bytes())
    code, output, err = run("show", "WI-0001", "--json")
    assert code == 0, err
    assert json.loads(output)["dropped_reason"] == "covered"
