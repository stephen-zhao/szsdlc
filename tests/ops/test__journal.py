"""An entity's journal and other artifacts stay inside its directory (WI-0109)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from szsdlc import ops
from szsdlc.errors import Refused
from szsdlc.ops._project import Project

pytestmark = pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")


def declare(root, entity_type, artifacts, journal):
    """Set a type's artifacts and journal in the project's config."""
    path = Path(root) / ".szsdlc" / "config.yml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.setdefault("entity_types", {}).setdefault(entity_type, {}).update(
        artifacts=artifacts, journal_artifact=journal)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.fixture
def linked(root, tmp_path_factory):
    """An item whose journal and plan are links to files outside the project."""
    ops.call("new", {"type": "work_item", "title": "One"}, root)
    outside = tmp_path_factory.mktemp("outside")
    home = Project(root).entity("WI-0001").home
    for name in ("journal.md", "plan.md"):
        (outside / name).write_text("- [x] theirs\n", encoding="utf-8")
        (home / name).symlink_to(outside / name)
    return root, home, outside


@pytest.mark.parametrize(("name", "params"), [
    ("log", {"ref": "WI-0001", "message": "a line"}),
    ("drop", {"ref": "WI-0001", "reason": "why"}),
    ("set", {"ref": "WI-0001", "assignments": ["status=executing"], "force": True, "reason": "why"}),
    ("assignee_set", {"ref": "WI-0001", "who": "someone"}),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_journal_that_links_out_is_refused_before_anything_changes(linked, name, params):
    root, home, outside = linked
    before = (home / "entity.md").read_bytes()
    with pytest.raises(Refused, match="journal.md is a link out of"):
        ops.call(name, params, root)
    assert (outside / "journal.md").read_text(encoding="utf-8") == "- [x] theirs\n"
    assert (home / "entity.md").read_bytes() == before


def test_an_artifact_that_links_out_is_not_read_and_is_reported(linked):
    root, home, _ = linked
    entity = Project(root).entity("WI-0001")
    assert entity.read_artifact("plan.md") is None and not entity.has_artifact("plan.md")
    assert not entity.progress.total
    found = [f for f in ops.call("validate", {}, root).rows if f.kind == "artifact-outside"]
    assert {f.fix for f in found} == {f"replace {home / name} with a file" for name in ("journal.md", "plan.md")}


def test_a_drop_that_first_needs_a_directory_is_refused_with_its_status_unchanged(root, tmp_path_factory):
    declare(root, "idea", ["journal.md"], "journal.md")
    idea = ops.call("capture", {"text": "a thought"}, root).id
    outside = tmp_path_factory.mktemp("outside") / "journal.md"
    entity = Project(root).entity(idea)
    assert entity.home is None
    home = Project(root).config.dir_for("idea") / f"{idea}-a-thought"
    home.mkdir()
    (home / "journal.md").symlink_to(outside)
    before = entity.status
    with pytest.raises(Refused, match="is a link out of"):
        ops.call("drop", {"ref": idea, "reason": "why"}, root)
    assert Project(root).entity(idea).status == before and not outside.exists()


def test_an_undeclared_link_out_is_reported(linked):
    root, home, outside = linked
    (home / "extra").symlink_to(outside)
    assert any(row.message.startswith("extra is a link out of") for row in ops.call("validate", {}, root).rows)


def test_a_journal_in_a_subfolder_is_created(root):
    declare(root, "spike", ["findings.md", "notes/journal.md"], "notes/journal.md")
    spike = ops.call("new", {"type": "spike", "title": "One"}, root).id
    ops.call("log", {"ref": spike, "message": "a line"}, root)
    assert "a line" in Project(root).entity(spike).read_artifact("notes/journal.md")


def test_convert_does_not_copy_what_a_link_out_leads_to(linked):
    root, _, _ = linked
    child = ops.call("convert", {"ref": "WI-0001", "type": "spike"}, root).id
    assert not (Project(root).entity(child).home / "journal.md").exists()


def test_a_linked_project_and_a_link_inside_the_entity_still_work(root, tmp_path_factory):
    ops.call("new", {"type": "work_item", "title": "One"}, root)
    home = Project(root).entity("WI-0001").home
    (home / "journal.md").symlink_to("kept.md")
    link = tmp_path_factory.mktemp("elsewhere") / "project"
    link.symlink_to(root)
    ops.call("log", {"ref": "WI-0001", "message": "a line"}, str(link))
    assert "a line" in (home / "kept.md").read_text(encoding="utf-8")
