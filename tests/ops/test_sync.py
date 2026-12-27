"""The `sync` operation."""

from __future__ import annotations

import pytest

from szsdlc import ops


def test_sync_renders_then_syncs(root):
    """On the default backend the sync is a no-op, and the render is the whole of it."""
    synced = ops.call("sync", {}, root)
    assert synced.changed and not synced.incoming
    assert ops.call("sync", {}, root).changed == ()


def test_a_filesystem_failure_refuses_and_keeps_the_changes(root, monkeypatch):
    from szsdlc.errors import Refused

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr("szsdlc.sync.backend_module.sync_at", broken)
    with pytest.raises(Refused, match="disk full; changes are kept locally") as refused:
        ops.call("sync", {}, root)
    assert ops.refusal_to_data(refused.value)["fix"] == {"op": "sync", "params": {}}
