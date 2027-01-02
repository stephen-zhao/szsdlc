"""Migrating a project that a git repository keeps: one commit, from the latest (WI-0152)."""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest

from migrations import CONFIG, TWO
from szsdlc import backend, migrate
from szsdlc.hooks import stop
from szsdlc.migrations import Ask, Question

from .conftest import git, last_commit, push_from_other, run


@pytest.fixture
def kept(configured, bare, tmp_path, workdir, monkeypatch, capsys):
    """A project in format 1 on the remote and here, met by a szsdlc that knows format 2."""
    def start(other):
        (other / ".szsdlc").mkdir()
        (other / ".szsdlc" / "config.yml").write_text(CONFIG)
        (other / "roadmaps").mkdir()
        (other / "roadmaps" / "roadmap.yml").write_text("now: []\nlater: []\n")
    push_from_other(bare, tmp_path, start, "start")
    assert run("new", "work_item", "--title", "One") == 0
    assert run("schedule", "WI-0001", "--horizon", "later") == 0
    monkeypatch.setattr(migrate, "STEPS", (TWO,))
    capsys.readouterr()
    return backend.locate(workdir).project_sdlc_store_dir


def commits(bare) -> int:
    return int(git("--git-dir", str(bare), "rev-list", "--count", "main"))


def on_remote(bare, path: str) -> str:
    return git("--git-dir", str(bare), "show", f"main:{path}")


def test_it_is_one_commit_even_in_a_turn(kept, bare, monkeypatch, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    before = commits(bare)
    assert run("migrate") == 0 and commits(bare) == before
    assert run("migrate", "--apply") == 0
    assert commits(bare) == before + 1 and last_commit(bare).endswith("migrate to format 2")
    assert "backlog:\n  - WI-0001" in on_remote(bare, "roadmaps/roadmap.yml")
    assert "version: 2" in on_remote(bare, ".szsdlc/config.yml")


def test_an_edit_made_by_hand_is_sent_first_as_its_own_commit(kept, bare, capsys):
    roadmap = kept / "roadmaps" / "roadmap.yml"
    roadmap.write_text("# ours\n" + roadmap.read_text())
    before = commits(bare)
    assert run("migrate", "--apply") == 0
    assert commits(bare) == before + 2
    assert on_remote(bare, "roadmaps/roadmap.yml").startswith("# ours\n")


def test_what_others_sent_is_migrated_too(kept, bare, tmp_path, capsys):
    def add(other):
        roadmap = other / "roadmaps" / "roadmap.yml"
        roadmap.write_text(roadmap.read_text() + "# theirs\n")
    push_from_other(bare, tmp_path, add)
    assert run("migrate", "--apply") == 0
    text = on_remote(bare, "roadmaps/roadmap.yml")
    assert "# theirs" in text and "backlog:" in text


def test_with_nothing_to_migrate_the_views_are_drawn_before_they_are_sent(kept, bare, capsys):
    assert run("migrate", "--apply") == 0
    for command in (("migrate", "--apply"), ("migrate", "--to", "1", "--apply")):
        item = next((kept / "work-items").glob("WI-0001*/entity.md"))
        title = f"Edited before {len(command)}"
        item.write_text("".join(f"title: {title}\n" if line.startswith("title:") else line
                                for line in item.read_text().splitlines(keepends=True)))
        assert run(*command) == 0
        shown = [git("--git-dir", str(bare), "show", f"{commit}:views/roadmap.md") for commit in
                 git("--git-dir", str(bare), "log", "--format=%H", "-S", title, "main").split()]
        assert shown and all(title in view for view in shown)


def test_someone_else_having_migrated_it_leaves_nothing_to_do(kept, bare, tmp_path, capsys):
    def theirs(other):
        TWO.up(other, Ask({}))
        migrate._set_number(other, 2)
    push_from_other(bare, tmp_path, theirs)
    before = commits(bare)
    assert run("migrate", "--apply") == 0
    assert "nothing to migrate" in capsys.readouterr().out and commits(bare) == before


def test_without_the_remote_nothing_is_migrated(kept, bare, capsys):
    bare.rename(bare.with_name("away"))
    before = (kept / ".szsdlc" / "config.yml").read_text()
    assert run("migrate", "--apply") == 3
    assert "has to be sent first" in capsys.readouterr().err
    assert (kept / ".szsdlc" / "config.yml").read_text() == before


def test_the_turn_end_sends_a_project_that_is_behind_undrawn(kept, bare, workdir, capsys):
    roadmap, view = kept / "roadmaps" / "roadmap.yml", on_remote(bare, "views/roadmap.md")
    assert "WI-0001" in view
    roadmap.write_text(roadmap.read_text().replace("  - WI-0001\n", ""))
    stop({"cwd": str(workdir)})
    assert "WI-0001" not in on_remote(bare, "roadmaps/roadmap.yml")
    assert on_remote(bare, "views/roadmap.md") == view


def test_refresh_takes_the_latest_of_a_project_that_is_behind(kept, bare, tmp_path, capsys):
    push_from_other(bare, tmp_path, lambda other: (other / "note.txt").write_text("x"))
    board = (kept / "views" / "board.md").read_bytes()
    assert run("refresh") == 0
    assert (kept / "note.txt").is_file() and (kept / "views" / "board.md").read_bytes() == board


def test_a_migration_that_was_written_and_not_sent_is_sent_by_the_next_run(kept, bare, monkeypatch, capsys):
    """Killed between the last file and the sync: nothing is left to migrate, but it is unsent."""
    sync_at, calls = backend.sync_at, []

    def killed(start, reason, **options):
        calls.append(reason)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return sync_at(start, reason, **options)
    monkeypatch.setattr(backend, "sync_at", killed)
    assert run("migrate", "--apply") == 130
    assert "later" in on_remote(bare, "roadmaps/roadmap.yml")
    assert run("migrate", "--apply") == 0
    assert "backlog:" in on_remote(bare, "roadmaps/roadmap.yml")


def test_refresh_gets_back_a_project_that_others_took_to_an_older_format(kept, bare, tmp_path, monkeypatch, capsys):
    """Why a project too new to read can still be refreshed: it is one way out."""
    assert run("migrate", "--apply") == 0
    monkeypatch.setattr(migrate, "STEPS", ())
    assert run("context") == 5

    def back(other):
        TWO.down(other, Ask({}))
        migrate._set_number(other, 1)
    push_from_other(bare, tmp_path, back, "back")
    assert run("refresh") == 0 and run("context") == 0


# -- what was decided ------------------------------------------------------


def message(bare) -> list[str]:
    return git("--git-dir", str(bare), "log", "-1", "--format=%B", "main").strip().splitlines()


@pytest.fixture
def bakery(configured, bare, tmp_path, workdir, capsys):
    """A project with epics and recipes, which have no journal."""
    bakery = Path(__file__).parents[1] / "formats" / "1"
    push_from_other(bare, tmp_path, lambda other: shutil.copytree(bakery, other, dirs_exist_ok=True), "start")
    assert run("render") == 0 and run("sync") == 0
    path = backend.locate(workdir).project_sdlc_store_dir / ".szsdlc" / "config.yml"

    def change(old, new):
        text = path.read_text(encoding="utf-8")
        assert old in text
        path.write_text(text.replace(old, new), encoding="utf-8")
    change.text = path.read_text(encoding="utf-8")
    return change


EPIC = """\
  epic:
    workflow:
      initial: planned
      states:
        open: null
        planned: {to: [active, closed]}
"""


def test_the_commit_names_a_decision_about_an_item_without_a_journal(bakery, bare, capsys):
    bakery("  recipe:\n", EPIC + "  recipe:\n")
    bakery("      work_item: ready\n", "      work_item: ready\n      epic: planned\n")
    assert run("migrate", "--apply", "--answer", "status.epic.open=planned", "--who", "patricia") == 0
    assert message(bare) == ["szsdlc: migrate after a change of the config", "",
                             "Decided by patricia:", "- status.epic.open = planned"]
    assert "For the message of your commit" not in capsys.readouterr().out


def test_the_commit_names_the_decision_to_delete(bakery, bare):
    recipe = bakery.text[bakery.text.index("  recipe:\n"):bakery.text.index("relations:\n")]
    bakery(recipe, "")
    bakery("target_types: [recipe]", "target_types: [requirement]")
    assert run("migrate", "--apply", "--answer", "type.recipe=-", "--who", "patricia") == 0
    assert message(bare)[2:] == ["Decided by patricia:", "- type.recipe = -"]


def test_the_commit_names_what_a_step_asked_also_when_it_was_cut_short(kept, bare, monkeypatch):
    def up(root, ask):
        ask(Question("where", "Where?"))
        TWO.up(root, ask)
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, up=up),))
    finish = migrate.finish

    def killed(root):
        raise KeyboardInterrupt
    monkeypatch.setattr(migrate, "finish", killed)
    assert run("migrate", "--apply", "--answer", "where=a\nb", "--who", "patricia") == 130
    monkeypatch.setattr(migrate, "finish", finish)
    assert run("migrate", "--apply") == 0
    assert message(bare) == ["szsdlc: migrate to format 2", "", "Decided by patricia:", "- where = a b"]
