"""Changing one key of a hand-written config file, leaving the rest of its text alone.

Loading the YAML and dumping it again would lose every comment in the one file
people write by hand. So the new text is cut in where the parser says the old
one is, and the result is read again: it has to say exactly what was meant, or
the edit is refused. Nothing here writes a file.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Sequence
from typing import Any

import yaml

from .errors import Refused

#: Follows the format number, for whoever meets it with a szsdlc too old to
#: read the project: those before 0.4.0 tell them to lower it.
_NOTE = "  # needs szsdlc {needs} or newer; go back with: szsdlc migrate --to <n>"
_NOTE_RE = re.compile(r"[ \t]*# needs szsdlc (?P<needs>\S+) or newer[^\r\n]*")


def replace(text: str, path: Sequence[str], new: str) -> str:
    """`text` with the key at `path`, and its value, replaced by `new`.

    `new` is one or more lines of YAML giving one key, which may be another
    key than the one it replaces. Its lines after the first are indented here.
    """
    found = _span(text, path)
    if found is None:
        raise _refused(text, f"{'.'.join(path)} is not in it")
    start, end, column = found
    lines = new.splitlines()
    indented = _newline(text).join([lines[0], *(" " * column + line for line in lines[1:])])

    wanted = copy.deepcopy(yaml.safe_load(text))
    parent = wanted
    for key in path[:-1]:
        parent = parent[key]
    del parent[path[-1]]
    parent.update(yaml.safe_load(new))
    return _checked(text, text[:start] + indented + text[end:], wanted)


def set_version(text: str, number: int, needs: str | None = None) -> str:
    """`text` with `version: <number>`, and the szsdlc it needs noted beside it."""
    new = version_line(number, needs)
    found = _span(text, ["version"])
    if found is not None:
        start, end, _ = found
        note = _NOTE_RE.match(text, end)
        end = note.end() if note else end
        # A comment of the user's own cannot share the line with the note.
        other = re.compile(r"[ \t]*#").match(text, end)
        edited = text[:start] + (f"version: {number}" if other else new) + text[end:]
    else:
        node = _compose(text)
        newline = _newline(text)
        if node is None:
            lead = newline if text and not text.endswith(("\n", "\r")) else ""
            edited = text + lead + new + newline
        else:
            at, column = node.start_mark.index, node.start_mark.column
            edited = text[:at] + new + newline + " " * column + text[at:]
    return _checked(text, edited, {**(yaml.safe_load(text) or {}), "version": number})


def version_line(number: int, needs: str | None = None) -> str:
    return f"version: {number}" + (_NOTE.format(needs=needs) if needs else "")


def needs(text: str) -> str | None:
    """The szsdlc noted beside the format number, if it still is."""
    for line in text.splitlines():
        if line.lstrip().startswith("version:"):
            found = _NOTE_RE.search(line)
            return found.group("needs") if found else None
    return None


def _compose(text: str) -> yaml.Node | None:
    return yaml.compose(text, Loader=yaml.SafeLoader)


def _span(text: str, path: Sequence[str]) -> tuple[int, int, int] | None:
    """Where the key at `path` starts, where its value ends, and the key's column."""
    node = _compose(text)
    key = None
    for name in path:
        if not isinstance(node, yaml.MappingNode):
            return None
        pair = next((pair for pair in node.value if pair[0].value == name), None)
        if pair is None:
            return None
        key, node = pair
    return (key.start_mark.index, _end(text, node), key.start_mark.column) if key else None


def _end(text: str, node: yaml.Node) -> int:
    """Where `node`'s text ends. A block's own end mark runs on over the comments after it."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style and node.value:
        last = node.value[-1]
        return _end(text, last[1] if isinstance(last, tuple) else last)
    start, end = node.start_mark.index, node.end_mark.index
    return start + len(text[start:end].rstrip())


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def _checked(before: str, after: str, wanted: Any) -> str:
    try:
        if yaml.safe_load(after) == wanted:
            return after
    except yaml.YAMLError:
        pass
    raise _refused(before, "the change would not read back as meant")


def _refused(text: str, why: str) -> Refused:
    node = _compose(text)
    if node is not None and node.flow_style:
        return Refused(".szsdlc/config.yml is written as one { … }, which cannot be changed in place.",
                       fix="write its keys on lines of their own, then run szsdlc migrate again")
    return Refused(f".szsdlc/config.yml cannot be changed in place: {why}.",
                   fix="write the part that changes without YAML anchors, then run szsdlc migrate again")
