"""WI-0085: a mutation holds its store's lock from load to save, so no write is lost."""

from __future__ import annotations

import os
import subprocess
import sys
import threading

import pytest

from szsdlc import backend, ops
from szsdlc import sync as sync_module
from szsdlc.model import Entity
from szsdlc.ops import tag


CLI = "import sys; from szsdlc.cli import main; sys.exit(main())"


def tags(root: str, ref: str = "WI-0001") -> set[str]:
    return set(ops.Project(root).entity(ref).tags)


def together(root: str, *commands: list[str]) -> list[str]:
    """Run every command at once, each in a process of its own; what each printed."""
    running = [subprocess.Popen([sys.executable, "-c", CLI, "-C", root, *command],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8",
                                env={**os.environ, "PYTHONIOENCODING": "utf-8"})
               for command in commands]
    printed = []
    for process in running:
        out, err = process.communicate(timeout=60)
        assert process.returncode == 0, err
        printed.append(out.strip())
    return printed


def test_parallel_captures_each_keep_their_own_idea(root):
    before = len(ops.Project(root).store)
    ids = together(root, *(["capture", f"thought {i}"] for i in range(8)))
    assert len(set(ids)) == 8, f"ids handed out twice: {sorted(ids)}"
    assert len(ops.Project(root).store) == before + 8


def test_parallel_tags_on_one_entity_are_all_kept(root):
    together(root, *(["tag", "WI-0001", f"t{i}"] for i in range(6)))
    assert {f"t{i}" for i in range(6)} <= tags(root)


def test_a_project_loaded_before_another_write_does_not_undo_it(root):
    stale = ops.Project(root)
    assert stale.store  # entities read now, before the other write
    ops.call("tag", {"ref": "WI-0001", "tags": ["theirs"]}, root)
    tag.tag(tag.TagParams(ref="WI-0001", tags=("ours",)), stale)
    assert {"theirs", "ours"} <= tags(root)


@pytest.mark.parametrize("enter", [
    lambda root: backend.sync_at(root, "a hook"),
    lambda root: sync_module.render(ops.Project(root)),
    lambda root: ops.call("tag", {"ref": "WI-0002", "tags": ["theirs"]}, root),
], ids=["sync", "render", "mutation"])
def test_nothing_else_runs_between_a_load_and_its_save(root, monkeypatch, enter):
    """What wants the store while a mutation saves gets it only afterwards."""
    save, other, early = Entity.save, [], []

    def interrupted(self):
        if not other:
            done = threading.Event()
            other.append(threading.Thread(target=lambda: (enter(root), done.set())))
            other[0].start()
            early.append(done.wait(0.5))
        save(self)

    monkeypatch.setattr(Entity, "save", interrupted)
    ops.call("tag", {"ref": "WI-0001", "tags": ["ours"]}, root)
    other[0].join(30)
    assert early == [False], "it ran while the mutation was still saving"
    assert not other[0].is_alive(), "it never got the lock afterwards"
    assert "ours" in tags(root)


def test_every_mutation_is_wrapped_and_no_query_is():
    for name, op in ops.OPERATIONS.items():
        assert hasattr(op.run, "__wrapped__") == (op.kind == "mutation"), name
