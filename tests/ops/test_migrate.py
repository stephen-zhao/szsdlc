"""A project's format: ahead, behind, and moved as a whole from one to another (WI-0152)."""

from __future__ import annotations

import dataclasses
import json
import os
import shutil

import pytest
import yaml

from szsdlc import atomic, conform, hooks, migrate, ops
from szsdlc import config as config_module
from szsdlc.errors import BadInput, ConfigError, MigrationUnfinished, NeedsMigrating, NewerProject, Refused
from szsdlc.migrations import Option, Question

from migrations import CONFIG, THREE, TWO


def files(root) -> dict[str, bytes]:
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in sorted(root.rglob("*")) if path.is_file() and ".git/" not in path.as_posix()}


@pytest.fixture
def old(make_project, tmp_path):
    """A project in format 1 with two items, one of them scheduled, beside some code."""
    root = tmp_path / "repo"
    make_project(raw=CONFIG, root=root)
    (root / "src").mkdir()
    (root / "src" / "main.py").write_text("print('hi')\n")
    for title in ("One", "Two"):
        ops.call("new", {"type": "work_item", "title": title}, str(root))
    ops.call("log", {"ref": "WI-0001", "message": "begun"}, str(root))
    ops.call("schedule", {"ref": "WI-0001", "horizon": "later"}, str(root))
    ops.call("render", {}, str(root))
    return root


@pytest.fixture
def steps(monkeypatch):
    """Make szsdlc one that knows these steps."""
    def know(*found):
        monkeypatch.setattr(migrate, "STEPS", found)
    return know


def asked(step, *, down=False):
    """`step`, with a question it cannot do without."""
    way = "down" if down else "up"

    def first(root, ask):
        ask(Question("where", "Where does it go?", (Option("here"), Option("there"))))
        getattr(step, way)(root, ask)
    return dataclasses.replace(step, **{way: first})


# -- the number ------------------------------------------------------------


def test_a_project_that_does_not_say_is_in_format_1_whatever_is_current(old, steps):
    steps(TWO, THREE)
    assert config_module.load(old).version == 1
    assert config_module.default_config(old).version == 3


def test_replacing_the_whole_config_still_leaves_a_number(old):
    data = config_module.load_defaults()
    (old / ".szsdlc" / "config.yml").write_text(json.dumps({"_replace": True, **data}))
    assert config_module.load(old).version == 1


def test_init_writes_the_current_number(tmp_path, steps):
    ops.call("init", {}, str(tmp_path / "a"))
    assert "\nversion: 1\n" in (tmp_path / "a/.szsdlc/config.yml").read_text()
    steps(TWO)
    ops.call("init", {}, str(tmp_path / "b"))
    assert "\nversion: 2  # needs szsdlc 0.5.0 or newer" in (tmp_path / "b/.szsdlc/config.yml").read_text()


@pytest.mark.parametrize("number", ["0", "-1", "two", "1.5", "true", "null"])
def test_a_number_that_is_none_is_a_config_error(old, number):
    (old / ".szsdlc" / "config.yml").write_text(f"version: {number}\n")
    with pytest.raises(ConfigError, match="version"):
        config_module.load(old)


# -- ahead -----------------------------------------------------------------


@pytest.fixture
def ahead(old, steps):
    """Migrated by a newer szsdlc, and met by one that knows nothing of it."""
    steps(TWO)
    ops.call("migrate", {"apply": True}, str(old))
    steps()
    return old


def test_a_newer_project_is_refused_with_the_szsdlc_it_needs(ahead):
    for name, params in (("context", {}), ("validate", {}), ("capture", {"text": "x"}), ("sync", {}),
                         ("migrate", {}), ("migrate", {"apply": True})):
        before = files(ahead)
        with pytest.raises(NewerProject, match="format 2, which needs szsdlc 0.5.0 or newer") as refused:
            ops.call(name, params, str(ahead))
        assert refused.value.fix == "uv tool upgrade zhaostephen-szsdlc" and files(ahead) == before


def test_it_is_refused_before_its_unknown_keys_are(ahead):
    with (ahead / ".szsdlc" / "config.yml").open("a") as config:
        config.write("something_new: 1\n")
    with pytest.raises(NewerProject):
        config_module.load(ahead)


def test_without_the_note_a_newer_szsdlc_is_asked_for(old):
    (old / ".szsdlc" / "config.yml").write_text("version: 7\n")
    with pytest.raises(NewerProject, match="needs a newer szsdlc"):
        config_module.load(old)


# -- behind ----------------------------------------------------------------

#: The changes that a project behind still allows: they write none of its files, or are the way out.
ALLOWED = {"init", "sync", "refresh", "backend_prune", "migrate"}


def test_every_other_change_is_refused_and_writes_nothing(old, steps):
    """Walks the registry, so that a new operation cannot be missed."""
    steps(TWO)
    before = files(old)
    given = {"ref": "WI-0001", "text": "x", "type": "work_item", "title": "T", "message": "m", "reason": "r",
             "tags": ["a"], "relation": "parent", "target": "WI-0002", "into": "work_item", "who": "a",
             "horizon": "now", "layout": "file", "assignments": ["title=T"], "verdict": "approve", "body": "b",
             "to": "spike", "to_type": "spike"}
    checked = set()
    for name, op in ops.OPERATIONS.items():
        if op.kind != "mutation" or name in ALLOWED:
            continue
        params = {key: given[key] if key in given else "x"
                  for key, spec in op.schema().items() if spec["required"]}
        with pytest.raises(NeedsMigrating) as refused:
            ops.call(name, params, str(old))
        assert refused.value.fix == "szsdlc migrate"
        checked.add(name)
    assert {"capture", "set", "render", "schedule", "assignee_set", "review_claim"} <= checked
    assert files(old) == before


def test_reading_works_and_shows_what_the_files_say(old, steps):
    steps(TWO, THREE)
    assert [row.id for row in ops.call("list", {"type": "work_item"}, str(old)).rows] == ["WI-0001", "WI-0002"]
    assert ops.call("show", {"ref": "WI-0001"}, str(old)).title == "One"


def test_read_says_an_old_config_as_the_current_format_does(old, steps):
    """`read` also pins a default that the format changed."""
    def read(own):
        return {**own, "assignee_stale_after_hours": own.get("assignee_stale_after_hours", 99)}
    steps(dataclasses.replace(TWO, read=read), THREE)
    assert config_module.load(old).assignee_stale_after_hours == 99


def test_validate_and_context_say_so_and_ask_for_no_redraw(old, steps):
    steps(TWO)
    board = old / "views" / "board.md"
    board.write_text(board.read_text() + "stale\n")
    found = [row for row in ops.call("validate", {}, str(old)).rows if row.level == "error"]
    assert [(row.kind, row.fix) for row in found] == [("needs-migrating", "szsdlc migrate")]
    assert "format 1" in ops.call("context", {}, str(old)).text.splitlines()[0]


def test_a_project_up_to_date_says_nothing_of_it(old):
    assert "format" not in ops.call("context", {}, str(old)).text
    assert ops.call("validate", {}, str(old)).errors == 0
    result = ops.call("migrate", {"apply": True}, str(old))
    assert (result.start, result.to, result.steps, result.applied) == (1, 1, (), False)


def test_sync_sends_it_as_it_is(old, steps):
    steps(TWO)
    before = files(old)
    assert ops.call("sync", {}, str(old)).changed == () and files(old) == before


# -- the plan, and applying it ---------------------------------------------


def test_the_preview_names_every_file_and_writes_nothing(old, steps):
    steps(TWO, THREE)
    before = files(old)
    plan = ops.call("migrate", {}, str(old))
    assert files(old) == before and not plan.applied and (plan.start, plan.to) == (1, 3)
    first, second = plan.steps
    assert (first.to, [(c.kind, c.path) for c in first.changes]) == (
        2, [("changed", ".szsdlc/config.yml"), ("changed", "roadmaps/roadmap.yml")])
    assert second.to == 3
    moved = {(c.source, c.path) for c in second.changes if c.kind == "moved"}
    assert moved and all(was.replace("work-items/", "items/") == now for was, now in moved)
    assert any(c.path.endswith("journal.md") for c in plan.after)


def test_applying_does_what_the_preview_said(old, steps):
    steps(TWO, THREE)
    before = files(old)
    plan = ops.call("migrate", {}, str(old))
    assert ops.call("migrate", {"apply": True}, str(old)).applied
    after = files(old)
    said = [c for step in plan.steps for c in step.changes] + list(plan.after)
    told = {path for c in said for path in (c.path, c.source) if path}
    assert {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)} == told
    assert after["src/main.py"] == before["src/main.py"]
    assert not any(path.startswith("work-items/") for path in after)
    assert ops.call("validate", {}, str(old)).errors == 0
    journals = [data for path, data in after.items() if path.endswith("journal.md")]
    assert journals and all(data.endswith(b" Migrated from format 1 to 3.\n") for data in journals)
    config = (old / ".szsdlc" / "config.yml").read_text()
    for comment in ("# Our project.", "# the short name", "# Soonest first.", "# Nothing has to be scheduled.",
                    "# where they are"):
        assert comment in config


def test_a_second_run_changes_nothing(old, steps):
    steps(TWO, THREE)
    ops.call("migrate", {"apply": True}, str(old))
    before = files(old)
    assert not ops.call("migrate", {"apply": True}, str(old)).applied and files(old) == before


def test_up_and_back_down_gives_the_same_project(old, steps):
    steps(TWO, THREE)
    before = files(old)
    ops.call("migrate", {"apply": True}, str(old))
    down = ops.call("migrate", {"apply": True, "to": 1}, str(old))
    assert [step.to for step in down.steps] == [2, 1]
    after = files(old)
    differ = {p for p in before.keys() | after.keys() if before.get(p) != after.get(p)}
    assert {p for p in differ if not p.endswith("journal.md")} == {".szsdlc/config.yml", ".szsdlc/conforms-to.yml"}
    steps()  # the older szsdlc it went back for can use it
    ops.call("capture", {"text": "works"}, str(old))


def test_the_config_is_followed_after_the_steps_up_and_before_those_down(old, steps):
    """Only today's format is known, so a changed config is dealt with in that one."""
    config = old / ".szsdlc" / "config.yml"

    def require(name):
        field = f"      {name}: {{type: text, required: true, default: Main}}\n"
        text = config.read_text()
        config.write_text(text.replace("    fields:\n", "    fields:\n" + field) if "    fields:\n" in text
                          else text.replace("  work_item:\n", "  work_item:\n    fields:\n" + field))
    steps(TWO)
    require("shop")
    up = ops.call("migrate", {"apply": True}, str(old))
    assert [(step.kind, step.to) for step in up.steps] == [("format", 2), ("config", 2)]
    ops.call("log", {"ref": "WI-0001", "message": "works"}, str(old))
    require("oven")
    down = ops.call("migrate", {"apply": True, "to": 1}, str(old))
    assert [(step.kind, step.to) for step in down.steps] == [("config", 2), ("format", 1)]
    steps()  # the older szsdlc: what it fits is noted in its own format
    loaded = config_module.load(old)
    assert conform.remembered(loaded) == loaded.own
    data = ops.Project(str(old)).entity("WI-0001").data
    assert (data["shop"], data["oven"]) == ("Main", "Main")


def test_to_a_format_in_between(old, steps):
    steps(TWO, THREE)
    ops.call("migrate", {"apply": True, "to": 2}, str(old))
    assert config_module.load(old).version == 2
    with pytest.raises(NeedsMigrating):
        ops.call("capture", {"text": "x"}, str(old))


@pytest.mark.parametrize("to", [0, 4, -1])
def test_to_a_format_nobody_knows_is_refused(old, steps, to):
    steps(TWO, THREE)
    with pytest.raises(BadInput, match="formats 1 to 3"):
        ops.call("migrate", {"to": to}, str(old))


def test_an_open_question_stops_the_plan_there_and_is_not_applied(old, steps):
    steps(TWO, asked(THREE))
    before = files(old)
    plan = ops.call("migrate", {}, str(old))
    assert [step.to for step in plan.steps] == [2] and [q.id for q in plan.questions] == ["where"]
    with pytest.raises(Refused, match="Where does it go"):
        ops.call("migrate", {"apply": True}, str(old))
    assert files(old) == before


@pytest.fixture
def someday(old, steps):
    """The project in format 2 with an item on a list that format 1 does not have."""
    steps(TWO)
    ops.call("migrate", {"apply": True}, str(old))
    config = old / ".szsdlc" / "config.yml"
    config.write_text(config.read_text().replace("[now, backlog]", "[now, backlog, someday]"))
    ops.call("schedule", {"ref": "WI-0002", "horizon": "someday"}, str(old))
    return old


def test_a_step_has_the_answers_to_what_it_asks(someday):
    (question,) = ops.call("migrate", {"to": 1}, str(someday)).questions
    assert (question.id, [option.value for option in question.options], question.recommended, question.free) == (
        "list.someday", ["now", "backlog"], "backlog", False)
    answers = {"list.someday": "now"}
    (step,) = ops.call("migrate", {"to": 1, "answers": answers}, str(someday)).steps
    assert step.notes == ("list.someday = now",)
    assert ops.call("migrate", {"to": 1, "answers": answers, "who": " pat ", "apply": True}, str(someday)).applied
    assert yaml.safe_load((someday / "roadmaps" / "roadmap.yml").read_text())["now"] == ["WI-0002"]


def test_the_journal_says_what_was_decided_and_by_whom(old, steps):
    def up(root, ask):
        (mark,) = ask(Question("mark", "Which mark?"))
        item = next(root.glob("work-items/WI-0001*/entity.md"))
        item.write_text(item.read_text() + f"{mark}\n")
        TWO.up(root, ask)
    steps(dataclasses.replace(TWO, up=up))
    ops.call("migrate", {"apply": True, "answers": {"mark": "Seen"}, "who": "pat"}, str(old))
    project = ops.Project(str(old))
    assert "Migrated from format 1 to 2, with mark = Seen, decided by pat.\n" in (
        project.entity("WI-0001").read_artifact("journal.md"))
    assert "mark" not in (project.entity("WI-0002").read_artifact("journal.md") or "")


@pytest.mark.parametrize(("params", "said"), [
    ({"answers": {"list.someday": "never"}}, "'never' is not one of the answers"),
    ({"answers": {"list.someday": "now", "list.other": "now"}}, "list.other is not a question of this migration"),
    ({"answers": {"list.someday": "now"}, "apply": True}, "who gives these answers"),
    ({"answers": {"list.someday": "now"}, "apply": True, "who": "  "}, "who gives these answers"),
])
def test_answers_that_cannot_be_used_are_refused(someday, params, said):
    before = files(someday)
    with pytest.raises(BadInput, match=said):
        ops.call("migrate", {"to": 1, **params}, str(someday))
    assert files(someday) == before


def test_a_result_with_a_new_error_is_not_applied(old, steps):
    def breaks(root, ask):
        roadmap = root / "roadmaps" / "roadmap.yml"
        roadmap.write_text(roadmap.read_text().replace("WI-0001", "WI-0099"))
    steps(dataclasses.replace(TWO, up=breaks))
    before = files(old)
    assert ops.call("migrate", {}, str(old)).errors
    with pytest.raises(Refused, match="nothing was written"):
        ops.call("migrate", {"apply": True}, str(old))
    assert files(old) == before


def test_a_result_that_does_not_load_is_refused(old, steps):
    steps(dataclasses.replace(TWO, up=lambda root, ask: (root / ".szsdlc/config.yml").write_text("nonsense: 1\n") and None))
    with pytest.raises(Refused, match="cannot be read.*nonsense"):
        ops.call("migrate", {}, str(old))


def test_the_code_beside_the_project_is_not_copied(old, steps):
    seen = []
    steps(dataclasses.replace(TWO, up=lambda root, ask: seen.append(files(root)) or TWO.up(root, ask)))
    ops.call("migrate", {}, str(old))
    assert "roadmaps/roadmap.yml" in seen[0] and not any(path.startswith("src/") for path in seen[0])


def test_a_type_kept_at_the_root_is_migrated_without_the_code(make_project, tmp_path, steps):
    root = tmp_path / "flat"
    make_project(raw=CONFIG.replace("dir: work-items", "dir: ."), root=root)
    (root / "main.py").write_text("x\n")
    ops.call("new", {"type": "work_item", "title": "One"}, str(root))
    seen = []
    steps(dataclasses.replace(TWO, up=lambda copy, ask: seen.extend(files(copy)) or TWO.up(copy, ask)))
    ops.call("migrate", {"apply": True}, str(root))
    assert any(path.startswith("WI-0001") for path in seen) and "main.py" not in seen
    assert ops.call("validate", {}, str(root)).errors == 0 and (root / "main.py").is_file()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_link_out_of_the_project_is_neither_followed_nor_changed(old, steps, tmp_path):
    outside = tmp_path / "outside.md"
    outside.write_text("theirs\n")
    (old / "standards").mkdir(exist_ok=True)
    (old / "standards" / "theirs.md").symlink_to(outside)
    (old / "standards" / "loop").symlink_to(old / "standards")

    def up(root, ask):
        assert not (root / "standards" / "theirs.md").exists()
        return TWO.up(root, ask)
    steps(dataclasses.replace(TWO, up=up))
    ops.call("migrate", {"apply": True}, str(old))
    assert outside.read_text() == "theirs\n" and (old / "standards" / "theirs.md").is_symlink()


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_project_reached_through_a_link_is_migrated(old, steps, tmp_path):
    steps(TWO, THREE)
    (tmp_path / "link").symlink_to(old)
    ops.call("migrate", {"apply": True}, str(tmp_path / "link"))
    assert config_module.load(old).version == 3


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
@pytest.mark.parametrize("folder_first", [True, False])
def test_a_link_in_an_item_that_moves_goes_and_what_it_names_stays(old, steps, folder_first):
    """Removing the files seen through a folder link would delete the real ones."""
    item = old / "work-items" / "WI-0001-one"
    (old / "standards").mkdir(exist_ok=True)
    (old / "standards" / "a.md").write_text("ours\n")
    (item / ("a-shared" if folder_first else "z-shared")).symlink_to("../../standards")
    (item / "link.md").symlink_to("entity.md")
    steps(TWO, THREE)
    ops.call("migrate", {"apply": True}, str(old))
    assert (old / "standards" / "a.md").read_text() == "ours\n" and not any((old / "work-items").iterdir())
    assert (old / "items" / "WI-0001-one" / "link.md").read_text().startswith("---")
    ops.call("migrate", {"apply": True, "to": 1}, str(old))
    assert (old / "standards" / "a.md").read_text() == "ours\n" and (item / "entity.md").is_file()


def test_an_edit_made_while_it_was_planned_is_not_overwritten(old, steps):
    roadmap = old / "roadmaps" / "roadmap.yml"

    def up(root, ask):
        roadmap.write_text(roadmap.read_text() + "# mine\n")
        return TWO.up(root, ask)
    steps(dataclasses.replace(TWO, up=up))
    with pytest.raises(Refused, match="roadmap.yml changed while"):
        ops.call("migrate", {"apply": True}, str(old))
    assert roadmap.read_text().endswith("# mine\n") and config_module.load(old).version == 1


def test_a_file_added_while_it_was_planned_is_not_left_behind(old, steps):
    """The folder it was added to moves, so it would be left in the old one."""
    runs = []

    def up(root, ask):
        runs.append(root)
        if len(runs) == 2:  # the plan that is applied, made after the sync
            next((old / "work-items").glob("WI-0001*")).joinpath("findings.md").write_text("mine\n")
        return THREE.up(root, ask)
    steps(TWO, dataclasses.replace(THREE, up=up))
    with pytest.raises(Refused, match="findings.md changed while"):
        ops.call("migrate", {"apply": True}, str(old))
    assert config_module.load(old).version == 1


@pytest.mark.parametrize("make", [lambda path: (path / "deeper").mkdir(parents=True) or (path / "deeper" / "x").write_text("x"),
                                  lambda path: path.parent.write_text("a file\n")])
def test_something_in_the_way_is_refused_before_anything_is_written(old, steps, make):
    """Written over half way, it would leave a migration that can never be finished."""
    def up(root, ask):
        (root / "new").mkdir()
        (root / "new" / "file.yml").write_text("x\n")
        return TWO.up(root, ask)

    runs = []

    def in_the_way(root, ask):
        runs.append(root)
        if len(runs) == 2:  # planned once to see what there is to do, and again after the sync
            make(old / "new" / "file.yml")
        return up(root, ask)
    steps(dataclasses.replace(TWO, up=in_the_way))
    with pytest.raises(Refused, match="^new.* in the way"):
        ops.call("migrate", {"apply": True}, str(old))
    assert config_module.load(old).version == 1


def test_a_file_can_become_a_folder_of_its_name_and_back(old, steps):
    """`list` is a file in format 1, and a folder in format 2."""
    (old / "roadmaps" / "list").write_text("x\n")

    def up(root, ask):
        (root / "roadmaps" / "list").unlink()
        (root / "roadmaps" / "list").mkdir()
        (root / "roadmaps" / "list" / "one").write_text("x\n")

    def down(root, ask):
        shutil.rmtree(root / "roadmaps" / "list")
        (root / "roadmaps" / "list").write_text("x\n")
    steps(dataclasses.replace(TWO, up=up, down=down))
    ops.call("migrate", {"apply": True}, str(old))
    assert (old / "roadmaps" / "list" / "one").read_text() == "x\n"
    ops.call("migrate", {"apply": True, "to": 1}, str(old))
    assert (old / "roadmaps" / "list").read_text() == "x\n"


def test_a_second_error_of_one_item_is_new_too(old, steps):
    item = next((old / "work-items").glob("WI-0002*"))
    item = item / "entity.md" if item.is_dir() else item
    item.write_text(item.read_text().replace("status: idea", "status: idea\ntags: [5]"))

    def up(root, ask):
        copy = root / item.relative_to(old)
        copy.write_text(copy.read_text().replace("title: Two", "title: 2"))
        return TWO.up(root, ask)
    steps(TWO)
    assert not ops.call("migrate", {}, str(old)).errors
    steps(dataclasses.replace(TWO, up=up))
    assert ops.call("migrate", {}, str(old)).errors


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
def test_a_folder_that_is_a_link_out_of_the_project_is_refused(old, steps, tmp_path):
    (old / "work-items").rename(tmp_path / "elsewhere")
    (old / "work-items").symlink_to(tmp_path / "elsewhere")
    steps(TWO)
    with pytest.raises(Refused, match="is a link to .*elsewhere"):
        ops.call("migrate", {}, str(old))


@pytest.mark.skipif(os.name == "nt", reason="symlinks need a privilege on Windows")
@pytest.mark.parametrize("name", ["work-items", "roadmaps"])
def test_a_folder_that_is_a_link_within_the_project_is_refused(old, steps, name):
    """Links are followed to read it, so a step would not find it where the config says it is."""
    (old / name).rename(old / "kept")
    (old / name).symlink_to("kept")
    steps(TWO)
    with pytest.raises(Refused, match=f"{name} is a link to") as refused:
        ops.call("migrate", {}, str(old))
    assert refused.value.fix == f"replace {old.resolve() / name} with the folder itself"


@pytest.fixture
def costs(old):
    """Give the project a record, its files where the arguments say."""
    def add(data, schema=None, template=".szsdlc/templates/cost.md.j2", templates=None, body="{{ data.total }}\n"):
        for path, text in ((data, "total: 7\n"), (schema, '{"required": ["total"]}'), (template, body)):
            if path:
                (old / path).parent.mkdir(parents=True, exist_ok=True)
                (old / path).write_text(text)
        config = old / ".szsdlc" / "config.yml"
        config.write_text(config.read_text() + (f"paths:\n  templates: {templates}\n" if templates else "")
                          + f"records:\n  cost:\n    data: {data}\n    template: cost.md.j2\n    output: cost.md\n"
                          + (f"    schema: {schema}\n" if schema else ""))
        ops.call("render", {}, str(old))
        assert ops.call("validate", {}, str(old)).errors == 0
    return add


@pytest.mark.parametrize("where", [
    {"data": "cost.yml"},
    {"data": "data/cost.yml", "schema": "schemas/cost.json"},
    {"data": "data/cost.yml", "schema": "data/../schemas/cost.json"},
    {"data": "data/cost.yml", "template": "cost.md.j2", "templates": "."},
])
def test_a_record_s_files_can_lie_anywhere_in_the_project(old, steps, costs, where):
    if "schema" in where:
        (old / "data").mkdir()
    costs(**where)
    steps(TWO)
    ops.call("migrate", {"apply": True}, str(old))
    assert ops.call("validate", {}, str(old)).errors == 0 and "7" in (old / "records" / "cost.md").read_text()


def test_templates_at_the_root_are_copied_with_what_they_include(old, steps, costs):
    (old / "part.j2").write_text("of {{ data.total }}\n")
    (old / "views").mkdir(exist_ok=True)
    (old / "views" / "_broken.md.j2").write_text("{# the project's own, which szsdlc's templates include #}\n")
    costs("cost.yml", template="cost.md.j2", templates=".", body="{% include 'part.j2' %}")
    seen = []
    steps(dataclasses.replace(TWO, up=lambda root, ask: seen.extend(files(root)) or TWO.up(root, ask)))
    ops.call("migrate", {"apply": True}, str(old))
    assert {"part.j2", "views/_broken.md.j2"} <= set(seen) and not any(path.startswith("src/") for path in seen)


def test_a_template_named_only_while_drawing_gets_a_refusal_that_helps(old, steps, costs):
    (old / "p7.j2").write_text("seven\n")
    costs("cost.yml", template="cost.md.j2", templates=".", body="{% include 'p' ~ data.total ~ '.j2' %}")
    steps(TWO)
    with pytest.raises(Refused, match="cost.md.j2 works out the name of another") as refused:
        ops.call("migrate", {}, str(old))
    assert refused.value.fix.startswith("move the templates to a folder of their own")
    (old / "templates").mkdir()
    for name in ("cost.md.j2", "p7.j2"):
        (old / name).rename(old / "templates" / name)
    config = old / ".szsdlc" / "config.yml"
    config.write_text(config.read_text().replace("templates: .", "templates: templates"))
    assert ops.call("migrate", {"apply": True}, str(old)).applied


def test_a_step_that_refuses_is_heard_and_nothing_is_written(old, steps):
    def down(root, ask):
        raise Refused("format 1 cannot say how long an item may take.", fix="szsdlc set WI-0001 limit=")
    steps(TWO)
    ops.call("migrate", {"apply": True}, str(old))
    steps(dataclasses.replace(TWO, down=down))
    before = files(old)
    for params in ({"to": 1}, {"to": 1, "apply": True}):
        with pytest.raises(Refused, match="cannot say how long"):
            ops.call("migrate", params, str(old))
    assert files(old) == before


def test_a_schema_outside_the_project_is_named(old, steps, costs, tmp_path):
    costs("cost.yml", schema="../cost.json")
    steps(TWO)
    with pytest.raises(Refused, match="cost.json is out of the project") as refused:
        ops.call("migrate", {}, str(old))
    assert refused.value.fix.startswith("move it into the project")


def test_a_schema_named_by_its_full_path_is_used_from_there(old, steps, costs, tmp_path):
    costs("cost.yml", schema=str(tmp_path / "cost.json"))
    steps(TWO)
    assert ops.call("migrate", {"apply": True}, str(old)).applied


def test_every_fix_keeps_the_format_that_was_asked_for(old, steps, monkeypatch):
    steps(TWO, THREE)
    ops.call("migrate", {"apply": True}, str(old))
    steps(TWO, asked(THREE, down=True))
    with pytest.raises(Refused, match="Where does it go") as refused:
        ops.call("migrate", {"apply": True, "to": 2}, str(old))
    assert refused.value.fix == "szsdlc migrate --to 2"

    def breaks(root, ask):
        THREE.down(root, ask)
        roadmap = root / "roadmaps" / "roadmap.yml"
        roadmap.write_text(roadmap.read_text().replace("WI-0001", "WI-0099"))
    steps(TWO, dataclasses.replace(THREE, down=breaks))
    with pytest.raises(Refused, match="nothing was written") as refused:
        ops.call("migrate", {"apply": True, "to": 2}, str(old))
    assert refused.value.fix == "szsdlc migrate --to 2"

    def edited(root, ask):
        THREE.down(root, ask)
        with (old / "roadmaps" / "roadmap.yml").open("a") as file:
            file.write("# edited\n")
    steps(TWO, dataclasses.replace(THREE, down=edited))
    with pytest.raises(Refused, match="changed while") as refused:
        ops.call("migrate", {"apply": True, "to": 2}, str(old))
    assert refused.value.fix == "szsdlc migrate --to 2 --apply"


def test_it_names_the_szsdlc_that_can_change_the_project_now(old, steps):
    steps(TWO, THREE)
    assert ops.call("migrate", {"to": 2}, str(old)).writable_by is None  # only a preview
    assert ops.call("migrate", {"apply": True, "to": 2}, str(old)).writable_by == ">=0.5.0,<0.6.0"
    assert ops.call("migrate", {"apply": True}, str(old)).writable_by is None
    assert ops.call("migrate", {"apply": True, "to": 1}, str(old)).writable_by == "<0.5.0"


def test_a_whole_number_written_with_a_point_is_that_number(old):
    config = old / ".szsdlc" / "config.yml"
    config.write_text("version: 2.0\n" + config.read_text())
    with pytest.raises(NewerProject, match="format 2,"):
        ops.call("capture", {"text": "x"}, str(old))


def test_a_new_project_is_not_made_over_an_unfinished_migration(old, steps, stop_after):
    steps(TWO, THREE)
    restore = stop_after(1)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    restore()
    shutil.rmtree(old)
    old.mkdir()
    with pytest.raises(MigrationUnfinished, match="the project that was at") as refused:
        ops.call("init", {}, str(old))
    assert not any(old.iterdir())
    shutil.rmtree(refused.value.fix.removeprefix("delete ").split(" to give it up")[0])
    assert ".szsdlc/config.yml" in ops.call("init", {}, str(old)).created


def test_a_hook_that_loaded_the_project_before_does_not_draw_it_as_it_was(old, steps):
    from szsdlc import sync as sync_module
    steps(TWO, THREE)
    ops.call("migrate", {"apply": True}, str(old))
    early = ops.Project(str(old))
    ops.call("migrate", {"apply": True, "to": 1}, str(old))
    before = files(old)
    assert sync_module.render(early) is None and files(old) == before


# -- cut short -------------------------------------------------------------


class Killed(BaseException):
    pass


@pytest.fixture
def stop_after(monkeypatch, old):
    """Kill the migration once it has written this many of the project's files."""
    def arm(count):
        left, write = [count], atomic.write

        def counted(path, data, *, root, mode=None):
            if root is not None and root == old.resolve():
                if not left[0]:
                    raise Killed
                left[0] -= 1
            write(path, data, root=root, mode=mode)
        monkeypatch.setattr(atomic, "write", counted)
        return lambda: monkeypatch.setattr(atomic, "write", write)
    return arm


@pytest.mark.parametrize("count", [0, 1, 2, 3])
def test_cut_short_it_is_finished_by_running_it_again(old, steps, stop_after, count, tmp_path):
    steps(TWO, THREE)
    whole = tmp_path / "whole"
    shutil.copytree(old, whole)
    ops.call("migrate", {"apply": True}, str(whole))

    restore = stop_after(count)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    restore()
    for name, params in (("context", {}), ("capture", {"text": "x"}), ("sync", {}), ("migrate", {})):
        with pytest.raises(MigrationUnfinished) as refused:
            ops.call(name, params, str(old))
        assert refused.value.fix == "szsdlc migrate --apply"
    result = ops.call("migrate", {"apply": True}, str(old))
    assert result.resumed and (result.start, result.to) == (1, 3) and files(old) == files(whole)
    assert ops.call("validate", {}, str(old)).errors == 0


def test_killed_before_the_result_is_whole_nothing_has_happened(old, steps, monkeypatch):
    steps(TWO)
    before, replace = files(old), os.replace

    def killed(source, target):
        if str(source).endswith(".new"):
            raise Killed
        replace(source, target)
    monkeypatch.setattr(os, "replace", killed)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    monkeypatch.setattr(os, "replace", replace)
    assert files(old) == before and ops.call("migrate", {"apply": True}, str(old)).applied


def test_an_edit_made_after_it_was_cut_short_is_not_overwritten(old, steps, stop_after):
    steps(TWO)
    restore = stop_after(0)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    restore()
    roadmap = old / "roadmaps" / "roadmap.yml"
    roadmap.write_text(roadmap.read_text() + "# mine\n")
    before = files(old)
    with pytest.raises(Refused, match="roadmap.yml") as refused:
        ops.call("migrate", {"apply": True}, str(old))
    assert "move" in refused.value.fix and files(old) == before
    roadmap.unlink()  # moved away
    assert ops.call("migrate", {"apply": True}, str(old)).resumed
    assert "backlog:" in roadmap.read_text()


def test_refresh_does_not_replace_a_project_that_is_half_migrated(old, steps, stop_after):
    steps(TWO)
    restore = stop_after(1)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    restore()
    with pytest.raises(MigrationUnfinished):
        ops.call("refresh", {"force": True}, str(old))


# -- the hooks -------------------------------------------------------------


def hook(event, root, path=None):
    payload = {"cwd": str(root), "tool_input": {"file_path": str(path)} if path else {}}
    return getattr(hooks, event)(payload)


def test_the_hooks_say_a_project_is_behind_and_draw_nothing(old, steps, capsys):
    steps(TWO)
    roadmap = old / "roadmaps" / "roadmap.yml"
    roadmap.write_text(roadmap.read_text().replace("  - WI-0001\n", ""))  # a view would show this
    before = files(old)
    hook("session_start", old)
    assert "szsdlc migrate" in capsys.readouterr().out
    hook("post_edit", old, roadmap)
    assert hook("stop", old) == hooks.EXIT_BLOCK
    assert files(old) == before
    assert "szsdlc migrate" in capsys.readouterr().err


def test_the_hooks_say_a_project_is_ahead_and_still_guard_its_views(ahead, capsys):
    hook("session_start", ahead)
    assert "needs szsdlc 0.5.0 or newer" in capsys.readouterr().out
    assert hook("pre_edit", ahead, ahead / "views" / "board.md") == hooks.EXIT_BLOCK
    assert hook("pre_edit", ahead, ahead / "src" / "main.py") == 0


def test_a_hook_never_sends_a_migration_that_was_cut_short(old, steps, stop_after, capsys, monkeypatch):
    from szsdlc import backend
    steps(TWO)
    restore = stop_after(1)
    with pytest.raises(Killed):
        ops.call("migrate", {"apply": True}, str(old))
    restore()
    monkeypatch.setattr(backend, "sync_at", lambda *a, **k: pytest.fail("synced"))
    for event in ("session_start", "user_prompt_submit", "stop"):
        hook(event, old)
        captured = capsys.readouterr()
        assert "szsdlc migrate --apply" in captured.out + captured.err
