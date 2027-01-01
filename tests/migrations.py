"""Two made-up migration steps, since szsdlc itself has none yet, and a project they apply to."""

from __future__ import annotations

from pathlib import Path

from szsdlc import config_text, migrate

CONFIG = """\
# Our project.
project:
  name: demo   # the short name

roadmaps:
  roadmap:
    # Soonest first.
    horizons:
      - now
      - later   # one day
    # Nothing has to be scheduled.
    requires_scheduling: {_replace: true}

entity_types:
  work_item:
    dir: work-items  # where they are
"""

CONFIG_AT = (".szsdlc", "config.yml")


def _config(root: Path, *edits) -> None:
    path = root.joinpath(*CONFIG_AT)
    text = path.read_bytes().decode("utf-8")
    for key, new in edits:
        text = config_text.replace(text, key, new)
    path.write_bytes(text.encode("utf-8"))


HORIZONS = ("roadmaps", "roadmap", "horizons")
DIR = ("entity_types", "work_item", "dir")


def _rename_list(root: Path, old: str, new: str) -> None:
    path = root / "roadmaps" / "roadmap.yml"
    if path.is_file():  # nothing has been scheduled otherwise
        path.write_bytes(path.read_bytes().replace(f"\n{old}:".encode(), f"\n{new}:".encode()))


def _later_up(root):
    _config(root, (HORIZONS, "horizons: [now, backlog]"))
    _rename_list(root, "later", "backlog")


def _later_down(root):
    _config(root, (HORIZONS, "horizons: [now, later]"))
    _rename_list(root, "backlog", "later")


def _move_up(root):
    _config(root, (DIR, "dir: items"))
    (root / "work-items").rename(root / "items")


def _move_down(root):
    _config(root, (DIR, "dir: work-items"))
    (root / "items").rename(root / "work-items")


TWO = migrate.Step(2, "0.5.0", "later becomes backlog", _later_up, _later_down)
THREE = migrate.Step(3, "0.6.0", "work items move to items/", _move_up, _move_down)
