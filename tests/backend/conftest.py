"""What the backend tests share: settings files, a bare git remote on disk, and the CLI.

The git remote is a bare repository on disk, which exercises the real backend end
to end without a network. tests/_cli imports these too, for its sync, refresh and
backend command tests.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from szsdlc import backend, cli

GIT = "SZSDLC_BACKEND_GIT_"
DIR = "SZSDLC_BACKEND_DIR_"


def git(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def write_settings(path: Path, env: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"env": env}), encoding="utf-8")


@pytest.fixture
def bare(tmp_path) -> Path:
    path = tmp_path / "remote.git"
    git("init", "--bare", "--quiet", "--initial-branch=main", str(path))
    return path


@pytest.fixture
def workdir(tmp_path, monkeypatch) -> Path:
    path = tmp_path / "work" / "myproj"
    path.mkdir(parents=True)
    monkeypatch.chdir(path)
    return path


@pytest.fixture
def user(isolated_settings) -> Path:
    return isolated_settings / "settings.json"


def remote_files(bare: Path, branch: str = "main") -> list[str]:
    return git("--git-dir", str(bare), "ls-tree", "-r", "--name-only", branch).split()


def last_commit(bare: Path, branch: str = "main") -> str:
    return git("--git-dir", str(bare), "log", "-1", "--format=%s", branch).strip()


def run(*argv: str) -> int:
    return cli.main(list(argv))


@pytest.fixture
def configured(user, bare, workdir):
    write_settings(user, {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(bare)})
    return backend.resolve(workdir)


def record_path() -> Path:
    """The record of project sdlc stores on disk: read by other tools, and hand-editable."""
    return backend._project_sdlc_stores_path()


def write_record(text: str) -> Path:
    path = record_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def store_dir_of(asset_root: Path) -> Path:
    """Where the project used from `asset_root` is kept, as the public listing says."""
    [store] = [s for s in backend.project_sdlc_stores() if asset_root in s.asset_roots]
    return store.project_sdlc_store_dir


def push_from_other(bare: Path, tmp_path: Path, change, message: str = "theirs") -> None:
    other = tmp_path / f"other-{message}"
    git("clone", "--quiet", str(bare), str(other))
    change(other)
    git("add", "-A", cwd=other)
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message, cwd=other)
    git("push", "-q", "origin", "HEAD:main", cwd=other)


def add_idea(other: Path) -> None:
    """What another machine sends: an idea, with no view redrawn for it."""
    (other / "ideas").mkdir(exist_ok=True)
    (other / "ideas" / "IDEA-0042.md").write_text(
        "---\nid: IDEA-0042\nstatus: inbox\ncaptured: 2026-01-01\n---\nfrom afar\n")
