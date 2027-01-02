"""What `szsdlc migrate` prints, and its exit codes."""

from __future__ import annotations

import dataclasses
import io
import json
import sys

import pytest

from migrations import CONFIG, THREE, TWO
from szsdlc import migrate
from szsdlc.cli import main
from szsdlc.errors import BadInput
from szsdlc.migrations import Option, Question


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
    ask = dataclasses.replace(TWO, up=lambda root, ask: ask(Question("back", "Which list is last?")))
    monkeypatch.setattr(migrate, "STEPS", (ask,))
    lines = old("migrate")[1].splitlines()
    assert "to answer first: back: Which list is last?" in lines
    assert lines[-1].endswith(": szsdlc migrate --apply") and "--answer <id>=<value>" in lines[-1]
    code, _, err = old("migrate", "--apply")
    assert code == 3 and "Which list is last?" in err


def test_errors_it_would_cause_are_shown_and_cut_like_the_rest(old, monkeypatch):
    def breaks(root, ask):
        for item in (root / "work-items").rglob("*.md"):
            item.write_text(item.read_text().replace("title:", "tags: [5]\ntitle:"))
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, up=breaks),))
    lines = old("migrate", "--limit", "1")[1].splitlines()
    at = lines.index("errors it would cause, so it cannot be applied:")
    assert "WI-0001" in lines[at + 1] and lines[at + 2:] == ["  showing 1 of 3 — rerun with --limit 0"]


# -- answers ----------------------------------------------------------------


@pytest.fixture
def asking(old, monkeypatch, tmp_path):
    """`migrate` asks where to put things, and once that is `box`, which box."""
    def up(root, ask):
        (where,) = ask(Question("where", "Where do they go?", (Option("shelf", "the top one"), Option("box")), "box"))
        if where == "box":
            (number,) = ask(Question("number", "Which box?"))
            if not number.isdigit():
                raise BadInput(f"number: {number!r} is no number.")
            where += number
        (root / "data").mkdir()
        (root / "data" / "where.txt").write_text(f"{where}\n")
        for item in (root / "work-items").glob("WI-0001*/entity.md"):
            item.write_text(f"{item.read_text()}Kept.\n")
        TWO.up(root, ask)
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, up=up),))
    monkeypatch.setattr("szsdlc.backend.in_claude_turn", lambda: False)
    monkeypatch.setenv("SZSDLC_AGENT", "pat")

    def invoke(*argv, typed=None):
        class Terminal(io.StringIO):
            def isatty(self):
                return typed is not None
        monkeypatch.setattr("sys.stdin", Terminal("".join(f"{line}\n" for line in typed or ())))
        monkeypatch.setattr(sys.stdout, "isatty", lambda: typed is not None, raising=False)
        return old("migrate", *argv)

    def put():
        (path,) = (*(tmp_path / "repo").glob("data/where.txt"), tmp_path / "none")[:1]
        return path.read_text().strip() if path.is_file() else None

    def journal():
        return next((tmp_path / "repo").glob("work-items/WI-0001*/journal.md")).read_text()
    invoke.put, invoke.journal = put, journal
    return invoke


def test_by_flag(asking):
    out = asking("--answer", "where=shelf")[1]
    assert out.splitlines()[-1].endswith("szsdlc migrate --apply --answer where=shelf")
    assert asking("--apply", "--answer", "where=shelf")[0] == 0 and asking.put() == "shelf"
    assert "with where = shelf, decided by pat." in asking.journal()


@pytest.mark.parametrize("text", ["where: box\nnumber: 07\n", '{"where": "box", "number": "07"}'])
def test_by_file(asking, tmp_path, text):
    (tmp_path / "answers.yml").write_text(text)
    assert asking("--apply", "--answers", str(tmp_path / "answers.yml"), "--who", "kim")[0] == 0
    assert asking.put() == "box07" and "number = 07, decided by kim." in asking.journal()


def test_a_flag_goes_before_the_file(asking, tmp_path):
    (tmp_path / "answers.yml").write_text("where: box\n")
    assert asking("--apply", "--answers", str(tmp_path / "answers.yml"), "--answer", "where=shelf")[0] == 0
    assert asking.put() == "shelf"


def test_asked_in_a_terminal_in_rounds(asking):
    code, out, _ = asking("--apply", typed=["attic", "", "x", "12"])
    assert code == 0 and asking.put() == "box12"
    assert "  1  shelf: the top one\n  2  box (recommended)\nAnswer [box]: One of these, please: shelf, box\n" in out
    assert "number: 'x' is no number.\n" in out and out.count("Which box?") == 2
    assert "with where = box; number = 12, decided by pat." in asking.journal()


def test_a_wrong_answer_from_an_earlier_round_is_asked_again(asking, monkeypatch):
    def up(root, ask):
        a, b = ask(Question("a", "How many?"), Question("b", "How much?"))
        if a == "2":
            ask(Question("c", "Why two?"))
        for id_, given in (("a", a), ("b", b)):
            if not given.isdigit() or given == "2":
                raise BadInput(f"{id_}: {given!r} is no number here.")
        TWO.up(root, ask)
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, up=up),))
    code, out, _ = asking("--apply", typed=["2", "y", "because", "1", "3"])
    assert code == 0 and [out.count(text) for text in ("How many?", "How much?", "Why two?")] == [2, 2, 1]
    assert out.splitlines()[-2:] == ["  - a = 1", "  - b = 3"]


def test_a_name_to_act_as_is_looked_for_before_anything_is_asked(asking, monkeypatch):
    monkeypatch.delenv("SZSDLC_AGENT")
    monkeypatch.setattr("szsdlc._cli.assignee._git", lambda *args: None)
    code, out, err = asking("--apply", typed=["shelf"])
    assert code == 2 and "no name to act as" in err and "Where do they go?" not in out
    assert err.endswith("Fix: szsdlc migrate --apply --who <name>\n")


def test_who_commits_it_themselves_is_told_what_to_say(asking):
    out = asking("--apply", "--answer", "where=box", "--answer", "number=3")[1]
    at = out.splitlines().index("  migrate to format 2")
    assert out.splitlines()[at + 1:] == ["  Decided by pat:", "  - where = box", "  - number = 3"]


def test_an_option_can_be_given_by_its_number(asking):
    assert asking("--apply", typed=["1"])[0] == 0 and asking.put() == "shelf"


def test_what_a_flag_answers_is_not_asked(asking):
    code, out, _ = asking("--apply", "--answer", "where=box", typed=["3"])
    assert code == 0 and "Where do they go?" not in out and asking.put() == "box3"


def test_stopping_at_a_question_writes_nothing(asking):
    code, _, err = asking("--apply", typed=[""])
    assert code == 3 and "nothing was written" in err and asking.put() is None


@pytest.mark.parametrize("quiet", ["pipe", "json", "agent"])
def test_nobody_is_asked_who_cannot_answer(asking, monkeypatch, quiet):
    if quiet == "agent":
        monkeypatch.setattr("szsdlc.backend.in_claude_turn", lambda: True)
    code, out, err = asking("--apply", *(["--json"] if quiet == "json" else []),
                            typed=None if quiet == "pipe" else ["shelf"])
    assert code == 3 and "1 to answer first: where" in err and not out and asking.put() is None


@pytest.mark.parametrize(("argv", "said"), [
    (["--answer", "where"], "does not say which question"),
    (["--answer", "where=box", "--answer", "where=shelf"], "answered twice"),
    (["--answers", "nowhere.yml"], "cannot read answers from nowhere.yml"),
    (["--answers", "LIST"], "is not a value for each question id"),
    (["--answers", "BROKEN"], "cannot read answers from"),
    (["--answer", "where=attic"], "'attic' is not one of the answers"),
])
def test_answers_that_say_nothing_are_refused(asking, tmp_path, argv, said):
    (tmp_path / "LIST").write_text("- where\n")
    (tmp_path / "BROKEN").write_text("where: [\n")
    argv = [str(tmp_path / word) if word.isupper() else word for word in argv]
    code, _, err = asking(*argv)
    assert code == 2 and said in err and "Fix: " in err


def test_an_agent_has_to_say_who_it_is(asking, monkeypatch):
    monkeypatch.delenv("SZSDLC_AGENT")
    monkeypatch.setattr("szsdlc.backend.in_claude_turn", lambda: True)
    assert asking("--answer", "where=shelf")[0] == 0  # it only looks
    code, _, err = asking("--apply", "--answer", "where=shelf")
    assert code == 2 and "say who you are" in err and asking.put() is None
