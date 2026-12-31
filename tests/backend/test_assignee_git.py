"""An assignment through a git backend: sent at once, and two takers never both win."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from szsdlc.errors import EXIT_REFUSED
from szsdlc.ops import assignee as assignee_ops

from .conftest import GIT, last_commit, run, write_settings


@pytest.fixture
def machines(configured, bare, workdir, tmp_path, isolated_settings, monkeypatch, capsys):
    """One project, two machines with their own clones; WI-0001 ready on both."""
    monkeypatch.delenv("SZSDLC_AGENT", raising=False)
    run("init")
    run("new", "work_item", "--title", "Contested")
    for status in ("groomed", "ready"):
        run("set", "WI-0001", f"status={status}")
    second = tmp_path / "machine-two"
    write_settings(second / "settings.json", {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(bare)})
    capsys.readouterr()

    def on(machine: str):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR",
                           str(isolated_settings if machine == "one" else second))
    return on


def test_an_assignment_is_sent_at_once_even_inside_a_turn(machines, bare, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")  # a turn: other commands wait for its end
    machines("one")
    assert run("assignee", "set", "WI-0001", "--who", "one") == 0
    assert last_commit(bare) == "szsdlc: assign WI-0001 to one"


def test_the_second_taker_sees_the_first(machines, capsys):
    machines("one")
    assert run("assignee", "set", "WI-0001", "--who", "one") == 0
    machines("two")
    capsys.readouterr()
    assert run("assignee", "set", "WI-0001", "--who", "two") == EXIT_REFUSED
    assert "assigned to one" in capsys.readouterr().err


def test_losing_a_race_withdraws_the_assignment_and_names_the_winner(
        machines, monkeypatch, capsys):
    machines("two")
    run("assignee", "show", "WI-0001")  # machine two's clone exists, at the old state
    machines("one")
    assert run("assignee", "set", "WI-0001", "--who", "one") == 0

    # Machine two decides on what it already has, as if one's push landed
    # between its look and its send.
    machines("two")
    monkeypatch.setattr(assignee_ops, "_take_in", lambda project, ref: project)
    capsys.readouterr()
    assert run("assignee", "set", "WI-0001", "--who", "two") == EXIT_REFUSED
    assert "assigned to one, who took it first" in capsys.readouterr().err

    monkeypatch.undo()
    machines("two")
    capsys.readouterr()
    run("assignee", "show", "WI-0001")
    assert "WI-0001  one" in capsys.readouterr().out


def give_build_phases(workdir):
    from szsdlc import backend

    config = backend.project_sdlc_root(workdir) / ".szsdlc" / "config.yml"
    config.write_text(config.read_text(encoding="utf-8") + (
        "\nentity_types: {work_item: {workflow: {states: {ready: {to: [build, dropped]}, _replace: true,\n"
        "  idea: {to: [groomed]}, groomed: {to: [ready]}, dropped: {terminal: true, abandoned: true},\n"
        "  build: {phases: [queued, active], to: [dropped]}}}}}\n"), encoding="utf-8")


def test_losing_a_race_loses_the_move_that_came_with_it(machines, workdir, monkeypatch, capsys):
    """The status is in the same write as the assignment (WI-0135)."""
    machines("one")
    give_build_phases(workdir)
    assert run("sync") == 0
    machines("two")
    assert run("sync") == 0
    machines("one")
    assert run("assignee", "set", "WI-0001", "--who", "one", "--queue") == 0

    machines("two")
    monkeypatch.setattr(assignee_ops, "_take_in", lambda project, ref: project)
    capsys.readouterr()
    assert run("assignee", "set", "WI-0001", "--who", "two") == EXIT_REFUSED
    assert "assigned to one, who took it first" in capsys.readouterr().err
    assert run("list", "--status", "build.queued", "--assignee", "one") == 0
    assert "WI-0001" in capsys.readouterr().out


def test_the_retry_after_a_failed_send_repeats_what_was_asked(machines, workdir, monkeypatch, capsys):
    machines("one")
    give_build_phases(workdir)
    monkeypatch.setattr(assignee_ops, "_send", lambda project, reason: SimpleNamespace(
        ok=reason.startswith("before"), problem="no network", fix=None))
    assert run("assignee", "set", "WI-0001", "--who", "one", "--step", "build", "--queue") == EXIT_REFUSED
    assert "szsdlc assignee set WI-0001 --who one --step build --queue" in capsys.readouterr().err
