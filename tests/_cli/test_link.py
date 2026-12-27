"""szsdlc link and unlink: one edge, authored on one side."""

from __future__ import annotations


from .conftest import entities


# ---------------------------------------------------------------------------
# link / unlink
# ---------------------------------------------------------------------------
def test_link_reports_the_edge_and_its_generated_inverse(run, project):
    run("new", "epic", "--title", "E")
    run("new", "work_item", "--title", "W")
    code, output, _ = run("link", "WI-0001", "parent", "EPIC-0001")
    assert code == 0
    assert output.strip() == "WI-0001 parent EPIC-0001  (EPIC-0001 children WI-0001)"

    text = entities(project).by_text("EPIC-0001").path.read_text(encoding="utf-8")
    assert "children" not in text


def test_a_single_valued_relation_replaces_rather_than_appends(run, project):
    for title in ("A", "B"):
        run("new", "epic", "--title", title)
    run("new", "work_item", "--title", "W")
    run("link", "WI-0001", "parent", "EPIC-0001")
    run("link", "WI-0001", "parent", "EPIC-0002")
    assert entities(project).by_text("WI-0001").targets("parent") == ["EPIC-0002"]


def test_a_many_relation_appends(run, project):
    for title in ("A", "B"):
        run("new", "requirement", "--title", title)
    run("new", "work_item", "--title", "W")
    run("link", "WI-0001", "implements", "REQ-0001")
    run("link", "WI-0001", "implements", "REQ-0002")
    assert entities(project).by_text("WI-0001").targets("implements") == \
        ["REQ-0001", "REQ-0002"]


def test_unlink_reports_what_remains(run, project):
    for title in ("A", "B"):
        run("new", "requirement", "--title", title)
    run("new", "work_item", "--title", "W")
    run("link", "WI-0001", "implements", "REQ-0001")
    run("link", "WI-0001", "implements", "REQ-0002")

    code, output, _ = run("unlink", "WI-0001", "implements", "REQ-0001")
    assert code == 0
    assert output.strip() == "WI-0001 implements: REQ-0002"


def test_a_dangling_edge_can_still_be_unlinked(run, seeded, project):
    """The one moment the target genuinely cannot be resolved."""
    entity = entities(project).by_text("WI-0001")
    entity.set_relation("implements", ["REQ-0420"])
    entity.save()
    code, output, _ = run("unlink", "WI-0001", "implements", "REQ-0420")
    assert code == 0
    assert output.strip() == "WI-0001 implements: (none)"
