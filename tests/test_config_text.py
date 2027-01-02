"""Changing one key of a hand-written config, and nothing else of it."""

from __future__ import annotations

import pytest
import yaml

from szsdlc import config_text
from szsdlc.errors import Refused

LIST = ("roadmaps", "roadmap", "horizons")


@pytest.mark.parametrize("before,after", [
    ("", "version: 2\n"),
    ("# only a comment", "# only a comment\nversion: 2\n"),
    ("# top\n\nproject:\n  name: x\n", "# top\n\nversion: 2\nproject:\n  name: x\n"),
    ("---\nproject: {name: x}\n", "---\nversion: 2\nproject: {name: x}\n"),
    ("  project:\n    name: x\n", "  version: 2\n  project:\n    name: x\n"),
    ("# a\r\nproject:\r\n  name: x\r\n", "# a\r\nversion: 2\r\nproject:\r\n  name: x\r\n"),
    ("version: 1", "version: 2"),
    ("project: {name: x}\nversion: 1  # ours\n", "project: {name: x}\nversion: 2  # ours\n"),
])
def test_the_number_is_set_and_the_rest_stays(before, after):
    assert config_text.set_version(before, 2) == after


def test_the_szsdlc_it_needs_is_noted_replaced_and_taken_away():
    two = config_text.set_version("project: {name: x}\n", 2, "0.5.0")
    assert config_text.needs(two) == "0.5.0" and two.splitlines()[0].startswith("version: 2  # needs szsdlc 0.5.0")
    three = config_text.set_version(two, 3, "0.6.0")
    assert config_text.needs(three) == "0.6.0" and "0.5.0" not in three
    assert config_text.set_version(three, 1) == "version: 1\nproject: {name: x}\n"


def test_a_comment_of_the_users_own_on_the_line_is_kept_rather_than_the_note():
    assert config_text.set_version("version: 1 # ours\n", 2, "0.5.0") == "version: 2 # ours\n"


def test_needs_reads_only_the_number_line():
    assert config_text.needs("# needs szsdlc 9.9.9 or newer\nversion: 2\n") is None


@pytest.mark.parametrize("before,after", [
    ("roadmaps:\n  roadmap:\n    horizons: [a, b]  # mine\n    title: R\n",
     "roadmaps:\n  roadmap:\n    buckets:\n      a: {}\n  # mine\n    title: R\n"),
    ("roadmaps:\n  roadmap:\n    horizons:\n      - a   # first\n      - b\n    # about the title\n    title: R\n",
     "roadmaps:\n  roadmap:\n    buckets:\n      a: {}\n    # about the title\n    title: R\n"),
    ("roadmaps:\r\n  roadmap:\r\n    horizons:\r\n      - a\r\n\r\n# end\r\n",
     "roadmaps:\r\n  roadmap:\r\n    buckets:\r\n      a: {}\r\n\r\n# end\r\n"),
])
def test_a_value_is_replaced_by_lines_of_another_key(before, after):
    got = config_text.replace(before, LIST, "buckets:\n  a: {}")
    assert yaml.safe_load(got) == yaml.safe_load(after)
    # What follows the value stays; a comment inside it went with it.
    assert [line[line.index("#"):] for line in got.splitlines() if "#" in line] == \
           [line[line.index("#"):] for line in after.splitlines() if "#" in line]
    assert got.count("\r") == (got.count("\n") if "\r" in before else 0)


def test_a_config_on_one_line_is_refused_with_what_to_do():
    with pytest.raises(Refused) as refused:
        config_text.set_version("{project: {name: x}}\n", 2)
    assert "lines of their own" in refused.value.fix


def test_what_would_not_read_back_as_meant_is_refused():
    """The list is an alias, so what would be cut is the other list."""
    text = "x: &l [a]\nroadmaps:\n  roadmap:\n    horizons: *l\n"
    with pytest.raises(Refused, match="in place"):
        config_text.replace(text, LIST, "horizons: [b]")


def test_a_key_that_is_not_there_is_refused():
    with pytest.raises(Refused, match="roadmaps.roadmap.horizons is not in it"):
        config_text.replace("project: {name: x}\n", LIST, "horizons: [b]")
