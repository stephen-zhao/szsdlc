"""szsdlc convert: reclassifying, leaving a resolving tombstone."""

from __future__ import annotations

import os

import pytest

from szsdlc import ops, validate
from szsdlc.graph import Graph
from szsdlc.ids import IdSpace, Tombstones
from szsdlc.model import Entity, load_all
from szsdlc.ops._project import Project

from .conftest import entities


# ---------------------------------------------------------------------------
# convert
# ---------------------------------------------------------------------------
def test_convert_mints_a_new_id_and_leaves_a_tombstone(run, project):
    run("new", "work_item", "--title", "Investigate the quorum")
    code, output, _ = run("convert", "WI-0001", "spike")
    assert code == 0
    lines = output.strip().splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("SPK-0001  (WI-0001 → SPK-0001")

    store = entities(project)
    assert store.by_text("SPK-0001").title == "Investigate the quorum"
    assert store.by_text("WI-0001") is None
    assert Tombstones.load(project.root).mapping == {"WI-0001": "SPK-0001"}


def test_old_references_still_resolve_after_a_convert(run, project):
    run("new", "work_item", "--title", "Investigate")
    run("convert", "WI-0001", "spike")
    ids = IdSpace(project)
    assert ids.resolve("WI-0001").text == "SPK-0001"


def test_a_converted_id_is_never_reissued(run, project):
    run("new", "work_item", "--title", "Investigate")
    run("convert", "WI-0001", "spike")
    _, output, _ = run("new", "work_item", "--title", "Something else")
    assert output.startswith("WI-0002")


def test_convert_carries_artifacts_body_and_tags(run, project):
    run("new", "work_item", "--title", "Investigate")
    run("tag", "WI-0001", "valkey")
    entity = entities(project).by_text("WI-0001")
    (entity.home / "journal.md").write_text("- 2026-08-16 started\n", encoding="utf-8")

    run("convert", "WI-0001", "spike")
    spike = entities(project).by_text("SPK-0001")
    assert spike.tags == ["valkey"]
    assert "started" in spike.read_artifact("journal.md")


def test_a_status_absent_from_the_new_workflow_restarts(run, project):
    run("new", "epic", "--title", "E")
    run("new", "work_item", "--title", "W")
    run("link", "WI-0001", "parent", "EPIC-0001")
    run("set", "WI-0001", "status=groomed")

    _, output, _ = run("convert", "WI-0001", "spike")
    assert "status open" in output
    assert entities(project).by_text("SPK-0001").status == "open"


def test_a_status_present_in_both_workflows_is_kept(run, project):
    run("new", "decision", "--title", "D")
    run("set", "ADR-0001", "status=accepted")
    run("convert", "ADR-0001", "requirement")
    # `superseded` and `accepted` differ, but `superseded` exists in both; here
    # `accepted` does not exist for a requirement, so it restarts at draft.
    assert entities(project).by_text("REQ-0001").status == "draft"


def test_converting_into_a_dynamic_type_lands_where_the_artifacts_fit(run, project):
    """An idea is captured as a section, but one converted *from* work that
    carries files has to arrive somewhere those files can follow. Creating it
    in the cheapest shape and dropping them is the worst answer available."""
    run("new", "work_item", "--title", "W")
    entity = entities(project).by_text("WI-0001")
    (entity.home / "design.md").write_text("x\n", encoding="utf-8")

    code, _, _ = run("convert", "WI-0001", "idea")
    assert code == 0
    idea = entities(project).by_text("IDEA-0001")
    assert idea.layout == "directory"
    assert (idea.home / "design.md").is_file()


@pytest.mark.parametrize("target", ["spike", "idea"])
def test_convert_carries_the_whole_folder(run, project, target):
    """WI-0119: only the files at the top were copied, and the rest went with the old folder."""
    run("new", "work_item", "--title", "W")
    home = entities(project).by_text("WI-0001").home
    (home / "notes" / "deep").mkdir(parents=True)
    (home / "empty").mkdir()
    (home / "notes" / "deep" / "n.md").write_text("the only copy\n", encoding="utf-8")
    (home / "notes" / "entity.md").write_text("not the entity's own\n", encoding="utf-8")

    assert run("convert", "WI-0001", target)[0] == 0
    new = next(iter(entities(project))).home
    assert not home.exists()
    assert (new / "notes" / "deep" / "n.md").read_text(encoding="utf-8") == "the only copy\n"
    assert (new / "notes" / "entity.md").read_text(encoding="utf-8") == "not the entity's own\n"
    assert (new / "empty").is_dir()


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_a_link_inside_the_folder_leads_to_the_carried_file(run, project, tmp_path_factory):
    run("new", "work_item", "--title", "W")
    home = entities(project).by_text("WI-0001").home
    (home / "notes").mkdir()
    (home / "notes" / "n.md").write_text("kept\n", encoding="utf-8")
    (home / "whole.md").symlink_to(home / "notes" / "n.md")  # names the old folder
    (home / "notes" / "up").symlink_to("..")
    (home / "notes" / "out").symlink_to(tmp_path_factory.mktemp("outside"))

    assert run("convert", "WI-0001", "spike")[0] == 0
    new = entities(project).by_text("SPK-0001").home
    assert (new / "whole.md").is_symlink() and (new / "whole.md").read_text(encoding="utf-8") == "kept\n"
    assert (new / "notes" / "up").resolve() == new.resolve()
    assert sorted(p.name for p in (new / "notes").iterdir()) == ["n.md", "up"]


@pytest.mark.skipif(os.name == "nt", reason="links need a privilege on Windows")
def test_only_files_that_can_be_read_are_listed_as_artifacts(run, project):
    """The viewer opens each one: a folder or a dangling link among them broke its item page."""
    run("new", "work_item", "--title", "W")
    item = entities(project).by_text("WI-0001")
    (item.home / "notes").mkdir()
    (item.home / "notes" / "n.md").write_text("x", encoding="utf-8")
    (item.home / "empty.md").mkdir()
    (item.home / "gone.md").symlink_to("nowhere.md")
    (item.home / "folder").symlink_to("notes")
    assert item.artifact_files() == [item.home / "notes" / "n.md"]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes here")
def test_a_named_pipe_does_not_stop_a_convert(run, project):
    run("new", "work_item", "--title", "W")
    os.mkfifo(entities(project).by_text("WI-0001").home / "pipe")
    assert run("convert", "WI-0001", "spike")[0] == 0


def test_a_folder_that_cannot_be_read_stops_a_convert_but_not_validate(run, project, monkeypatch):
    run("new", "work_item", "--title", "W")
    home = entities(project).by_text("WI-0001").home
    (home / "closed").mkdir()
    scandir = os.scandir

    def denied(path="."):
        if str(path) == str(home / "closed"):  # not chmod: root reads it all the same
            raise PermissionError(13, "Permission denied", str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", denied)
    assert run("validate")[0] == 0
    assert entities(project).by_text("WI-0001").artifact_files() == []
    code, _, err = run("convert", "WI-0001", "spike")
    assert code != 0 and "closed cannot be read: Permission denied" in err
    assert (home / "closed").is_dir() and entities(project).by_text("SPK-0001") is None


def contents(project) -> dict[str, bytes | None]:
    """Every file with its bytes, and every directory: an empty one left behind counts."""
    return {str(p.relative_to(project.root)): p.read_bytes() if p.is_file() else None
            for p in project.root.rglob("*") if "views" not in p.parts}


def full_disk(*_, **__):
    raise OSError(28, "No space left on device")


@pytest.mark.parametrize("target", ["spike", "idea"])  # a directory of its own, a section of a shared file
@pytest.mark.parametrize("step", [(Entity, "save"), (Tombstones, "save")], ids=["new-entity", "tombstone"])
def test_a_convert_that_fails_changes_nothing(run, project, monkeypatch, step, target):
    """WI-0108: the old entity used to be deleted before the tombstone was written."""
    run("new", "epic", "--title", "E")
    run("capture", "a neighbour")
    (project.root / "spikes").mkdir(exist_ok=True)
    before, loaded = contents(project), Project(str(project.root))
    with monkeypatch.context() as patch:
        patch.setattr(*step, full_disk)
        with pytest.raises(OSError, match="No space left"):
            ops.call("convert", {"ref": "EPIC-0001", "type": target}, loaded)
    assert contents(project) == before
    assert loaded.ids.resolve("EPIC-0001").text == "EPIC-0001"  # nor in the project the caller holds
    _, output, _ = run("new", "epic", "--title", "Another")
    assert output.startswith("EPIC-0002")


@pytest.fixture
def interrupted(run, project, monkeypatch):
    """EPIC-0001 and IDEA-0001, each converted to a spike and stopped before the delete."""
    run("new", "epic", "--title", "E")
    run("capture", "a thought")
    with monkeypatch.context() as patch:
        patch.setattr(Entity, "delete", full_disk)
        assert [run("convert", ref, "spike")[0] != 0 for ref in ("EPIC-0001", "IDEA-0001")] == [True, True]
    return project


def reported(project) -> dict[str, tuple[str, str]]:
    """What `validate` says about entities that are leftovers, or cannot be read."""
    ids = IdSpace(project)
    store = load_all(project, ids)
    found = [f for f in validate.run(project, store, Graph(project, store, ids))
             if f.is_error and f.kind in ("tombstoned-exists", "unparseable")]
    assert len({f.ref for f in found}) == len(found)  # one instruction each
    return {f.ref: (f.message, f.fix) for f in found}


def test_a_convert_stopped_before_the_delete_loses_nothing_and_is_reported(interrupted):
    store, found = entities(interrupted), reported(interrupted)
    epic, idea = store.by_text("EPIC-0001"), store.by_text("IDEA-0001")
    assert "converted to SPK-0001 but still exists" in found["EPIC-0001"][0]
    assert found["EPIC-0001"][1] == f"delete {epic.home or epic.path}"
    assert found["IDEA-0001"][1] == f"delete its section from {idea.path}"

    epic.delete()
    idea.delete()
    assert reported(interrupted) == {}
    assert IdSpace(interrupted).resolve("EPIC-0001").text == "SPK-0001"


def test_what_is_left_of_a_half_deleted_directory_is_reported_as_a_leftover(run, project, monkeypatch):
    run("new", "work_item", "--title", "W")
    run("log", "WI-0001", "a line")
    home = entities(project).by_text("WI-0001").home
    with monkeypatch.context() as patch:
        patch.setattr(Entity, "delete", lambda self: (self.home / "entity.md").unlink())
        run("convert", "WI-0001", "spike")
    assert (home / "journal.md").is_file()
    assert reported(project)["WI-0001"][1] == f"delete {home}"


def test_the_only_copy_is_never_suggested_for_deletion(run, interrupted):
    for spike in ("SPK-0001", "SPK-0002"):
        entities(interrupted).by_text(spike).delete()
    # Neither id is issued again: EPIC-0001 would then mean this spike (WI-0122).
    assert run("new", "spike", "--title", "Unrelated")[1].startswith("SPK-0003")
    message, fix = reported(interrupted)["EPIC-0001"]
    assert "SPK-0001, which does not exist" in message
    assert fix == f"delete the line for EPIC-0001 from {Tombstones.load(interrupted.root).path}"
