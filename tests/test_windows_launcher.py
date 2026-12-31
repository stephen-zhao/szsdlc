"""`bin/szsdlc.cmd`, end to end: real interpreters, a real venv, a real install (WI-0128).

Only Windows can run it, so CI does, in `.github/workflows/windows-launcher.yml`.
`test_hooks.py` covers the POSIX launcher. Needs the network, as a first run does.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import szsdlc
from szsdlc.errors import EXIT_BAD_INPUT

pytestmark = pytest.mark.skipif(os.name != "nt", reason="exercises the Windows launcher")

REPO = Path(__file__).resolve().parents[1]
#: Lower than any release, so a refresh cannot mistake it for the current one.
OLD_RELEASE = "0.0.1"


class Launcher:
    """`szsdlc.cmd` with a PATH, a home and a data directory of its own.

    The runner's own PATH has a compatible `python` and maybe an installed
    szsdlc, and this checkout has a `.venv`: each would hide what is tested.
    """

    def __init__(self, directory: Path, plugin: Path = REPO):
        self.plugin = plugin
        self.data = directory / "data"
        self.home = directory / "home"
        self.home.mkdir(parents=True)
        windows = Path(os.environ["SystemRoot"])
        # `py` is in the Windows directory; `where` and `findstr` in System32.
        self.path = [windows / "System32", windows]
        self.env = {name: value for name, value in os.environ.items()
                    if name.upper() in {"SYSTEMROOT", "COMSPEC", "PATHEXT", "TEMP", "TMP", "LOCALAPPDATA",
                                        "APPDATA", "USERPROFILE", "PROGRAMFILES", "PROGRAMDATA"}}

    def __call__(self, *argv: str) -> subprocess.CompletedProcess[str]:
        env = {**self.env, "PATH": os.pathsep.join(map(str, self.path)),
               "CLAUDE_PROJECT_DIR": str(self.home), "CLAUDE_PLUGIN_ROOT": str(self.plugin),
               "CLAUDE_PLUGIN_DATA": str(self.data)}
        return subprocess.run([str(self.plugin / "bin" / "szsdlc.cmd"), *argv], cwd=self.home, env=env,
                              capture_output=True, text=True, timeout=300, check=False)

    @property
    def venv_python(self) -> Path:
        return self.data / "venv" / "Scripts" / "python.exe"


def version_of(python: Path) -> tuple[int, ...]:
    probe = "import json, sys; print(json.dumps(sys.version_info[:2]))"
    return tuple(json.loads(subprocess.run([str(python), "-c", probe], capture_output=True, text=True,
                                           check=True).stdout))


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> tuple[Launcher, subprocess.CompletedProcess[str]]:
    """A launcher after its first run, and what that run said.

    An older Python is in the way twice: as the active virtualenv, which is the
    first candidate, and as the `python` on PATH.
    """
    directory = tmp_path_factory.mktemp("first-run")
    older = directory / "older"
    subprocess.run([sys.executable, "-m", "uv", "venv", "--quiet", "--python", "3.11", str(older)], check=True)
    launcher = Launcher(directory)
    launcher.env["VIRTUAL_ENV"] = str(older)
    launcher.path.insert(0, older / "Scripts")
    assert version_of(older / "Scripts" / "python.exe") == (3, 11)
    return launcher, launcher("--version")


def test_the_first_run_passes_over_an_older_python_and_builds_the_venv(built):
    launcher, first = built
    assert first.stdout.strip() == szsdlc.__version__, first.stderr
    assert version_of(launcher.venv_python) >= (3, 12)
    assert first.returncode == 0


def test_the_venv_built_earlier_is_what_runs_next(built):
    launcher, _ = built
    again = launcher("--version")
    assert again.stdout.strip() == szsdlc.__version__, again.stderr
    assert again.returncode == 0
    assert launcher("no-such-command").returncode == EXIT_BAD_INPUT


def test_an_installed_szsdlc_wins_and_keeps_its_exit_code(tmp_path):
    launcher = Launcher(tmp_path)
    launcher.path.insert(0, Path(sys.executable).parent)  # this suite's own venv
    assert shutil.which("szsdlc.exe", path=str(launcher.path[0])), "szsdlc is not installed beside this Python"
    installed = launcher("--version")
    assert (installed.stdout.strip(), installed.returncode) == (szsdlc.__version__, 0), installed.stderr
    assert launcher("no-such-command").returncode == EXIT_BAD_INPUT
    launcher.env["ERRORLEVEL"] = "0"  # what cmd would read in place of the real one
    assert launcher("no-such-command").returncode == EXIT_BAD_INPUT
    assert not launcher.data.exists()  # nothing was built


def test_a_venv_left_from_an_earlier_release_is_refreshed(tmp_path):
    """`/plugin update` puts each release beside the last, and the venv stays."""
    earlier = tmp_path / OLD_RELEASE
    earlier.mkdir()
    for name in ("bin", "src", ".claude-plugin", "pyproject.toml", "README.md", "LICENSE"):
        source = REPO / name
        (shutil.copytree if source.is_dir() else shutil.copy2)(source, earlier / name)
    for name in ("src/szsdlc/__init__.py", ".claude-plugin/plugin.json"):
        text = (earlier / name).read_text("utf-8")
        assert szsdlc.__version__ in text
        (earlier / name).write_text(text.replace(szsdlc.__version__, OLD_RELEASE), encoding="utf-8")

    launcher = Launcher(tmp_path / "run", plugin=earlier)
    before = launcher("--version")
    assert before.stdout.strip() == OLD_RELEASE, before.stderr

    launcher.plugin = REPO
    after = launcher("--version")
    assert (after.stdout.strip(), after.stderr) == (szsdlc.__version__, "")
    assert (launcher.data / "installed-from").read_text().strip() == f"{REPO}@{szsdlc.__version__}"
