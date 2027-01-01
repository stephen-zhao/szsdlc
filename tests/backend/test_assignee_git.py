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
    monkeypatch.setattr(assignee_ops, "_send", lambda project, reason, path=None: SimpleNamespace(
        exchanged=lambda path: reason.startswith("before"), problem="no network", fix=None))
    assert run("assignee", "set", "WI-0001", "--who", "one", "--step", "build", "--queue") == EXIT_REFUSED
    assert "szsdlc assignee set WI-0001 --who one --step build --queue" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# A status change that decides who may hold it (WI-0149)
# ---------------------------------------------------------------------------


@pytest.fixture
def let_go(machines, workdir, monkeypatch, capsys):
    """WI-0001 is build.active and nobody's, and both machines know it."""
    from szsdlc import backend

    machines("one")
    config = backend.project_sdlc_root(workdir) / ".szsdlc" / "config.yml"
    # No journal: two lines at its end always conflict, which would hide whether the item itself does.
    config.write_text(config.read_text(encoding="utf-8") + (
        "\nentity_types: {work_item: {journal_artifact: null, workflow: {states: {_replace: true,\n"
        "  idea: {to: [groomed]}, groomed: {to: [ready]}, ready: {to: [build, dropped]},\n"
        "  build: {phases: [active, finished], to: [hold, dropped]}, hold: {to: [parked]}, parked: {to: [hold]},\n"
        "  dropped: {terminal: true, abandoned: true}}}}}\n"), encoding="utf-8")
    assert run("assignee", "set", "WI-0001", "--who", "ada") == 0
    assert run("assignee", "clear", "WI-0001", "--who", "ada") == 0
    machines("two")
    assert run("sync") == 0
    capsys.readouterr()
    return machines


@pytest.fixture
def unaware(monkeypatch):
    """The next command decides on what its clone already has, as if the other's
    push landed between its look and its send."""
    real = assignee_ops._take_in

    def once(project, ref):
        monkeypatch.setattr(assignee_ops, "_take_in", real)
        return project
    return lambda: monkeypatch.setattr(assignee_ops, "_take_in", once)


def held(capsys) -> str:
    capsys.readouterr()
    assert run("sync") == 0
    capsys.readouterr()
    run("show", "WI-0001")
    return " ".join(line for line in capsys.readouterr().out.splitlines()
                    if line.startswith(("status:", "assignee:")))


TAKE = ("assignee", "set", "WI-0001", "--who", "carol")


@pytest.mark.parametrize("move", [("set", "WI-0001", "status=build.finished"),
                                  ("drop", "WI-0001", "--reason", "not needed")])
def test_a_take_and_a_move_that_releases_it_do_not_both_win(let_go, unaware, capsys, move):
    """Git merges the two without a conflict: one writes the status, the other the holder."""
    let_go("one")
    assert run(*TAKE) == 0
    let_go("two")
    unaware()
    assert run(*move) == EXIT_REFUSED
    assert "nothing was changed" in capsys.readouterr().err
    assert held(capsys) == "status: build.active assignee: carol"


def test_nor_the_other_way_round(let_go, unaware, capsys):
    let_go("one")
    assert run("set", "WI-0001", "status=build.finished") == 0
    let_go("two")
    unaware()
    assert run(*TAKE) == EXIT_REFUSED
    assert held(capsys) == "status: build.finished"


def test_a_move_decides_on_what_others_sent(let_go, capsys):
    let_go("one")
    assert run(*TAKE) == 0
    let_go("two")
    assert run("set", "WI-0001", "status=build.finished") == 0
    assert "released (was carol)" in capsys.readouterr().out
    assert held(capsys) == "status: build.finished"


def test_a_change_that_is_not_to_the_item_itself_stops_nobody(let_go, unaware, workdir, capsys):
    from szsdlc import backend

    let_go("one")
    home = next((backend.project_sdlc_root(workdir) / "work-items").glob("WI-0001*"))
    (home / "notes.md").write_text("Seen on staging too.\n", encoding="utf-8")
    assert run("sync") == 0
    let_go("two")
    unaware()
    assert run("set", "WI-0001", "status=build.finished") == 0
    assert held(capsys) == "status: build.finished"


def test_dropping_what_others_may_have_taken_by_now(let_go, capsys):
    """One machine still has it in a plain status, and the other has started it."""
    let_go("one")
    run("new", "work_item", "--title", "Second")
    for status in ("groomed", "ready"):
        run("set", "WI-0002", f"status={status}")
    assert run("sync") == 0
    let_go("two")
    assert run("sync") == 0
    let_go("one")
    assert run("assignee", "set", "WI-0002", "--who", "carol") == 0
    let_go("two")
    capsys.readouterr()
    assert run("drop", "WI-0002", "--reason", "not needed") == 0
    assert "unassigned (was carol)" in capsys.readouterr().out
    assert run("sync") == 0


def test_between_plain_statuses_nothing_is_sent_early(let_go, bare, monkeypatch, capsys):
    """Who holds it does not change there, so it waits for the end of the turn, and works offline."""
    assert run("set", "WI-0001", "status=build.finished") == 0
    assert run("set", "WI-0001", "status=hold") == 0
    monkeypatch.setenv("CLAUDECODE", "1")
    sent = last_commit(bare)
    assert run("set", "WI-0001", "status=parked") == 0
    assert last_commit(bare) == sent


def test_files_the_repository_ignores_stop_no_change(let_go, workdir, bare):
    """A sync reports them as a problem, but everything else was sent."""
    from szsdlc import backend

    let_go("one")
    root = backend.project_sdlc_root(workdir)
    (root / ".gitignore").write_text("*.log\n", encoding="utf-8")
    (root / "work-items" / "run.log").write_text("x\n", encoding="utf-8")
    assert run(*TAKE) == 0
    assert last_commit(bare) == "szsdlc: assign WI-0001 to carol"
    assert run("set", "WI-0001", "status=build.finished", "title=Renamed") == 0
    assert last_commit(bare) == "szsdlc: WI-0001 build.active to build.finished"


def test_an_item_the_repository_ignores_is_not_assigned(let_go, workdir, capsys):
    """Nobody else would ever see it."""
    from szsdlc import backend

    let_go("one")
    (backend.project_sdlc_root(workdir) / ".gitignore").write_text("work-items/WI-0002*\n", encoding="utf-8")
    run("new", "work_item", "--title", "Unseen")
    capsys.readouterr()
    assert run("assignee", "set", "WI-0002", "--who", "carol") == EXIT_REFUSED
    assert "ignored by the repository" in capsys.readouterr().err
    run("assignee", "show", "WI-0002")
    assert "carol" not in capsys.readouterr().out
