"""szsdlc body: an entity's body, the Markdown after its frontmatter.

`body` is the domain and `set` the action under it, as with `assignee`. Reading
one is `show`'s, which gives the whole text and the hash to pass as `expect`.

`set` replaces the body whole and leaves the frontmatter byte for byte. It is
the one way to write a body without writing the file, so a caller that may not
touch files (a viewer) still can, behind the same precondition as every write.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..errors import BadInput
from . import _views
from ._precondition import entity_for
from ._project import Project
from ._registry import operation
from ._types import Data


@dataclass(frozen=True)
class BodySetParams(Data):
    ref: str
    #: The whole new body, as Markdown, without frontmatter.
    body: str
    expect: str | None = None


@dataclass(frozen=True)
class BodySetResult(Data):
    id: str
    #: The body as stored now.
    body: str


@operation("body_set", params=BodySetParams, result=BodySetResult, kind="mutation")
def body_set(params: BodySetParams, project: Project) -> BodySetResult:
    entity = entity_for(project, params.ref, params.expect)
    # A placeholder, not a runnable example: running an example would replace
    # the body with it.
    fix = f"szsdlc body set {entity.id.text} <text>"
    if not params.body.strip():
        # An empty pipe is far likelier than a wish to erase the body.
        raise BadInput("body set: nothing to write: the body was empty.", fix=fix)
    heading = entity.splitting_heading(params.body)
    if heading is not None:
        raise BadInput(
            f"body set: the heading \"## {heading}\" would start another entry: "
            f"{entity.type.name} entries share one file, split at such headings.",
            fix=fix, see="use another heading level, such as ###",
        )
    entity.set_body(params.body)
    entity.save()
    _views.redraw(project)
    return BodySetResult(entity.id.text, entity.body)
