"""szsdlc.backend.workdir: the project in the working tree."""

from __future__ import annotations

from szsdlc import backend

from .conftest import git, run


def test_an_ordinary_project_in_a_git_repo_is_never_committed(project, tmp_path,
                                                              monkeypatch, capsys):
    git("init", "--quiet", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    assert run("capture", "local only") == 0
    assert "No commits yet" in git("status", cwd=tmp_path)

    # `workdir` is a backend like the others, so syncing reports a no-op
    # rather than refusing — and a no-op is what it must be. The repository is
    # the user's: szsdlc renders into it and stops there.
    report = backend.sync_at(tmp_path, "x")
    assert report.ok and not report.incoming and not report.outgoing
    assert "No commits yet" in git("status", cwd=tmp_path)
