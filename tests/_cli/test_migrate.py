"""What `szsdlc migrate` prints, and its exit codes."""

from __future__ import annotations

import dataclasses
import json

import pytest

from migrations import CONFIG, THREE, TWO
from szsdlc import migrate
from szsdlc.cli import main
from szsdlc.migrations import Question


@pytest.fixture
def old(make_project, tmp_path, capsys, monkeypatch):
    project = make_project(raw=CONFIG, root=tmp_path / "repo")

    def invoke(*argv: str):
        code = main(["-C", str(project.root), *argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    for number in range(3):
        invoke("new", "work_item", "--title", f"Item {number}")
    invoke("schedule", "WI-0001", "--horizon", "later")
    monkeypatch.setattr(migrate, "STEPS", (TWO, THREE))
    return invoke


def test_the_preview_lists_each_step_and_says_how_to_go_on(old):
    code, out, err = old("migrate")
    lines = out.splitlines()
    assert code == 0 and not err and lines[0] == "format 1 → 3"
    assert "to format 2: later becomes backlog" in lines and "  changed roadmaps/roadmap.yml" in lines
    assert any(line.startswith("  moved   work-items/") and " → items/" in line for line in lines)
    assert lines[-1].endswith("szsdlc migrate --apply")


def test_going_back_says_so_in_the_command_to_run(old):
    assert old("migrate", "--apply")[1] == "migrated from format 1 to 3\n"
    assert old("migrate", "--to", "1")[1].splitlines()[-1].endswith("szsdlc migrate --apply --to 1")


def test_the_command_to_run_ends_where_the_preview_did(old):
    last = old("migrate", "--to", "2")[1].splitlines()[-1]
    command = last[last.index("szsdlc migrate"):].split()[1:]
    done = old(*command)[1].splitlines()
    assert done[0] == "migrated from format 1 to 2"
    assert done[1].endswith("uv tool install 'zhaostephen-szsdlc>=0.5.0,<0.6.0'")


def test_a_long_step_is_cut_and_says_so(old):
    out = old("migrate", "--limit", "1")[1]
    assert "--limit 0" in out
    assert "--limit 0" not in old("migrate", "--limit", "0")[1]


def test_json_is_the_whole_plan(old):
    plan = json.loads(old("migrate", "--json")[1])
    assert (plan["start"], plan["to"], plan["applied"]) == (1, 3, False)
    assert [step["to"] for step in plan["steps"]] == [2, 3]


def test_nothing_to_migrate_is_one_line(old):
    old("migrate", "--apply")
    assert old("migrate") == (0, "nothing to migrate: the project is in format 3\n", "")


def test_a_write_to_an_old_project_is_refused_with_the_command(old):
    code, out, err = old("capture", "x")
    assert (code, out) == (3, "") and err.endswith("Fix: szsdlc migrate\n")
    assert old("validate")[0] == 4


def test_a_question_is_shown_and_stops_apply(old, monkeypatch):
    ask = dataclasses.replace(TWO, up=lambda root: [Question("back", "Which list is last?")])
    monkeypatch.setattr(migrate, "STEPS", (ask,))
    assert "to answer first: back: Which list is last?" in old("migrate")[1]
    code, _, err = old("migrate", "--apply")
    assert code == 3 and "Which list is last?" in err


def test_errors_it_would_cause_are_shown_and_cut_like_the_rest(old, monkeypatch):
    def breaks(root):
        for item in (root / "work-items").rglob("*.md"):
            item.write_text(item.read_text().replace("status: idea", "status: nowhere"))
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, up=breaks),))
    lines = old("migrate", "--limit", "1")[1].splitlines()
    at = lines.index("errors it would cause, so it cannot be applied:")
    assert "WI-0001" in lines[at + 1] and lines[at + 2:] == ["  showing 1 of 3 — rerun with --limit 0"]
