"""What a migration step is, and what it can ask."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Question:
    """Something a step cannot decide. While one is open, nothing is applied."""

    id: str
    text: str


def _unchanged(config: dict[str, Any]) -> dict[str, Any]:
    return config


@dataclass(frozen=True)
class Step:
    """From the format before `format` to it, and back.

    `up` and `down` get the root of a copy of the project and change the files
    in it. They use none of szsdlc's operations: those follow the newest format,
    and will have moved on by the time an old step runs. They need not set the
    format number, and may return the questions they have.

    What the format they lead to cannot say is never dropped quietly: they ask
    where it goes, or raise :class:`~szsdlc.errors.Refused` and name it.

    `read` is how a project still in the format before is read: it gets that
    project's own config, before the defaults are merged in, and returns it as
    this format says the same. It also pins any default this format changes.
    """

    format: int
    #: The first szsdlc that knows this format.
    szsdlc: str
    title: str
    up: Callable[[Path], Iterable[Question] | None]
    down: Callable[[Path], Iterable[Question] | None]
    read: Callable[[dict[str, Any]], dict[str, Any]] = _unchanged
