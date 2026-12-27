"""szsdlc inbox: unrefined ideas, oldest first."""

from __future__ import annotations



# ---------------------------------------------------------------------------
# inbox
# ---------------------------------------------------------------------------
def test_inbox_lists_only_unrefined_ideas(run, project):
    run("capture", "first thought")
    run("capture", "second thought")
    run("capture", "third thought")
    run("refine", "IDEA-0002", "--into", "work_item", "--title", "W")
    run("drop", "IDEA-0003", "--reason", "duplicate")

    code, output, _ = run("inbox")
    assert code == 0
    assert "IDEA-0001" in output
    assert "IDEA-0002" not in output
    assert "IDEA-0003" not in output


def test_inbox_shows_id_age_and_first_line(run, project):
    run("capture", "# valkey needs a sentinel quorum story\n\nmore detail\n")
    _, output, _ = run("inbox")
    row = output.strip()
    assert row.startswith("IDEA-0001")
    assert "0d" in row
    assert row.endswith("valkey needs a sentinel quorum story")
    assert len(output.strip().splitlines()) == 1


def test_an_empty_inbox_prints_nothing(run):
    code, output, err = run("inbox")
    assert code == 0 and output == "" and err == ""
