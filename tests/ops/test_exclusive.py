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
from szsdlc.ops import _registry, tag
from szsdlc.ops.show import ShowParams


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


def test_a_render_draws_what_is_there_once_it_has_the_lock(root):
    stale = ops.Project(root)
    assert stale.store
    ops.call("tag", {"ref": "WI-0001", "tags": ["theirs"]}, root)
    assert sync_module.render(stale) is None
    assert "theirs" in stale.config.view_path("tag-index").read_text(encoding="utf-8")


class Rival:
    """Something else that wants the store, on a thread of its own."""

    def __init__(self, monkeypatch, enter):
        self.trying, self.done, self.failed = threading.Event(), threading.Event(), []
        self.thread = threading.Thread(target=self._run, args=(enter,), daemon=True)
        real = backend._lock_file

        def lock_file(handle):
            if threading.current_thread() is self.thread:
                self.trying.set()
            return real(handle)

        monkeypatch.setattr(backend, "_lock_file", lock_file)

    def _run(self, enter):
        try:
            enter()
        except BaseException as exc:  # noqa: BLE001 - reported by `finish`
            self.failed.append(exc)
        self.done.set()

    def is_kept_out(self) -> bool:
        """Start it, and once it is at the lock, whether it stays there."""
        self.thread.start()
        assert self.trying.wait(10), f"it never tried for the lock: {self.failed}"
        return not self.done.wait(0.3)

    def finish(self) -> None:
        assert self.done.wait(30), "it never got the lock afterwards"
        assert not self.failed


@pytest.mark.parametrize("enter", [
    lambda root: backend.sync_at(root, "a hook"),
    lambda root: sync_module.render(ops.Project(root)),
    lambda root: ops.call("tag", {"ref": "WI-0002", "tags": ["theirs"]}, root),
], ids=["sync", "render", "mutation"])
def test_nothing_else_runs_between_a_load_and_its_save(root, monkeypatch, enter):
    """What wants the store while a mutation saves gets it only afterwards."""
    save, kept_out = Entity.save, []
    rival = Rival(monkeypatch, lambda: enter(root))

    def interrupted(self):
        if not kept_out:
            kept_out.append(None)
            kept_out[0] = rival.is_kept_out()
        save(self)

    monkeypatch.setattr(Entity, "save", interrupted)
    ops.call("tag", {"ref": "WI-0001", "tags": ["ours"]}, root)
    assert kept_out == [True], "it ran while the mutation was still saving"
    rival.finish()
    assert "ours" in tags(root)


@pytest.mark.parametrize("loads", [True, False])
def test_a_mutation_holds_the_store_lock_while_it_runs(root, monkeypatch, loads):
    """What `@operation` makes of any mutation, whether or not it loads the project."""
    monkeypatch.setattr(_registry, "OPERATIONS", {})
    rival = Rival(monkeypatch, lambda: backend.sync_at(root, "a hook"))

    @_registry.operation("probe", params=ShowParams, result=ShowParams, kind="mutation", loads=loads)
    def probe(params, project):
        return rival.is_kept_out()

    assert probe(None, ops.Project(root) if loads else root) is True
    rival.finish()


def test_every_mutation_is_run_that_way_and_no_query_is():
    """The same wrapper as the one proven above, by its code, on every mutation."""
    wrapper = _registry._exclusive(lambda params, project: None, True).__code__
    for name, op in ops.OPERATIONS.items():
        assert (op.run.__code__ is wrapper) == (op.kind == "mutation"), name
