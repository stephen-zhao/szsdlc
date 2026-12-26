"""The `body_set` operation: the body replaced, and nothing else touched."""

from __future__ import annotations

from pathlib import Path

import pytest

from szsdlc import ops
from szsdlc.errors import BadInput, UnknownReference


def file_of(root, ref):
    return Path(root) / ops.call("show", {"ref": ref}, root).path


def frontmatter_of(path):
    """The bytes up to and including the closing delimiter."""
    raw = path.read_bytes()
    return raw[:raw.index(b"---", 3) + 3]


def test_the_body_is_replaced_and_returned(root):
    path = file_of(root, "WI-0001")
    ops.call("body_set", {"ref": "WI-0001", "body": "Old."}, root)
    done = ops.call("body_set", {"ref": "WI-0001", "body": "What it is.\n\n- one\n"}, root)
    assert (done.id, done.body) == ("WI-0001", "\nWhat it is.\n\n- one\n")
    text = path.read_text(encoding="utf-8")
    assert text.endswith("---\n\nWhat it is.\n\n- one\n") and "Old." not in text


@pytest.mark.parametrize("newline", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_the_frontmatter_is_left_byte_for_byte(root, newline):
    """Comments, key order, quoting and line endings are the author's."""
    path = file_of(root, "WI-0001")
    text = path.read_text(encoding="utf-8").replace(
        "status: idea", "# why it waits\nstatus:   'idea'   # not yet")
    path.write_bytes(text.replace("\n", newline).encode("utf-8"))
    before = frontmatter_of(path)

    ops.call("body_set", {"ref": "WI-0001", "body": "One\r\ntwo\nthree"}, root)

    assert frontmatter_of(path) == before
    body = path.read_bytes()[len(before):].decode("utf-8")
    assert body == newline.join(["", "", "One", "two", "three", ""])


def test_writing_back_what_was_read_changes_nothing(root):
    path = file_of(root, "WI-0001")
    done = ops.call("body_set", {"ref": "WI-0001", "body": "    code first\n\ntext"}, root)
    before = path.read_bytes()
    assert b"\n\n    code first\n" in before, "the first line keeps its indent"
    ops.call("body_set", {"ref": "WI-0001", "body": done.body}, root)
    assert path.read_bytes() == before


def test_trailing_spaces_are_the_authors(root):
    done = ops.call("body_set", {"ref": "WI-0001", "body": "One  \ntwo  \n\n\n"}, root)
    assert done.body == "\nOne  \ntwo  \n"


def test_a_rule_in_the_body_is_not_frontmatter(root):
    text = "Above\n\n---\nid: WI-9999\n---\n\nBelow"
    ops.call("body_set", {"ref": "WI-0001", "body": text}, root)
    shown = ops.call("show", {"ref": "WI-0001"}, root)
    assert (shown.id, shown.title) == ("WI-0001", "Work item one")
    found = ops.call("validate", {"limit": 0}, root).rows
    assert not [row for row in found if row.ref in ("WI-0001", "WI-9999")]


@pytest.mark.parametrize("text", ["", "  \n\t\n"])
def test_an_empty_text_is_refused_and_the_body_kept(root, text):
    ops.call("body_set", {"ref": "WI-0001", "body": "Keep me."}, root)
    with pytest.raises(BadInput, match="nothing to write") as refused:
        ops.call("body_set", {"ref": "WI-0001", "body": text}, root)
    # Running an example verbatim would replace the body with the example.
    assert ops.refusal_to_data(refused.value)["fix"] is None
    assert "Keep me." in file_of(root, "WI-0001").read_text(encoding="utf-8")


def test_an_unknown_ref_is_refused(root):
    with pytest.raises(UnknownReference):
        ops.call("body_set", {"ref": "WI-0020", "body": "x"}, root)


# ---------------------------------------------------------------------------
# An entry in a shared file
# ---------------------------------------------------------------------------


def test_a_section_entrys_neighbours_are_untouched(root):
    ops.call("capture", {"text": "the neighbour"}, root)
    neighbour = ops.call("show", {"ref": "IDEA-0002"}, root).hash
    ops.call("body_set", {"ref": "IDEA-0001", "body": "Rewritten.\n\n## Notes\n\nMore."}, root)
    assert ops.call("show", {"ref": "IDEA-0002"}, root).hash == neighbour
    shown = ops.call("show", {"ref": "IDEA-0001"}, root)
    assert shown.title == "Rewritten." and "## Notes" in shown.text


def test_a_heading_that_would_split_a_shared_file_is_refused(root):
    path = file_of(root, "IDEA-0001")
    before = path.read_bytes()
    with pytest.raises(BadInput, match="would start another entry"):
        ops.call("body_set", {"ref": "IDEA-0001", "body": "One\n\n## IDEA-0009 — two\n\nx"}, root)
    assert path.read_bytes() == before


def test_an_entry_with_its_own_file_takes_any_heading(root):
    ops.call("body_set", {"ref": "WI-0001", "body": "## IDEA-0009 — quoted\n\nx"}, root)
    assert "## IDEA-0009" in file_of(root, "WI-0001").read_text(encoding="utf-8")
