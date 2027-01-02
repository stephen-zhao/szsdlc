"""The steps between the formats a project can be in, each a module `to_<format>` with its `STEP`.

How to write one: `docs/reference.md`, "Changing the project format".
"""

from __future__ import annotations

from ._step import Option, Question, Step

__all__ = ["STEPS", "Option", "Question", "Step"]

#: Every step, in order: the first leads to format 2. Never changed once released.
STEPS: tuple[Step, ...] = ()
