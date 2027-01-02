"""What every migration step has to do, tried on a project in each format (WI-0159).

`formats/<n>/` is a project in format `n`, with everything that format can say
and without generated files. A new step to format `n` adds that folder, and is
then tried by every test here. The same checks run on two made-up steps, and on
some that are wrong, since szsdlc may have none of its own.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import yaml

from migrations import CONFIG_AT, THREE, TWO, made_up
from szsdlc import config as config_module
from szsdlc import migrate, migrations, ops
from szsdlc.errors import Refused

FORMATS = Path(__file__).parent / "formats"


CONFIG = "/".join(CONFIG_AT)


def files(root: Path) -> dict[str, object]:
    """Each file's content; of the config what it says, since a comment goes with the key it stands in."""
    found = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    return {**found, CONFIG: {**yaml.safe_load(found[CONFIG]), "version": None}}


def differing(one: dict[str, object], other: dict[str, object]) -> list[str]:
    return sorted(path for path in one.keys() | other.keys() if one.get(path) != other.get(path))


def check_up_and_down(step, root: Path) -> None:
    """`root`, in the format before the step, goes up and comes back as it was."""
    before = files(root)
    assert not step.up(root), "up asks something of the project in formats/, which is to need no answer"
    assert differing(before, files(root)), "up changes nothing of the project in formats/"
    assert not step.down(root)
    assert differing(before, files(root)) == []


def check_down_is_not_quiet(step, root: Path) -> None:
    """`root`, in the step's own format, goes down without a loss, or the step says what would be lost."""
    before = files(root)
    try:
        asked = list(step.down(root) or ())
    except Refused as refused:
        assert refused.fix
        return
    if not asked:
        assert not step.up(root)
        assert differing(before, files(root)) == [], "down dropped this without a word"


def check_chain(root: Path) -> None:
    """`root`, in format 1, is read as it is, goes all the way up by `migrate`, and comes back."""
    def call(name, **params):
        return ops.call(name, params, str(root))

    def own() -> dict[str, object]:
        """What a migration has to keep: not the journals and views, which it writes."""
        config = config_module.load(root)
        made = [config.view_path(name) for name in config.views] + [config.record_path(name) for name in config.records]
        return {path: said for path, said in files(root).items()
                if root.resolve() / path not in made and not path.endswith("journal.md")}

    def order() -> list[str]:
        return [row.id for row in call("next", limit=0).rows]

    before, queue = own(), order()
    call("migrate", apply=True)
    assert config_module.load(root).version == migrate.current()
    assert call("validate").errors == 0 and order() == queue
    call("migrate", apply=True, to=1)
    assert differing(before, own()) == []


def check_numbers(steps) -> None:
    assert [step.format for step in steps] == list(range(2, len(steps) + 2))
    versions = [tuple(map(int, step.szsdlc.split("."))) for step in steps]
    assert versions == sorted(versions)


# -- szsdlc's own steps ----------------------------------------------------


@pytest.fixture
def project(tmp_path):
    def copy(number: int) -> Path:
        return Path(shutil.copytree(FORMATS / str(number), tmp_path / "project"))
    return copy


by_format = pytest.mark.parametrize("step", migrations.STEPS, ids=lambda step: f"to_{step.format}")


def test_the_formats_are_numbered_without_a_gap():
    check_numbers(migrations.STEPS)


@by_format
def test_each_step_goes_up_and_comes_back(step, project):
    check_up_and_down(step, project(step.format - 1))


@by_format
def test_each_step_back_loses_nothing_without_a_word(step, project):
    check_down_is_not_quiet(step, project(step.format))


def test_a_project_goes_all_the_way_up_and_comes_back(project):
    root = project(1)
    if migrate.current() == 1:
        ops.call("render", {}, str(root))  # the chain is empty, so nothing has drawn the views
    check_chain(root)


# -- the checks themselves -------------------------------------------------


def test_the_checks_pass_two_made_up_steps(tmp_path, monkeypatch):
    check_numbers([TWO, THREE])
    for step in (TWO, THREE):
        check_up_and_down(step, made_up(tmp_path / f"up{step.format}", step.format - 1))
        check_down_is_not_quiet(step, made_up(tmp_path / f"down{step.format}", step.format))
    monkeypatch.setattr(migrate, "STEPS", (TWO, THREE))
    check_chain(made_up(tmp_path / "chain", 1))


def _drops_a_list(root):
    path = root / "roadmaps" / "roadmap.yml"
    path.write_text(path.read_text().split("someday:")[0])
    TWO.down(root)


def test_a_step_back_that_drops_something_is_caught(tmp_path):
    quiet = dataclasses.replace(TWO, down=_drops_a_list)
    check_up_and_down(quiet, made_up(tmp_path / "up", 1))  # a project that says little does not show it
    with pytest.raises(AssertionError, match="without a word"):
        check_down_is_not_quiet(quiet, made_up(tmp_path / "down", 2))


def test_a_step_back_may_refuse(tmp_path):
    def refuse(root):
        raise Refused("format 1 has no list someday.", fix="empty it first")
    check_down_is_not_quiet(dataclasses.replace(TWO, down=refuse), made_up(tmp_path, 2))


@pytest.mark.parametrize(("wrong", "said"), [
    ({"down": lambda root: None}, "roadmap"),
    ({"up": lambda root: None, "down": lambda root: None}, "up changes nothing"),
])
def test_a_step_that_does_not_come_back_is_caught(tmp_path, wrong, said):
    with pytest.raises(AssertionError, match=said):
        check_up_and_down(dataclasses.replace(TWO, **wrong), made_up(tmp_path, 1))


def test_a_gap_in_the_numbers_is_caught():
    with pytest.raises(AssertionError):
        check_numbers([THREE])
