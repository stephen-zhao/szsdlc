"""Sync: render, then sync the project sdlc store through its sdlc backend.

The workflow operation, as against :meth:`szsdlc.backend.Backend.sync`,
which is the mechanism one backend uses. The difference is the render, and this
module exists because that render has to happen in exactly one place.

It cannot go inside a backend. :mod:`szsdlc.backend` is about *where files
live* and knows nothing about entities, views or templates; teaching every
implementation to draw would invert that, and a second backend would either
repeat it or forget it.

It cannot go in each caller either, which is what it did before: six paths
reached a backend and two of them — `SessionStart` and `UserPromptSubmit` —
sent without rendering, so a session killed mid-turn left unrendered edits that
the next session committed and pushed. The rule is "nothing records or sends a
stale view", and a rule held by convention in six places is a rule with two
exceptions nobody noticed.

So: one function, above both layers, called by the CLI and by every hook.

Rendering is **tolerant** here, as it is in the edit hook. A project that will
not load, or a template that will not draw, is `validate`'s to report — it must
not fail the command that just worked, and must not stop the sync. Sending
a stale view is bad; refusing to send someone's work because a template is
broken is worse.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from . import backend as backend_module

if TYPE_CHECKING:  # pragma: no cover
    from collections.abc import Callable
    from pathlib import Path

    from .backend import SyncReport


def run(session, reason: str, *, only_if_changed: bool = False,
        keep_hand_edited: bool = False,
        should_render: bool = True,
        on_render_error: Callable[[Exception], None] | None = None,
        report_unsyncable: bool = False,
        unless_changed: Path | None = None,
        ) -> SyncReport | None:
    """Render `session`'s project, then sync its backend.

    Args:
        session: A loaded `Project`. Rendering reads its entities again.
        reason: What this sync is for; a git backend uses it as the
            commit subject, so it reads as history: "turn end", not "sync".
        only_if_changed: Skip the sync when the store holds nothing unsent
            (but see `report_unsyncable`, which still reads locally then).
        keep_hand_edited: Leave a generated file whose body no longer matches
            its own hash. Set by the turn-end hook, which nobody asked for and
            which cannot recover text it overwrites.
        should_render: False to sync without drawing first: for a caller that
            draws by itself, or is configured not to (`render_on_turn_end` off).
            The sync still happens: what someone chooses not to redraw is
            not work they chose not to keep.
        on_render_error: Called with the exception when the render failed.
            Tolerance is the default, not silence: a caller that can say
            something useful about a failed draw gets the chance to.

        report_unsyncable: With `only_if_changed` and nothing unsent, still
            report files the backend cannot send, such as ignored ones. Set
            by the terminal path, which has no turn-end sync to say it.
        unless_changed: A file this change was decided on. Nothing is sent when
            somebody else has changed it meanwhile; the report says so.

    Returns:
        The backend's report, or None when there was nothing to do (or, with
        `report_unsyncable`, the report on files it cannot send).
    """
    with backend_module.store_lock(session.config.root):  # drawn and sent as one step
        if should_render:
            failure = render(session, keep_hand_edited=keep_hand_edited)
            if failure is not None and on_render_error is not None:
                on_render_error(failure)
        return backend_module.sync_at(session.config.root, reason,
                                      only_if_changed=only_if_changed,
                                      report_unsyncable=report_unsyncable,
                                      unless_changed=unless_changed)


def render(session, *, keep_hand_edited: bool = False) -> Exception | None:
    """The render half, for a caller that is not about to send anything.

    A project that has to be migrated is not drawn: its views are files of its
    old format, and the migration draws them.

    Returns what went wrong rather than raising it, so a caller chooses
    between reporting it and ignoring it without having to choose between
    reporting it and working.

    Holds the store's lock and reads the entities inside it, so no write lands
    between reading them and writing the views (WI-0085). What `session` had
    read before is forgotten: it may predate a write made while this waited.
    """
    from . import migrate
    from . import render as render_module
    from .graph import Graph

    if migrate.needed(session.config):
        return None
    try:
        with backend_module.store_lock(session.config.root):
            if migrate.has_moved(session.config):
                return None  # the migration drew them, and `session` would draw its old format
            session.forget()
            graph = Graph(session.config, session.store, session.ids)
            render_module.render(session.config, session.store, graph,
                                 should_keep_hand_edited=keep_hand_edited)
    except Exception as exc:  # noqa: BLE001 - never break a caller over a redraw
        return exc
    return None
