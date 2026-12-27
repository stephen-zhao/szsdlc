"""szsdlc sync: render, then put the project in step with where it is kept."""

from __future__ import annotations

from pathlib import Path

from szsdlc.ids import IdSpace
from szsdlc.model import load_all

from backend.conftest import add_idea, bare, configured, git, push_from_other, remote_files, run, user, workdir
from test_render import broken, world


# ---------------------------------------------------------------------------
# Degrade visibly, never silently
# ---------------------------------------------------------------------------


def test_sync_succeeds_against_a_broken_graph(run, broken):
    """Views are most needed exactly when something is wrong."""
    code, output, err = run("sync")
    assert code == 0 and output == "" and err == ""
    assert (broken.views_dir / "board.md").is_file()


# ---------------------------------------------------------------------------
# compare() and sync
# ---------------------------------------------------------------------------


def test_sync_is_silent_on_success_and_verbose_opts_in(run, world):
    """C4 — this runs after every write and at every turn end."""
    code, output, err = run("sync")
    assert (code, output, err) == (0, "", "")

    entity = load_all(world, IdSpace(world)).by_text("WI-0001")
    entity.set_tags(["something-new"])
    entity.save()
    _, output, _ = run("sync", "--verbose")
    assert "views/tag-index.md" in output


# ---------------------------------------------------------------------------
# git: end to end
# ---------------------------------------------------------------------------


def test_sync_on_the_workdir_backend_is_just_a_render(user, workdir, capsys):
    """The other half of "unchanged", and the ordinary case.

    On `workdir` there is nothing to bring into step, so a sync renders and
    stops — exactly what `szsdlc sync` did in a working-tree project before
    any of this.
    """
    assert run("init") == 0
    assert run("capture", "a thought in the working tree") == 0
    for view in Path(workdir).rglob("inbox.md"):
        view.write_text("stale\n")  # as an interrupted turn leaves it
    capsys.readouterr()

    # A success, not a refusal: every project has a backend, so `szsdlc sync`
    # works everywhere, and here the render is the whole of it.
    assert run("sync", "--verbose") == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    inbox = next(Path(workdir).rglob("inbox.md"))
    assert "a thought in the working tree" in inbox.read_text()


def test_an_explicit_sync_renders_then_sends_even_inside_a_turn(configured, bare, workdir, monkeypatch, capsys):
    """Sending a stale view records a project as something it is not."""
    run("init")
    monkeypatch.setenv("CLAUDECODE", "1")  # other commands leave sending to the turn's end
    assert run("capture", "explicit backend sync") == 0
    for view in configured.project_sdlc_root.rglob("inbox.md"):
        view.write_text("stale\n")

    assert run("sync") == 0
    inbox = next(p for p in remote_files(bare) if p.endswith("inbox.md"))
    assert "explicit backend sync" in git("--git-dir", str(bare), "show", f"main:{inbox}")


def test_an_explicit_sync_takes_in_others_work_and_redraws_it(configured, bare, workdir, tmp_path, capsys):
    run("init")
    push_from_other(bare, tmp_path, add_idea)
    assert run("sync") == 0
    inbox = next(configured.project_sdlc_root.rglob("inbox.md"))
    assert "from afar" in inbox.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Hooks and the backend command
# ---------------------------------------------------------------------------


def test_an_explicit_sync_reports_a_failure(configured, bare, workdir, capsys):
    """Asked for directly, so answered honestly: a failure refuses. The same
    failure under another command is a warning, because that command worked."""
    run("init")
    (configured.project_sdlc_store_dir / "note.md").write_text("x")
    bare.rename(bare.parent / "gone.git")
    assert run("sync") == 3
    assert "could not reach" in capsys.readouterr().err
