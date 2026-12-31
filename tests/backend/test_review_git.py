"""Two clones reviewing one item: the last place goes to one, and no verdict is lost (WI-0136)."""

from __future__ import annotations

import pytest

from szsdlc import backend
from szsdlc.errors import EXIT_REFUSED
from szsdlc.ops import assignee as assignee_ops

from .conftest import GIT, run, write_settings

WORKFLOW = """
entity_types: {work_item: {journal_artifact: null, workflow: {initial: build, states: {_replace: true,
  build: {phases: [active, finished], to: [review, dropped]},
  review: {phases: [queued, active], to: [revise, merge, dropped], holder: reviewers, max_reviewers: 3},
  revise: {phases: [queued, active], to: [review, dropped], holder: author},
  merge: {phases: [queued], to: [done, dropped], holder: owner},
  done: {terminal: true}, dropped: {terminal: true, abandoned: true}}}}}
roadmaps: {roadmap: {requires_scheduling: {work_item: build}}}
"""
# No journal: two lines at its end always conflict, which would hide whether the item itself does.
AT = ("--at", "a/b#1@1111111")


@pytest.fixture
def machines(configured, bare, workdir, tmp_path, isolated_settings, monkeypatch, capsys):
    """WI-0001 built by ada, on two machines with their own clones, and two of its three places taken."""
    monkeypatch.delenv("SZSDLC_AGENT", raising=False)
    run("init")
    config = backend.project_sdlc_root(workdir) / ".szsdlc" / "config.yml"
    config.write_text(config.read_text(encoding="utf-8") + WORKFLOW, encoding="utf-8")
    run("new", "work_item", "--title", "Contested")
    run("assignee", "set", "WI-0001", "--who", "ada")
    run("set", "WI-0001", "status=build.finished")
    run("schedule", "WI-0001", "--horizon", "now")
    second = tmp_path / "machine-two"
    write_settings(second / "settings.json", {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(bare)})

    def on(machine: str):
        monkeypatch.setenv("CLAUDE_CONFIG_DIR",
                           str(isolated_settings if machine == "one" else second))

    for who in ("mako", "rose"):
        assert run("review", "claim", "WI-0001", "--who", who) == 0
    on("two")
    run("review", "show", "WI-0001")
    capsys.readouterr()
    return on


@pytest.fixture
def unaware(monkeypatch):
    """The next command decides on what its clone already has, as if the other's
    push landed between its look and its send."""
    real = assignee_ops._take_in

    def once(project, ref):
        monkeypatch.setattr(assignee_ops, "_take_in", real)
        return project
    return lambda: monkeypatch.setattr(assignee_ops, "_take_in", once)


def shown(capsys) -> str:
    capsys.readouterr()
    assert run("sync") == 0
    run("review", "show", "WI-0001")
    return capsys.readouterr().out


def test_two_race_for_the_last_place(machines, unaware, capsys):
    machines("one")
    assert run("review", "claim", "WI-0001", "--who", "cy") == 0
    machines("two")
    unaware()
    assert run("review", "claim", "WI-0001", "--who", "dee") == EXIT_REFUSED
    assert "mako, rose, cy already have it" in capsys.readouterr().err
    assert "dee" not in shown(capsys)


def test_losing_a_race_with_a_place_left_still_gets_it(machines, unaware, capsys):
    machines("one")
    assert run("review", "leave", "WI-0001", "--who", "rose") == 0
    machines("two")
    unaware()
    assert run("review", "claim", "WI-0001", "--who", "dee") == 0
    after = shown(capsys)
    assert "rose" not in after and "mako" in after and "dee" in after


def test_a_claim_and_the_last_verdict_do_not_both_win(machines, unaware, capsys):
    """Merged as text these touch different reviewers, and would leave an
    approved item that somebody is still reviewing."""
    machines("one")
    assert run("review", "verdict", "WI-0001", "approve", "--who", "rose", *AT) == 0
    machines("two")
    assert run("sync") == 0
    machines("one")
    assert run("review", "verdict", "WI-0001", "approve", "--who", "mako", *AT) == 0
    machines("two")
    unaware()
    assert run("review", "claim", "WI-0001", "--who", "dee") == EXIT_REFUSED
    after = shown(capsys)
    assert "merge.queued" in after and "dee" not in after


@pytest.mark.parametrize("known", [False, True])
def test_new_commits_and_a_verdict_on_the_old_do_not_both_win(machines, unaware, capsys, known):
    if known:
        assert run("review", "update", "WI-0001", *AT) == 0
    machines("one")
    assert run("review", "leave", "WI-0001", "--who", "rose") == 0
    machines("two")
    assert run("sync") == 0
    machines("one")
    assert run("review", "update", "WI-0001", "--at", "a/b#1@2222222") == 0
    machines("two")
    unaware()
    assert run("review", "verdict", "WI-0001", "approve", "--who", "mako", *AT) == EXIT_REFUSED
    after = shown(capsys)
    assert "review.active" in after and "mako  active" in after and "2222222" in after
