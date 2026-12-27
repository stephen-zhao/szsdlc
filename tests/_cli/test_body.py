"""szsdlc body set: the text from an argument, stdin or $EDITOR."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

from szsdlc.errors import EXIT_BAD_INPUT, EXIT_REFUSED

from .conftest import entities


def body_of(project, ref="WI-0001"):
    return entities(project).by_text(ref).body.strip()


@pytest.fixture
def editor(monkeypatch, no_stdin):
    """Stand in for $EDITOR: `edit(path)` runs in its place. Returns how to install one."""
    monkeypatch.setenv("SZSDLC_EDITOR", "stand-in-editor")

    def install(edit):
        def fake(cmd, *args, **kwargs):
            assert cmd[0] == "stand-in-editor"
            edit(Path(cmd[-1]))
        monkeypatch.setattr("szsdlc._cli._input.subprocess.run", fake)
    return install


def test_from_an_argument(run, seeded, project):
    code, output, err = run("body", "set", "WI-0001", "What it is.")
    assert (code, output, err) == (0, "WI-0001: body set, 1 line\n", "")
    assert body_of(project) == "What it is."


def test_from_stdin(run, seeded, project, stdin):
    stdin("What it is.\n\n- one\n- two\n")
    code, output, _ = run("body", "set", "WI-0001")
    assert (code, output) == (0, "WI-0001: body set, 4 lines\n")
    assert body_of(project) == "What it is.\n\n- one\n- two"


def test_the_editor_starts_from_the_body_there_is(run, seeded, project, editor):
    entity = entities(project).by_text("WI-0001")
    entity.set_body("First line.")
    entity.save()

    def add_a_line(path):
        assert path.read_text(encoding="utf-8") == "First line."
        path.write_text("First line.\nSecond line.\n", encoding="utf-8")

    editor(add_a_line)
    assert run("body", "set", "WI-0001")[0] == 0
    assert body_of(project) == "First line.\nSecond line."


def test_a_change_made_while_the_editor_was_open_is_kept(run, seeded, project, editor):
    """Neither side is lost: the change stays, and so does the text that was typed."""
    def edit(path):
        entity = entities(project).by_text("WI-0001")
        entity.set_body("Written by somebody else.")
        entity.save()
        path.write_text("Typed here.\n", encoding="utf-8")

    editor(edit)
    code, output, err = run("body", "set", "WI-0001")
    assert code == EXIT_REFUSED and output == ""
    assert len(err.strip().splitlines()) <= 3
    assert body_of(project) == "Written by somebody else."
    kept = Path(re.search(r"kept in (\S+)", err).group(1))
    assert kept.read_text(encoding="utf-8") == "Typed here.\n"
    kept.unlink()


def test_a_draft_refused_for_its_content_is_kept(run, seeded, editor):
    run("capture", "a thought")
    draft = "One\n\n## IDEA-0009 — two\n"
    editor(lambda path: path.write_text(draft, encoding="utf-8"))
    code, _, err = run("body", "set", "IDEA-0001")
    assert code == EXIT_BAD_INPUT and "would start another entry" in err
    assert len(err.strip().splitlines()) <= 3
    kept = Path(re.search(r"kept in (\S+)", err).group(1))
    assert kept.read_text(encoding="utf-8") == draft
    kept.unlink()


@pytest.mark.parametrize("typed", ["Half a dra", None], ids=["changed", "unchanged"])
def test_an_editor_that_fails_writes_nothing(run, seeded, project, editor, typed):
    """`:cq` in vim, or a crash: what is in the file was not meant to be saved."""
    run("body", "set", "WI-0001", "As it was.")

    def fail(path):
        if typed:
            path.write_text(typed, encoding="utf-8")
        raise subprocess.CalledProcessError(1, ["stand-in-editor"])

    editor(fail)
    code, output, err = run("body", "set", "WI-0001")
    assert (code, output) == (EXIT_BAD_INPUT, "")
    assert "the editor exited with status 1" in err
    assert body_of(project) == "As it was."
    assert ("kept in" in err) == bool(typed)
    if typed:
        kept = Path(re.search(r"kept in (\S+)", err).group(1))
        assert kept.read_text(encoding="utf-8") == typed
        kept.unlink()


def test_no_text_and_no_editor_is_refused_not_hung(run, seeded, monkeypatch, no_stdin):
    monkeypatch.delenv("EDITOR", raising=False)
    monkeypatch.delenv("SZSDLC_EDITOR", raising=False)
    code, _, err = run("body", "set", "WI-0001")
    assert code == EXIT_BAD_INPUT
    assert "nothing to write" in err and "Fix: szsdlc body set WI-0001 <text>" in err


def test_an_unknown_ref_is_refused_before_the_editor_opens(run, seeded, editor):
    editor(lambda path: pytest.fail("the editor opened"))
    assert run("body", "set", "WI-0099")[0] == EXIT_BAD_INPUT


def test_body_needs_an_action(run, seeded):
    assert run("body")[0] == EXIT_BAD_INPUT
