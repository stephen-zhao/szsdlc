"""A project names its own blocking relation; `next` and a reopen follow it."""

from __future__ import annotations

import pytest
import yaml

from szsdlc import config as C

BLOCKED_BY = {
    "inverse": "holds_back",
    "source_types": ["work_item"],
    "target_types": ["work_item"],
    "cardinality": "many",
    "acyclic": True,
}


def configure(project, override):
    path = project.root / C.CONFIG_DIRNAME / C.CONFIG_FILENAME
    path.write_text(yaml.safe_dump(override, sort_keys=False), encoding="utf-8")


@pytest.fixture
def blocked_by(run, project):
    """`blocked_by` blocks; `depends_on` is still declared but no longer does."""
    configure(project, {"relations": {"blocked_by": BLOCKED_BY},
                        "dependency_relation": "blocked_by"})
    for title in ("Foundation", "Held back", "Merely related"):
        run("new", "work_item", "--title", title)
    for ref in ("WI-0001", "WI-0002", "WI-0003"):
        run("set", ref, "status=groomed")
        run("set", ref, "status=ready")
        run("schedule", ref, "--horizon", "now")
    run("link", "WI-0002", "blocked_by", "WI-0001")
    run("link", "WI-0003", "depends_on", "WI-0001")
    return project


def test_next_holds_back_what_the_declared_relation_blocks(run, blocked_by):
    code, output, err = run("next")
    assert code == 0, err
    listed = {line.split()[0] for line in output.splitlines()}
    assert "WI-0002" not in listed
    # depends_on is just a relation here, so it holds nothing back.
    assert {"WI-0001", "WI-0003"} <= listed


def test_a_reopen_names_what_the_declared_relation_blocks_again(run, blocked_by):
    run("set", "WI-0001", "status=dropped")
    code, output, err = run("set", "WI-0001", "status=ready", "--force",
                            "--reason", "back on")
    assert code == 0, err
    assert "blocks again: WI-0002" in output
    assert "WI-0003" not in output


def test_an_undeclared_dependency_relation_is_a_config_error(run, project):
    configure(project, {"dependency_relation": "blocked_by"})
    code, _, err = run("next")
    assert code == 5
    assert "dependency_relation" in err and "'blocked_by' is not a declared relation" in err


def test_no_dependency_relation_means_nothing_blocks(run, project):
    """The default names depends_on; a project without it is not misconfigured."""
    configure(project, {"relations": {"depends_on": None}})
    run("new", "work_item", "--title", "Alone")
    run("set", "WI-0001", "status=groomed")
    run("set", "WI-0001", "status=ready")
    run("schedule", "WI-0001", "--horizon", "now")
    code, output, err = run("next")
    assert code == 0, err
    assert "WI-0001" in output
