"""What a migration step is, and what it can ask."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..errors import BadInput


@dataclass(frozen=True)
class Option:
    """One answer to a question, and what it does where its name does not say."""

    value: str
    text: str = ""


@dataclass(frozen=True)
class Question:
    """Something a step cannot decide. While one is open, nothing is applied."""

    #: Made from what it is about, so that an answer can be prepared, and means
    #: the same when the migration is previewed and when it is applied.
    id: str
    text: str
    #: The answers there are. Without any, it takes whatever is answered.
    options: tuple[Option, ...] = ()
    recommended: str | None = None
    #: Something else than an option is an answer too.
    free: bool = False

    def check(self, answers: Mapping[str, str]) -> None:
        """Refuse an answer that is none of the options."""
        answer = answers.get(self.id)
        values = [option.value for option in self.options]
        if answer is None or self.free or not values or answer in values:
            return
        raise BadInput(f"{self.id}: {answer!r} is not one of the answers.",
                       fix=f"answer {self.id} with {self.recommended or values[0]}",
                       see=f"answers: {', '.join(values)}")


class Unanswered(Exception):
    """A step asked something that has no answer yet. Nothing it did is kept: it worked on a copy."""

    def __init__(self, questions: list[Question]):
        self.questions = questions
        super().__init__(", ".join(question.id for question in questions))


class Ask:
    """What a step asks by: `where, when = ask(Question(…), Question(…))`.

    It has the answers back, so a step that goes on has them. Ask at once what
    does not depend on another answer, since each call that is still open is a
    round of its own for whoever answers.
    """

    def __init__(self, answers: Mapping[str, str]):
        self.answers = answers
        #: Every question so far, with its answer once it has one.
        self.asked: dict[str, str | None] = {}

    def __call__(self, *questions: Question) -> list[str]:
        for question in questions:
            question.check(self.answers)
            self.asked[question.id] = self.answers.get(question.id)
        unanswered = [question for question in questions if question.id not in self.answers]
        if unanswered:
            raise Unanswered(unanswered)
        return [self.answers[question.id] for question in questions]


def _unchanged(config: dict[str, Any]) -> dict[str, Any]:
    return config


@dataclass(frozen=True)
class Step:
    """From the format before `format` to it, and back.

    `up` and `down` get the root of a copy of the project and change the files
    in it. They use none of szsdlc's operations: those follow the newest format,
    and will have moved on by the time an old step runs. They need not set the
    format number. What they cannot decide they ask, by the :class:`Ask` they get.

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
    up: Callable[[Path, Ask], None]
    down: Callable[[Path, Ask], None]
    read: Callable[[dict[str, Any]], dict[str, Any]] = _unchanged
