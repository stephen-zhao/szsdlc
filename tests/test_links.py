"""Nothing is written outside the project through a link in it (WI-0110)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from _cli.test_contract import build_project
from szsdlc import ops
from szsdlc.errors import Refused
from szsdlc.ops._project import Project

pytestmark = pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")


@pytest.fixture
def root(tmp_path):
    root = Path(build_project(tmp_path / "project").root)
    ops.call("render", {}, str(root))
    return root


@pytest.fixture
def outside(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    return outside


def contents(directory):
    return {str(p.relative_to(directory)): p.read_bytes() if p.is_file() else None for p in directory.rglob("*")}


def link_out(path, outside):
    """Move `path` outside, and leave a link to it: what is there still loads."""
    target = outside / path.name
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        path.rename(target)
    else:
        target.write_text("{}\n", encoding="utf-8")
    path.symlink_to(target)


@pytest.mark.parametrize(("linked", "name", "params"), [
    ("views/board.md", "render", {}),
    ("views", "render", {}),
    ("work-items", "new", {"type": "work_item", "title": "Another"}),
    ("work-items", "log", {"ref": "WI-0001", "message": "a line"}),
    ("work-items", "convert", {"ref": "WI-0001", "type": "spike"}),
    ("work-items/WI-0001-*", "convert", {"ref": "WI-0001", "type": "spike"}),
    ("work-items/WI-0001-*/entity.md", "set", {"ref": "WI-0001", "assignments": ["title=Renamed"]}),
    ("work-items/WI-0001-*/entity.md", "set",
     {"ref": "WI-0001", "assignments": ["status=executing"], "force": True, "reason": "why"}),
    ("work-items/WI-0001-*/entity.md", "assignee_set", {"ref": "WI-0001", "who": "someone"}),
    ("ideas/index.md", "capture", {"text": "a thought"}),
    ("ideas/index.md", "refine", {"ref": "IDEA-0001", "into": "work_item"}),
    ("roadmaps/roadmap.yml", "schedule", {"ref": "WI-0002", "horizon": "now"}),
    (".szsdlc/tombstones.yml", "convert", {"ref": "WI-0001", "type": "spike"}),
])
def test_a_command_that_would_write_through_a_link_out_is_refused_and_changes_nothing(
        root, outside, linked, name, params):
    path = next(iter(root.glob(linked)), root / linked)
    link_out(path, outside)
    if name == "render":  # the linked view is out of date, and so is one drawn before it
        ops.call("set", {"ref": "WI-0002", "assignments": ["title=Renamed"]}, str(root))
        (root / "views" / "inbox.md").unlink()
    before = contents(root), contents(outside)

    with pytest.raises(Refused, match="not one of the project's files"):
        ops.call(name, params, str(root))
    assert (contents(root), contents(outside)) == before

    found = [row for row in ops.call("validate", {}, str(root)).rows if row.kind == "link-outside"]
    assert [(row.ref, row.level) for row in found] == [(path.relative_to(root).as_posix(), "error")]


def test_other_commands_and_views_still_work_beside_a_linked_view(root, outside):
    link_out(root / "views" / "board.md", outside)
    before = contents(outside)
    ops.call("set", {"ref": "WI-0002", "assignments": ["title=Renamed"]}, str(root))
    assert Project(str(root)).entity("WI-0002").title == "Renamed" and contents(outside) == before
    drawn = [p.name for p in (root / "views").iterdir() if "Renamed" in p.read_text(encoding="utf-8")]
    assert drawn and "board.md" not in drawn


def test_a_link_into_the_repositorys_git_directory_is_refused(root):
    (root / ".git").mkdir(exist_ok=True)
    config = root / ".git" / "config"
    config.write_text("[core]\n", encoding="utf-8")
    (root / "views" / "board.md").unlink()
    (root / "views" / "board.md").symlink_to(config)
    with pytest.raises(Refused):
        ops.call("render", {}, str(root))
    assert config.read_text(encoding="utf-8") == "[core]\n"


def test_a_drop_is_refused_whole_when_the_journal_is_a_link_out(root, outside):
    link_out(next(root.glob("work-items/WI-0001-*")) / "journal.md", outside)
    before = contents(root), contents(outside)
    with pytest.raises(Refused):
        ops.call("drop", {"ref": "WI-0001", "reason": "why"}, str(root))
    assert (contents(root), contents(outside)) == before


def test_init_refuses_a_link_out_before_it_makes_anything(tmp_path, outside):
    root = tmp_path / "new"
    root.mkdir()
    (root / "views").symlink_to(outside)
    with pytest.raises(Refused, match="not one of the project's files"):
        ops.call("init", {}, str(root))
    assert [p.name for p in root.iterdir()] == ["views"] and not contents(outside)


def test_a_git_directory_that_is_itself_a_link_is_still_refused(root):
    (root / "metadata").mkdir()
    (root / ".git").symlink_to("metadata")
    (root / "views" / "board.md").unlink()
    (root / "views" / "board.md").symlink_to("../.git/config")
    with pytest.raises(Refused):
        ops.call("render", {}, str(root))
    assert not contents(root / "metadata")


def test_a_link_that_stays_inside_is_written_through(root):
    (root / "views").rename(root / "generated")
    (root / "views").symlink_to("generated")
    (root / "work-items").rename(root / "kept")
    (root / "work-items").symlink_to(root / "kept")
    new = ops.call("new", {"type": "work_item", "title": "Another"}, str(root)).id
    assert list(root.glob(f"kept/{new}-*/entity.md"))
    assert new in (root / "generated" / "board.md").read_text(encoding="utf-8")
    assert not [row for row in ops.call("validate", {}, str(root)).rows if row.kind == "link-outside"]
