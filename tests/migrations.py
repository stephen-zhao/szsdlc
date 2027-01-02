"""Two made-up migration steps, since szsdlc itself has none yet, and a project they apply to."""

from __future__ import annotations

from pathlib import Path

import yaml

from szsdlc import config_text
from szsdlc.migrations import Option, Question, Step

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


def _later_up(root, ask):
    _config(root, (HORIZONS, "horizons: [now, backlog]"))
    _rename_list(root, "later", "backlog")


def _later_down(root, ask):
    """Format 1 knows no list after `later`, so it asks where the items of one go."""
    path = root / "roadmaps" / "roadmap.yml"
    lists = yaml.safe_load(path.read_bytes()) if path.is_file() else {}
    unknown = [name for name in lists if name not in ("now", "backlog")]
    answers = ask(*(Question(f"list.{name}", f"format 1 has no list {name}. Where do its items go?",
                             (Option("now"), Option("backlog", "the last list, which is later in format 1")),
                             recommended="backlog") for name in unknown))
    if unknown:
        for name, to in zip(unknown, answers, strict=True):
            lists[to] += lists.pop(name)
        path.write_text(yaml.safe_dump(lists, sort_keys=False, indent=2), encoding="utf-8", newline="\n")
    _config(root, (HORIZONS, "horizons: [now, later]"))
    _rename_list(root, "backlog", "later")


def _move_up(root, ask):
    _config(root, (DIR, "dir: items"))
    (root / "work-items").rename(root / "items")


def _move_down(root, ask):
    _config(root, (DIR, "dir: work-items"))
    (root / "items").rename(root / "work-items")


TWO = Step(2, "0.5.0", "later becomes backlog", _later_up, _later_down)
THREE = Step(3, "0.6.0", "work items move to items/", _move_up, _move_down)


ENTITY = """\
---
id: WI-000{number}
title: {title}
status: groomed
opened: 2027-01-02
---
"""


def made_up(root: Path, number: int) -> Path:
    """The made-up project in format `number`, with everything that format can say."""
    at = {1: "work-items", 2: "work-items", 3: "items"}[number]
    lists = {1: ["now", "later"]}.get(number, ["now", "backlog", "someday"])
    config = CONFIG.replace("dir: work-items", f"dir: {at}").replace(
        "- now\n      - later   # one day", "\n      ".join(f"- {name}" for name in lists))
    if number > 1:
        config = config_text.set_version(config, number)
    files = {"/".join(CONFIG_AT): config,
             "roadmaps/roadmap.yml": "".join(f"{name}:\n  - WI-000{n}\n" for n, name in enumerate(lists, 1))}
    files |= {f"{at}/WI-000{n}-{name}/entity.md": ENTITY.format(number=n, title=name)
              for n, name in enumerate(lists, 1)}
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(text.encode("utf-8"))
    return root
