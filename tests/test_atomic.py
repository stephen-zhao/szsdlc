"""Project files are replaced whole: a failed or killed save leaves the old file (WI-0105)."""

from __future__ import annotations

import os
import stat
import time

import pytest

from _cli.test_contract import build_project
from szsdlc import atomic
from szsdlc.cli import main
from szsdlc.errors import Refused

POSIX = pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and links")


def names(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir())


def test_a_file_is_created_and_replaced_with_exactly_the_bytes_given(tmp_path):
    path = tmp_path / "a.md"
    for data in (b"one\r\ntwo\n", b""):
        atomic.write(path, data, root=tmp_path)
        assert path.read_bytes() == data
    assert names(tmp_path) == ["a.md"]


@POSIX
def test_permissions_and_symlinks_survive_a_write(tmp_path):
    real = tmp_path / "real.md"
    real.write_bytes(b"old")
    real.chmod(0o640)
    link = tmp_path / "link.md"
    link.symlink_to("real.md")
    atomic.write(link, b"new", root=tmp_path)
    assert link.is_symlink() and real.read_bytes() == b"new"
    assert stat.S_IMODE(real.stat().st_mode) == 0o640

    umask = os.umask(0o027)
    try:
        atomic.write(tmp_path / "fresh.md", b"x", root=tmp_path)
    finally:
        os.umask(umask)
    assert stat.S_IMODE((tmp_path / "fresh.md").stat().st_mode) == 0o640


@POSIX
def test_a_private_file_is_never_readable_by_others_while_it_is_saved(tmp_path, monkeypatch):
    path = tmp_path / "a.md"
    path.write_bytes(b"old")
    path.chmod(0o600)
    seen, sync = [], os.fsync

    def look(handle):
        seen.append(stat.S_IMODE(os.fstat(handle).st_mode))
        sync(handle)

    monkeypatch.setattr(atomic.os, "fsync", look)
    atomic.write(path, b"new", root=tmp_path)
    path.chmod(0o644)
    atomic.write(path, b"newer", root=tmp_path, mode=0o600)
    assert seen == [0o600, 0o600] and stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() != 0, reason="only root may give files away")
def test_a_file_saved_by_root_keeps_its_owner(tmp_path):
    path = tmp_path / "a.md"
    path.write_bytes(b"old")
    os.chown(path, 1234, 1235)
    atomic.write(path, b"new", root=tmp_path)
    assert (path.stat().st_uid, path.stat().st_gid) == (1234, 1235)


def test_a_read_only_file_is_refused_not_replaced(tmp_path, monkeypatch):
    path = tmp_path / "a.md"
    path.write_bytes(b"old")
    monkeypatch.setattr(os, "access", lambda *_: False)  # root may write anything, so chmod would not do
    with pytest.raises(PermissionError):
        atomic.write(path, b"new", root=tmp_path)
    assert path.read_bytes() == b"old" and names(tmp_path) == ["a.md"]


def test_windows_waits_for_a_file_another_program_has_open_then_refuses(tmp_path, monkeypatch):
    path = tmp_path / "a.md"
    path.write_bytes(b"old")
    replace, held = os.replace, [2]

    def busy(source, target):
        if held[0]:
            held[0] -= 1
            raise PermissionError(13, "Access is denied")
        replace(source, target)

    monkeypatch.setattr(atomic.os, "replace", busy)
    monkeypatch.setattr(atomic, "_waits_for_readers", lambda: True)
    atomic.write(path, b"new", root=tmp_path)
    assert path.read_bytes() == b"new"

    held[0] = 10**6
    monkeypatch.setattr(atomic, "_BUSY_FOR", 0.1)
    with pytest.raises(Refused, match="another program has it open"):
        atomic.write(path, b"newer", root=tmp_path)
    assert path.read_bytes() == b"new" and names(tmp_path) == ["a.md"]


def test_what_a_killed_write_left_is_removed_once_it_cannot_be_in_use(tmp_path):
    path = tmp_path / "a.md"
    left, running, other = (tmp_path / f"{name}{atomic.SUFFIX}" for name in (".a.md.1", ".a.md.2", ".b.md.1"))
    for file in (left, running, other):
        file.write_bytes(b"part")
    long_ago = time.time() - 7200
    os.utime(left, (long_ago, long_ago))
    os.utime(other, (long_ago, long_ago))
    atomic.write(path, b"new", root=tmp_path)
    assert names(tmp_path) == sorted(["a.md", running.name, other.name])


@pytest.mark.parametrize(("argv", "file"), [
    pytest.param(["set", "WI-0002", "title=Renamed"], "work-items/WI-0002*/entity.md", id="entity"),
    pytest.param(["capture", "another thought"], "ideas/index.md", id="section-file"),
    pytest.param(["log", "WI-0002", "a line"], "work-items/WI-0002*/journal.md", id="journal"),
    pytest.param(["schedule", "WI-0002", "--horizon", "now"], "roadmaps/roadmap.yml", id="roadmap"),
    pytest.param(["convert", "WI-0002", "spike"], ".szsdlc/tombstones.yml", id="tombstones"),
    pytest.param(["capture", "another thought"], "views/inbox.md", id="view"),
])
def test_a_save_that_fails_leaves_the_old_file(tmp_path, monkeypatch, argv, file):
    build_project(tmp_path, entities=2)
    for setup in (["log", "WI-0002", "first"], ["schedule", "WI-0003", "--horizon", "later"],
                  ["convert", "WI-0004", "spike"], ["render"]):
        assert main(["-C", str(tmp_path), *setup]) == 0
    [path] = tmp_path.glob(file)
    before, replace, tried = path.read_bytes(), os.replace, []

    def fail(source, target):
        if target == path:
            tried.append(target)
            raise OSError("no space left on device")
        replace(source, target)

    monkeypatch.setattr(atomic.os, "replace", fail)
    main(["-C", str(tmp_path), *argv])
    assert tried and path.read_bytes() == before
    assert not list(tmp_path.rglob(f"*{atomic.SUFFIX}"))


def test_a_write_in_progress_is_not_one_of_the_entitys_files(tmp_path):
    from szsdlc.ops._project import Project

    build_project(tmp_path)
    home = next(tmp_path.glob("work-items/WI-0002*"))
    (home / f".entity.md.1{atomic.SUFFIX}").write_bytes(b"part")
    (home / "notes.md").write_bytes(b"x")
    assert [p.name for p in Project(str(tmp_path)).entity("WI-0002").artifact_files()] == ["notes.md"]
