"""Every consistency rule, one function each.

`render` renders an invalid project happily; this is what objects. That is only
coherent because *project* validity and *model* validity are different things:
a finding here is always a statement about the user's work. A broken model
invariant is a szsdlc bug and raises an internal error instead, and the two
must never be conflated in output.

Errors block. Warnings are signals — a tag used once, an inbox going stale —
that a reasonable person may ignore today and act on next week. Nothing is
promoted from one to the other by accident: the level is stated at the rule.

Staleness of generated files is a rule here like any other, implemented with
the render module's `compare()` primitive. `validate` is the umbrella;
rendering is a mechanism it borrows. That is why there is no `render --check` —
CI and pre-commit ask one question, not two.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

from . import atomic, migrate
from .config import Config, EntityType
from .context import age_days
from .errors import BadInput
from .graph import Finding, Graph
from .ids import TOMBSTONE_FILENAME
from .model import Entity, EntityStore
from .roadmap import Roadmap, load_all as load_roadmaps, scheduling_findings
from .text import near_duplicates

_WIKILINK = re.compile(r"\[\[([^\]|#]+)")
_MD_LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def _settled_status(entity_type: EntityType) -> str | None:
    """The last non-terminal status: a definition that is fully valid.

    Read off the workflow rather than named, so the "an approved requirement
    nobody implements" rule works for a project that calls it `ratified`. None
    where that is a phase still under way: such a type has no settled status.
    """
    non_terminal = [state for state in entity_type.workflow.states.values()
                    if not state.terminal]
    if not non_terminal or non_terminal[-1].phase in ("queued", "active"):
        return None
    return non_terminal[-1].name


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def unparseable_files(store: EntityStore, graph: Graph) -> list[Finding]:
    leftover = {finding.ref for finding in converted_but_present(store, graph)}
    return [
        Finding(kind="unparseable", ref=broken.ref,
                message=f"{broken.path.name} could not be read: {broken.error}",
                fix=f"correct {broken.path}")
        for broken in store.unparseable if broken.ref not in leftover
    ]


def duplicate_ids(config: Config, store: EntityStore) -> list[Finding]:
    """One id claimed twice, reported with both places it was found.

    A `dynamic` type is where this now most often comes from: a relayout writes
    the new layout before removing the old one, deliberately, so that an
    interrupted one leaves the id claimed twice rather than not at all. Both
    places are named, because that is the whole difference between a report and
    a riddle.
    """
    findings = []
    for entity_id, path in store.duplicates:
        original = store.get(entity_id)
        where = original.path if original else None
        entity_type = config.type_for_prefix(entity_id.prefix)
        if where == path:
            message = f"claimed twice inside {path}"
        else:
            message = f"claimed by two paths: {where or '(unreadable)'} and {path}"
        findings.append(Finding(
            kind="duplicate-id", ref=entity_id.text,
            message=message,
            fix=f"szsdlc convert {entity_id.text} {entity_type.name}",
        ))
    return findings


def frontmatter_violations(config: Config, store: EntityStore) -> list[Finding]:
    from .model import schema_findings

    findings = []
    for entity in store:
        for message in schema_findings(config, entity):
            findings.append(Finding(
                kind="frontmatter", ref=entity.id.text, message=message,
                fix=f"szsdlc show {entity.id.text}",
            ))
    return findings


def name_mismatches(store: EntityStore) -> list[Finding]:
    """An on-disk name that does not open with the id's canonical form.

    A warning rather than an error: `WI-7-foo` still loads and still resolves,
    it just does not sort next to `WI-0007`.
    """
    findings = []
    for entity in store:
        name = entity.stored_name
        if not name.startswith(entity.id.text):
            findings.append(Finding(
                kind="name-mismatch", ref=entity.id.text, level="warning",
                message=f"stored as {name!r}, which does not open with {entity.id.text}",
                fix=f"rename it to {entity.id.text}-<slug>",
            ))
    return findings


def unknown_statuses(store: EntityStore) -> list[Finding]:
    from .workflow import way_on

    findings = []
    for entity in store:
        if entity.status is None or entity.status in entity.type.workflow.states:
            continue
        findings.append(Finding(
            kind="unknown-status", ref=entity.id.text,
            message=f"status {entity.status!r} is not in the {entity.type.name} workflow",
            fix=way_on(entity),
        ))
    return findings


# ---------------------------------------------------------------------------
# Relations
# ---------------------------------------------------------------------------


def tombstoned_references(graph: Graph) -> list[Finding]:
    """A warning, not an error: the reference still resolves. The fix is a
    rewrite so the indirection does not accumulate."""
    return [
        Finding(kind="tombstoned-ref", ref=edge.source.text, level="warning",
                message=(f"{edge.kind} points at {edge.target.redirected_from}, which "
                         f"was converted to {edge.target.entity_id.text}"),
                fix=(f"szsdlc unlink {edge.source.text} {edge.kind} "
                     f"{edge.target.redirected_from}"))
        for edge in graph.redirected()
    ]


def converted_but_present(store: EntityStore, graph: Graph) -> list[Finding]:
    """An entity whose id a tombstone redirects: `convert` stopped before deleting it.

    Its references already reach the new entity, so this one is a leftover, or
    what is left of its directory. Without the new entity it may be the only
    copy, so then the tombstone is what has to go.
    """
    tombstones = graph.ids.tombstones
    broken = {entry.ref: entry for entry in store.unparseable}
    left = [(entity.id.text, entity.home or entity.path, entity.layout == "section") for entity in store]
    left += [(ref, entry.path.parent, False) for ref, entry in broken.items() if not entry.path.exists()]
    findings = []
    for ref, where, shares_file in left:
        if ref not in tombstones or (new := tombstones.resolve(ref)) in broken:
            continue  # an unreadable new entity is reported as that, and comes first
        if store.by_text(new):
            message = f"was converted to {new} but still exists in {where}"
            fix = f"delete its section from {where}" if shares_file else f"delete {where}"
        else:
            message = f"is recorded as converted to {new}, which does not exist"
            fix = f"delete the line for {ref} from {tombstones.path}"
        findings.append(Finding(kind="tombstoned-exists", ref=ref, message=message, fix=fix))
    return findings


# ---------------------------------------------------------------------------
# Status against reality
# ---------------------------------------------------------------------------


def gate_disagreements(store: EntityStore) -> list[Finding]:
    """An entity sitting in a status whose own entry conditions it fails.

    Only reachable by hand-editing, which is exactly why it is checked: `set`
    refuses to create the state, and a file people edit is a file that will
    hold it.
    """
    from .workflow import unmet_gates

    findings = []
    for entity in store:
        if entity.status is None:
            continue
        for gate in unmet_gates(entity, entity.status):
            findings.append(Finding(
                kind="gate-disagreement", ref=entity.id.text,
                message=f"is {entity.status} but {gate.reason}",
                fix=gate.remedy,
            ))
    return findings


def unheld_items(store: EntityStore) -> list[Finding]:
    """Items queued for, or being worked on by, nobody."""
    from .ops.assignee import holder, wants_holder

    return [Finding(kind="unheld", ref=entity.id.text, level="warning",
                    message=f"is {entity.status} but nobody holds it",
                    fix=f"szsdlc assignee set {entity.id.text} --who <name>")
            for entity in store if wants_holder(entity) and holder(entity) is None]


def held_in_vain(store: EntityStore) -> list[Finding]:
    """Items with a holder where nobody has one: finished, in review, waiting for the owner, or closed."""
    from .ops.assignee import holder, wants_holder

    findings = []
    for entity in store:
        who, step = holder(entity), entity.type.workflow.step_of(entity.status)
        if who is None or step is None or wants_holder(entity) or not (step.phases or entity.is_terminal):
            continue
        findings.append(Finding(
            kind="held", ref=entity.id.text, level="warning",
            message=f"is {entity.status}, where nobody holds it, but it is assigned to {who}",
            fix=f"szsdlc assignee clear {entity.id.text} --who {shlex.quote(who)}"))
    return findings


def idle_reviews(store: EntityStore) -> list[Finding]:
    """Items in review that no reviewer is going to finish as they stand."""
    from .ops.review import idle

    return [Finding(kind="unheld", ref=entity.id.text, level="warning",
                    message=f"is {entity.status} but nobody is reviewing it", fix=fix)
            for entity in store if (fix := idle(entity)) is not None]


def progress_disagreements(store: EntityStore) -> list[Finding]:
    """Work whose tasks are all ticked and which nobody has moved on."""
    from .ops.assignee import is_built
    from .workflow import command_for, suggested_next

    findings = []
    for entity in store:
        progress = entity.progress
        if progress is None or not progress.total:
            continue
        if progress.complete and not entity.is_terminal and not is_built(entity):
            findings.append(Finding(
                kind="progress-disagreement", ref=entity.id.text, level="warning",
                message=f"every task is ticked but status is {entity.status}",
                fix=command_for(entity, suggested_next(entity)),
            ))
    return findings


# ---------------------------------------------------------------------------
# Definitions against delivery
# ---------------------------------------------------------------------------


def uncovered_definitions(store: EntityStore, graph: Graph) -> list[Finding]:
    findings = []
    for entity in store.with_flag("persistent"):
        settled = _settled_status(entity.type)
        if settled is None or entity.status != settled:
            continue
        for name, declaration in entity.type.derived.items():
            if declaration.kind != "has_incoming" or graph.derive(entity, name):
                continue
            findings.append(Finding(
                kind="uncovered", ref=entity.id.text, level="warning",
                message=f"is {entity.status} but nothing {declaration.relation} it",
                fix=f"szsdlc list --uncovered",
            ))
    return findings


def unsettled_definitions(config: Config, store: EntityStore,
                          graph: Graph) -> list[Finding]:
    """Work delivering against a definition that is not yet — or no longer — valid."""
    findings = []
    for entity in store:
        for relation in config.relations_from(entity.type.name):
            for target in graph.targets(entity, relation.name):
                if not target.resolved:
                    continue
                definition = store.get(target.entity_id)
                if definition is None or not definition.type.persistent:
                    continue
                settled = _settled_status(definition.type)
                if settled is None or definition.status == settled:
                    continue
                findings.append(Finding(
                    kind="unsettled-definition", ref=entity.id.text, level="warning",
                    message=(f"{relation.name} {definition.id.text}, which is "
                             f"{definition.status} rather than {settled}"),
                    fix=f"szsdlc set {definition.id.text} status={settled}",
                ))
    return findings


# ---------------------------------------------------------------------------
# Intake
# ---------------------------------------------------------------------------


def intake_findings(config: Config, store: EntityStore, graph: Graph) -> list[Finding]:
    threshold = int((config.data.get("validate") or {}).get("inbox_stale_days", 0))
    findings = []

    for entity in store.with_flag("intake"):
        workflow = entity.type.workflow
        completed = workflow.completed_status

        if entity.status == completed and not graph.incoming(entity):
            findings.append(Finding(
                kind="intake-childless", ref=entity.id.text,
                message=f"is {completed} but nothing was spawned from it",
                fix=f"szsdlc refine {entity.id.text} --into "
                    f"{_first_typed(config)}",
            ))

        if threshold and entity.status == workflow.initial:
            age = age_days(entity)
            if age is not None and age > threshold:
                findings.append(Finding(
                    kind="intake-stale", ref=entity.id.text, level="warning",
                    message=f"has sat in {entity.status} for {age} days",
                    fix=f'szsdlc drop {entity.id.text} --reason "went nowhere"',
                ))
    return findings


def _first_typed(config: Config) -> str:
    return next((t.name for t in config.entity_types.values() if not t.intake),
                "work_item")


# ---------------------------------------------------------------------------
# Tags — warnings only, never errors
# ---------------------------------------------------------------------------


def tag_findings(config: Config, store: EntityStore) -> list[Finding]:
    settings = config.data.get("validate") or {}
    distance = int(settings.get("tag_near_duplicate_distance", 0))
    singleton_threshold = int(settings.get("tag_singleton_threshold", 0))

    counts: dict[str, int] = {}
    unnormalized: list[Finding] = []
    for entity in store:
        for tag in entity.tags:
            counts[tag] = counts.get(tag, 0) + 1
        if entity.raw_tags != entity.tags:
            unnormalized.append(Finding(
                kind="tag-unnormalized", ref=entity.id.text, level="warning",
                message=f"tags are stored unnormalized: {', '.join(entity.raw_tags)}",
                fix=f"szsdlc tag {entity.id.text} {' '.join(entity.tags)}",
            ))

    findings = list(unnormalized)

    for left, right in near_duplicates(list(counts), max_distance=distance):
        findings.append(Finding(
            kind="tag-near-duplicate", ref=left, level="warning",
            message=f"is one edit from {right!r} — likely the same concept, split",
            fix=f"szsdlc list --tag {left}",
        ))

    if singleton_threshold and len(counts) > singleton_threshold:
        for tag, count in sorted(counts.items()):
            if count == 1:
                findings.append(Finding(
                    kind="tag-singleton", ref=tag, level="warning",
                    message=f"is used once across {len(counts)} tags",
                    fix=f"szsdlc list --tag {tag}",
                ))
    return findings


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def orphan_files(config: Config, store: EntityStore) -> list[Finding]:
    """A file in an entity's directory that the type never declared.

    Skipped for a `dynamic` type that declares no artifacts at all. Such a type
    has said the opposite of a fixed artifact set: an entry earns a directory
    precisely because something turned up that has to live beside it, and its
    name could not have been known in advance. A type that *does* declare
    artifacts is still held to them.
    """
    findings = []
    for entity in store:
        if entity.home is None:
            continue
        if entity.type.is_dynamic_layout and not entity.type.artifacts:
            continue
        allowed = set(entity.type.artifacts) | {config.entity_filename}
        # Only at the top: a folder of images would be a warning for each.
        for path in sorted(entity.home.iterdir()):
            if (path.name not in allowed and path.is_file() and not atomic.is_temporary(path)
                    and entity.artifact_path(path.name) is not None):
                findings.append(Finding(
                    kind="orphan-file", ref=entity.id.text, level="warning",
                    message=f"{path.name} is not a declared artifact of "
                            f"{entity.type.name}",
                    fix=f"add {path.name} to entity_types.{entity.type.name}.artifacts",
                ))
    return findings


def artifacts_outside(config: Config, store: EntityStore) -> list[Finding]:
    """A link out of its entity, declared as an artifact or not: neither read, copied nor written."""
    findings = []
    for entity in store:
        if entity.home is None:
            continue
        links = {path.name for path in entity.home.iterdir() if path.is_symlink()}
        for name in sorted((links | set(entity.type.artifacts)) - {config.entity_filename}):
            if entity.artifact_path(name) is None:
                findings.append(Finding(
                    kind="artifact-outside", ref=entity.id.text,
                    message=f"{name} is a link out of {entity.home}, so it is not used",
                    fix=f"replace {entity.home / name} with a file",
                ))
    return findings


def links_outside(config: Config) -> list[Finding]:
    """Links that lead out of the project from where szsdlc writes, which it refuses to follow (WI-0110).

    Only there: a project may share its repository with code, whose links are
    none of szsdlc's business. A link among an entity's artifacts is
    `artifacts_outside`'s to report.
    """
    root, paths = config.root, config.data["paths"]
    written = [root / ".szsdlc" / TOMBSTONE_FILENAME]
    written += [root / paths["roadmaps"] / f"{name}.yml" for name in config.roadmaps]
    written += [root / paths["views"] / view.output for view in config.views.values()]
    written += [root / paths["records"] / record.output for record in config.records.values()]
    for entity_type in config.entity_types.values():
        directory = root / paths["entities"] / entity_type.dir
        written.append(directory)
        if directory.is_dir() and _link_outside(directory, root) is None:
            entries = sorted(directory.iterdir())
            written += entries
            written += [entry / config.entity_filename for entry in entries if entry.is_dir()]

    links = dict.fromkeys(link for path in written if (link := _link_outside(path, root)) is not None)
    return [Finding(
        kind="link-outside", ref=link.relative_to(root).as_posix(),
        message=f"is a link to {os.path.realpath(link)}, which is not one of the project's files; "
                "szsdlc will not write there",
        fix=f"remove {link}, or replace it with a real file or folder",
    ) for link in links]


def _link_outside(path: Path, root: Path) -> Path | None:
    """The first link on the way from `root` to `path` that leads out, if one does."""
    for part in reversed([path, *path.parents]):
        if part != root and part.is_relative_to(root) and part.is_symlink() and atomic.is_outside(part, root):
            return part
    return None


def broken_links(config: Config, store: EntityStore, graph: Graph) -> list[Finding]:
    """Wikilinks and relative markdown links that point nowhere."""
    findings = []
    known = {entity.id.text.lower() for entity in store}

    for entity in store:
        sources = [(config.entity_filename, entity.body)]
        for artifact in entity.type.artifacts:
            text = entity.read_artifact(artifact)
            if text is not None:
                sources.append((artifact, text))

        for where, text in sources:
            for match in _WIKILINK.finditer(text):
                target = match.group(1).strip()
                if target.lower() in known:
                    continue
                try:
                    resolved = graph.ids.parse(target).text.lower()
                except BadInput:
                    resolved = None
                if resolved in known:
                    continue
                findings.append(Finding(
                    kind="broken-wikilink", ref=entity.id.text,
                    message=f"{where} links to [[{target}]], which does not exist",
                    fix=f"szsdlc list --limit 20",
                ))

            base = entity.home or entity.path.parent
            for match in _MD_LINK.finditer(text):
                href = match.group(1)
                if "://" in href or href.startswith(("#", "mailto:")):
                    continue
                if (base / href.split("#", 1)[0]).exists():
                    continue
                findings.append(Finding(
                    kind="broken-link", ref=entity.id.text,
                    message=f"{where} links to {href}, which does not exist",
                    fix=f"correct the link in {(base / where)}",
                ))
    return findings


def stale_generated(config: Config, store: EntityStore, graph: Graph,
                    roadmaps: dict[str, Roadmap]) -> list[Finding]:
    """Generated files that would change if regenerated, or were typed into."""
    from . import render as render_module

    findings = []
    renderer = render_module.Renderer(config, store, graph, roadmaps)

    # A record whose dataset is missing, malformed or off-schema cannot be
    # rendered at all. `render` skips it so one bad file cannot take down every
    # other generated view; saying so is this command's job.
    for problem in renderer.record_problems():
        findings.append(Finding(
            kind="broken-record", ref="record",
            message=problem.problem.rstrip("."),
            fix=problem.fix or "szsdlc validate --verbose",
        ))

    # A view whose project-supplied template cannot render is skipped by
    # `render` for the same reason, and is the project's to fix.
    for name, problem in renderer.view_problems():
        findings.append(Finding(
            kind="broken-view", ref=name,
            message=problem.problem.rstrip("."),
            fix=problem.fix or "szsdlc validate --verbose",
        ))

    for item in renderer.all():
        if not item.path.is_file():
            findings.append(Finding(
                kind="missing-generated", ref=item.name,
                message=f"{item.path.name} has never been generated",
                fix="szsdlc render",
            ))
            continue

        text = render_module.read_generated(item.path)  # LF, whatever the checkout did
        if render_module.hand_edited(text):
            # Distinguished from staleness on purpose: this one loses work.
            findings.append(Finding(
                kind="hand-edited", ref=item.name,
                message=f"{item.path.name} was edited by hand; the next render "
                        f"will overwrite it",
                fix="szsdlc render",
            ))
        elif text != item.content:
            findings.append(Finding(
                kind="stale-generated", ref=item.name,
                message=f"{item.path.name} is out of date",
                fix="szsdlc render",
            ))
    return _collapse_by_kind(findings)


#: Below this, naming each file is more useful than counting them.
COLLAPSE_THRESHOLD = 3


def _collapse_by_kind(findings: list[Finding]) -> list[Finding]:
    """Fold a repeated generated-file finding into one row.

    Every view being absent is *one* fact about the project — nobody has run
    `render` yet — and a fresh project has eight of them. Reported one per file
    they fill nearly half a 20-row budget with the same instruction, which
    trains a reader to skim exactly the output that must not be skimmed.
    Hand-edited files stay itemised at any count: which file lost work is the
    whole content of that finding.
    """
    kept: list[Finding] = []
    by_kind: dict[str, list[Finding]] = {}
    for finding in findings:
        if finding.kind in ("missing-generated", "stale-generated"):
            by_kind.setdefault(finding.kind, []).append(finding)
        else:
            kept.append(finding)

    for kind, group in by_kind.items():
        if len(group) < COLLAPSE_THRESHOLD:
            kept.extend(group)
            continue
        state = "have never been generated" if kind == "missing-generated" \
            else "are out of date"
        kept.append(Finding(
            kind=kind, ref="generated",
            message=f"{len(group)} generated files {state} "
                    f"({', '.join(f.ref for f in group[:3])}, …)",
            fix="szsdlc render",
        ))
    return kept


# ---------------------------------------------------------------------------
# Assembly
# ---------------------------------------------------------------------------


#: Most severe first, and within a level, in the order declared here — so two
#: runs against the same project always report in the same order.
def stale_records(config: Config) -> list[Finding]:
    """What in the record of project sdlc stores no longer holds, for this project only (WI-0067).

    The record is per user and this is a project's check, so another project's
    entry (an unmounted drive, a deleted checkout) is not a finding here;
    `szsdlc backend` lists them all. Warnings: the record never blocks work,
    and nothing is pruned without `szsdlc backend prune`.
    """
    from . import backend as backend_module

    root = backend_module._real(config.root)  # as the record spells it
    try:
        record = backend_module._read_record()
    except Exception:  # noqa: BLE001 - an unreadable record is szsdlc backend's to report
        return []
    entry = record["project_sdlc_stores"].get(root)
    ours = set((entry or {}).get("asset_roots") or []) | {asset for asset, linked in record["asset_roots"].items()
                                                         if linked == root}
    return [Finding(kind="stale-record", ref=config.root.name, message=problem,
                    fix="szsdlc backend prune", level="warning")
            for _, key, problem in backend_module.stale_project_sdlc_stores(record)
            if key == root or key in ours]


def run(config: Config, store: EntityStore, graph: Graph,
        roadmaps: dict[str, Roadmap] | None = None) -> list[Finding]:
    roadmaps = roadmaps if roadmaps is not None else load_roadmaps(config)

    why = migrate.needed(config)
    findings = [Finding(kind=migrate.FINDING, ref="config", message=why, fix="szsdlc migrate")] if why else []
    findings += unparseable_files(store, graph)
    findings += duplicate_ids(config, store)
    findings += frontmatter_violations(config, store)
    findings += unknown_statuses(store)
    findings += graph.structural_findings()
    findings += tombstoned_references(graph)
    findings += converted_but_present(store, graph)
    findings += gate_disagreements(store)
    findings += unheld_items(store)
    findings += held_in_vain(store)
    findings += idle_reviews(store)
    findings += progress_disagreements(store)
    findings += scheduling_findings(config, store, roadmaps)
    findings += uncovered_definitions(store, graph)
    findings += unsettled_definitions(config, store, graph)
    findings += intake_findings(config, store, graph)
    findings += tag_findings(config, store)
    findings += orphan_files(config, store)
    findings += artifacts_outside(config, store)
    findings += links_outside(config)
    findings += broken_links(config, store, graph)
    findings += name_mismatches(store)
    if not why:  # the migration draws them; until then nothing may
        findings += stale_generated(config, store, graph, roadmaps)
        findings += stale_records(config)

    return sorted(findings, key=lambda f: (0 if f.is_error else 1,))


def summary(findings: list[Finding]) -> tuple[int, int]:
    errors = sum(1 for f in findings if f.is_error)
    return errors, len(findings) - errors
