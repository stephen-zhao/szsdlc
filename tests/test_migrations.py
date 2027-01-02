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
from szsdlc.migrations import Ask, Option, Question, Unanswered

FORMATS = Path(__file__).parent / "formats"


CONFIG = "/".join(CONFIG_AT)
NO_ANSWERS = Ask({})


def files(root: Path) -> dict[str, object]:
    """Each file's content; of the config what it says, in its order: a comment goes with the key it stands in."""
    found = {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*") if path.is_file()}
    said = {key: value for key, value in yaml.safe_load(found[CONFIG]).items() if key != "version"}
    return {**found, CONFIG: yaml.safe_dump(said, sort_keys=False)}


def differing(one: dict[str, object], other: dict[str, object]) -> list[str]:
    return sorted(path for path in one.keys() | other.keys() if one.get(path) != other.get(path))


def check_up_and_down(step, root: Path) -> None:
    """`root`, in the format before the step, goes up and comes back as it was."""
    before = files(root)
    step.up(root, NO_ANSWERS)  # a project that needs an answer to go up is not what the fixture is for
    assert differing(before, files(root)), "up changes nothing of the project in formats/"
    step.down(root, NO_ANSWERS)
    assert differing(before, files(root)) == []


def check_plain(step, root: Path, monkeypatch) -> None:
    """A project as `init` leaves it, where most keys come from the defaults, goes up and comes back too."""
    with monkeypatch.context() as patch:
        patch.setattr(migrate, "STEPS", migrations.STEPS[:step.format - 2])
        ops.call("init", {"name": "plain"}, str(root))
    before = files(root)
    step.up(root, NO_ANSWERS)
    step.down(root, NO_ANSWERS)
    assert differing(before, files(root)) == []


def check_down_is_not_quiet(step, root: Path) -> None:
    """`root`, in the step's own format, goes down without a loss, or the step says what would be lost.

    When it asks, it has to do with the answers it offers.
    """
    answers: dict[str, str] = {}
    while True:
        copy = Path(shutil.copytree(root, root.with_name(f"{root.name}-{len(answers)}")))
        try:
            step.down(copy, Ask(answers))
            break
        except Refused as refused:
            assert refused.fix
            return
        except Unanswered as unanswered:
            for question in unanswered.questions:
                assert question.options, f"{question.id} has no options, so nothing here can answer it"
                answers[question.id] = question.recommended or question.options[0].value
    if not answers:
        step.up(copy, NO_ANSWERS)
        assert differing(files(root), files(copy)) == [], "down dropped this without a word"


def check_chain(root: Path) -> None:
    """`root` is read as it is, goes all the way up by `migrate`, and comes back to its own format.

    Read before and after, it has to say the same: what is next and in which
    order, who holds it, what it waits for. Only a status may have a new name.
    """
    def call(name, **params):
        return ops.call(name, params, str(root))

    def own() -> dict[str, object]:
        """What a migration has to keep: not the journals and views, which it writes."""
        config = config_module.load(root)
        made = [config.view_path(name) for name in config.views] + [config.record_path(name) for name in config.records]
        return {path: said for path, said in files(root).items()
                if root.resolve() / path not in made and not path.endswith(("journal.md", "conforms-to.yml"))}

    def said() -> list:
        return [dataclasses.replace(row, status=None) for row in call("next", limit=0).rows]

    start = config_module.load(root).version
    before, queue = own(), said()
    assert queue and {row.kind for row in call("validate").rows if row.level == "error"} <= {
        migrate.FINDING, "missing-generated"}
    call("migrate", apply=True)
    assert config_module.load(root).version == migrate.current()
    assert call("validate").errors == 0 and said() == queue, "read differently before and after migrating"
    call("migrate", apply=True, to=start)
    assert config_module.load(root).version == start and differing(before, own()) == []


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
def test_each_step_takes_a_project_that_leaves_most_to_the_defaults(step, tmp_path, monkeypatch):
    check_plain(step, tmp_path, monkeypatch)


@by_format
def test_each_step_back_loses_nothing_without_a_word(step, project):
    check_down_is_not_quiet(step, project(step.format))


@pytest.mark.parametrize("number", range(1, migrate.current() + 1))
def test_a_project_goes_all_the_way_up_and_comes_back(project, number):
    root = project(number)
    assert config_module.load(root).version == number, "the fixture's config has to state its format"
    if number == migrate.current():
        ops.call("render", {}, str(root))  # the chain is empty, so nothing has drawn the views
    check_chain(root)


# -- the checks themselves -------------------------------------------------


def test_the_checks_pass_two_made_up_steps(tmp_path, monkeypatch):
    check_numbers([TWO, THREE])
    for step in (TWO, THREE):
        check_up_and_down(step, made_up(tmp_path / f"up{step.format}", step.format - 1))
        check_down_is_not_quiet(step, made_up(tmp_path / f"down{step.format}", step.format))
    monkeypatch.setattr(migrate, "STEPS", (TWO, THREE))
    for number in (1, 2):
        check_chain(made_up(tmp_path / f"chain{number}", number))


def _drops_a_list(root, ask):
    path = root / "roadmaps" / "roadmap.yml"
    path.write_text(path.read_text().split("someday:")[0])
    TWO.down(root, ask)


def test_a_step_back_that_drops_something_is_caught(tmp_path):
    quiet = dataclasses.replace(TWO, down=_drops_a_list)
    check_up_and_down(quiet, made_up(tmp_path / "up", 1))  # a project that says little does not show it
    with pytest.raises(AssertionError, match="without a word"):
        check_down_is_not_quiet(quiet, made_up(tmp_path / "down", 2))


def test_a_step_back_may_refuse(tmp_path):
    def refuse(root, ask):
        raise Refused("format 1 has no list someday.", fix="empty it first")
    check_down_is_not_quiet(dataclasses.replace(TWO, down=refuse), made_up(tmp_path, 2))


@pytest.mark.parametrize(("wrong", "said"), [
    ({"down": lambda root, ask: None}, "roadmap"),
    ({"up": lambda root, ask: None, "down": lambda root, ask: None}, "up changes nothing"),
])
def test_a_step_that_does_not_come_back_is_caught(tmp_path, wrong, said):
    with pytest.raises(AssertionError, match=said):
        check_up_and_down(dataclasses.replace(TWO, **wrong), made_up(tmp_path, 1))


def test_a_step_that_brings_the_config_back_in_another_order_is_caught(tmp_path):
    def swap(root, ask):
        TWO.down(root, ask)
        path = root / CONFIG
        path.write_text(yaml.safe_dump(dict(reversed(yaml.safe_load(path.read_text()).items())), sort_keys=False))
    with pytest.raises(AssertionError, match="config.yml"):
        check_up_and_down(dataclasses.replace(TWO, down=swap), made_up(tmp_path, 1))


def test_a_step_that_counts_on_a_key_most_projects_do_not_have_is_caught(tmp_path, monkeypatch):
    with pytest.raises(Refused, match="is not in it"):
        check_plain(TWO, tmp_path / "counts", monkeypatch)
    check_plain(dataclasses.replace(TWO, up=lambda root, ask: None, down=lambda root, ask: None), tmp_path / "does not",
                monkeypatch)


def test_a_read_that_says_something_else_is_caught(tmp_path, monkeypatch):
    def backwards(own):
        own["roadmaps"]["roadmap"]["horizons"].reverse()
        return own
    monkeypatch.setattr(migrate, "STEPS", (dataclasses.replace(TWO, read=backwards),))
    with pytest.raises(AssertionError, match="read differently"):
        check_chain(made_up(tmp_path, 1))


def test_a_step_that_is_a_generator_does_nothing_and_is_caught(tmp_path):
    def up(root, ask):
        TWO.up(root, ask)
        yield from ()
    with pytest.raises(AssertionError, match="up changes nothing"):
        check_up_and_down(dataclasses.replace(TWO, up=up), made_up(tmp_path, 1))


def test_a_question_that_a_step_back_cannot_do_with_the_answer_to_is_caught(tmp_path):
    def down(root, ask):
        ask(Question("where", "Where?", (Option("nowhere"),)))
        (root / "nowhere").rename(root / "there")
    with pytest.raises(FileNotFoundError):
        check_down_is_not_quiet(dataclasses.replace(TWO, down=down), made_up(tmp_path / "down", 2))


def test_a_gap_in_the_numbers_is_caught():
    with pytest.raises(AssertionError):
        check_numbers([THREE])
