"""Task 2 — config schema and loader.

Two things are under test here. The first is the loader: discovery, merging,
schema validation and the cross-reference checks. The second, and the more
important one, is that the *shipped defaults are data* — a project can flip one
flag, drop a type, or replace the whole entity-type set without any code in
this repo knowing the names of the six defaults.
"""

from __future__ import annotations

import textwrap

import pytest
import yaml

from szsdlc import config as C
from szsdlc.errors import EXIT_CONFIG, ConfigError


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def write_project(root, override=None, *, raw: str | None = None):
    """Create a project whose config is `override` merged over the defaults."""
    cfg_dir = root / C.CONFIG_DIRNAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    text = raw if raw is not None else yaml.safe_dump(override or {}, sort_keys=False)
    (cfg_dir / C.CONFIG_FILENAME).write_text(text, encoding="utf-8")
    return root


def load_failing(root, override=None, *, raw: str | None = None) -> ConfigError:
    write_project(root, override, raw=raw)
    with pytest.raises(ConfigError) as excinfo:
        C.load(root)
    return excinfo.value


# ---------------------------------------------------------------------------
# The shipped defaults
# ---------------------------------------------------------------------------


def test_defaults_are_valid_on_their_own():
    cfg = C.default_config(".")
    assert set(cfg.entity_types) == {
        "idea", "epic", "requirement", "spike", "work_item", "decision"
    }
    assert cfg.prefixes == ("ADR", "EPIC", "IDEA", "REQ", "SPK", "WI")


def test_defaults_carry_the_documented_capability_flags():
    cfg = C.default_config(".")
    flags = {
        name: tuple(f for f in C.CAPABILITY_FLAGS if t.flag(f))
        for name, t in cfg.entity_types.items()
    }
    assert flags["idea"] == ("intake",)
    assert flags["epic"] == ("can_parent", "schedulable")
    assert flags["spike"] == ("actionable", "schedulable")
    assert flags["work_item"] == ("actionable", "tracks_progress", "schedulable")
    # A requirement and a decision are both long-lived definitions rather than
    # work, so they must land on identical flags. If this ever diverges, the
    # flags have started encoding type names.
    assert flags["requirement"] == flags["decision"] == ("persistent",)


def test_parent_targets_are_derived_from_can_parent():
    """`can_parent` is where that fact lives; the relation must not restate it."""
    cfg = C.default_config(".")
    assert cfg.data["relations"]["parent"]["target_types"] is None
    assert cfg.parent_relation.target_types == ("epic",)


def test_allowed_relations_are_derived_from_source_types():
    cfg = C.default_config(".")
    assert [r.name for r in cfg.relations_from("requirement")] == [
        "refined_from", "supersedes", "informed_by"
    ]
    # A requirement is not work, so it never sits under an epic.
    assert "parent" not in {r.name for r in cfg.relations_from("requirement")}
    assert "implements" in {r.name for r in cfg.relations_from("work_item")}


def test_inverses_are_declared_once_and_resolvable():
    cfg = C.default_config(".")
    assert cfg.relation_for_inverse("children").name == "parent"
    assert cfg.relation_for_inverse("implemented_by").name == "implements"
    assert cfg.relation_for_inverse("nothing") is None


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_config_is_found_by_walking_up(tmp_path):
    write_project(tmp_path)
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    assert C.find_project_sdlc_root(deep) == tmp_path.resolve()
    assert C.load(deep).root == tmp_path.resolve()


def test_missing_project_names_the_fix(tmp_path):
    with pytest.raises(ConfigError) as excinfo:
        C.load(tmp_path)
    err = excinfo.value
    assert "no szsdlc project" in err.problem
    assert err.fix == "szsdlc init"
    assert err.exit_code == EXIT_CONFIG


def test_empty_config_file_is_pure_defaults(tmp_path):
    write_project(tmp_path, raw="")
    assert set(C.load(tmp_path).entity_types) == set(C.default_config(".").entity_types)


def test_broken_yaml_reports_the_line(tmp_path):
    err = load_failing(tmp_path, raw="paths:\n  views: [unclosed\n")
    assert str(C.CONFIG_FILENAME) in err.problem
    assert err.exit_code == EXIT_CONFIG


def test_non_mapping_config_is_refused(tmp_path):
    err = load_failing(tmp_path, raw="- one\n- two\n")
    assert "must be a mapping" in err.problem


# ---------------------------------------------------------------------------
# Merging
# ---------------------------------------------------------------------------


def test_override_adjusts_one_flag_and_leaves_the_rest(tmp_path):
    write_project(tmp_path, {"entity_types": {"spike": {"persistent": True}}})
    cfg = C.load(tmp_path)
    assert cfg.type_for("spike").persistent
    assert cfg.type_for("spike").prefix == "SPK"
    assert set(cfg.entity_types) == set(C.default_config(".").entity_types)


def test_lists_replace_rather_than_append():
    merged = C.deep_merge({"a": [1, 2, 3]}, {"a": [9]})
    assert merged["a"] == [9]


def test_null_removes_a_declared_block_but_not_a_scalar():
    base = {"types": {"spike": {"prefix": "SPK"}}, "id": {"key": "ACME"}}
    merged = C.deep_merge(base, {"types": {"spike": None}, "id": {"key": None}})
    assert merged["types"] == {}
    # Clearing a scalar is an assignment, not a deletion — otherwise
    # `id.key: null` would silently drop the key instead of unsetting it.
    assert merged["id"] == {"key": None}


def test_replace_swaps_a_subtree_wholesale():
    merged = C.deep_merge(
        {"types": {"a": {"x": 1}, "b": {"x": 2}}},
        {"types": {"_replace": True, "c": {"x": 3}}},
    )
    assert merged["types"] == {"c": {"x": 3}}
    assert C.REPLACE_KEY not in str(merged)


def test_merging_does_not_mutate_the_defaults(tmp_path):
    before = C.load_defaults()
    write_project(tmp_path, {"entity_types": {"spike": {"prefix": "ZZZ"}}})
    C.load(tmp_path)
    assert C.load_defaults() == before


# ---------------------------------------------------------------------------
# What a config is refused for
# ---------------------------------------------------------------------------


def types(**changes):
    return {"entity_types": changes}


def states(entity_type, **changes):
    return types(**{entity_type: {"workflow": {"states": changes}}})


def relation(name, **changes):
    return {"relations": {name: changes}}


def scheduling(**required):
    return {"roadmaps": {"roadmap": {"requires_scheduling": required}}}


#: What is wrong, the config that is wrong that way, and what the refusal must
#: say for the reader to find it: the key's path, the value, or the remedy.
REFUSED = [
    ("unknown-top-level-key", {"nonsense": 1}, ["nonsense"]),
    ("unknown-nested-key", types(spike={"colour": "blue"}), ["entity_types.spike.colour"]),
    ("bad-enum-value", types(spike={"layout": "folder"}), ["entity_types.spike.layout", "file", "directory"]),
    ("duplicate-prefix", types(spike={"prefix": "WI"}), ["prefix", "WI"]),
    ("duplicate-directory", types(spike={"dir": "work-items"}), ["work-items"]),
    ("illegal-transition-target", states("work_item", ready={"to": ["shipped"]}),
     ["shipped", "entity_types.work_item.workflow.states.ready.to"]),
    ("initial-is-not-a-state", types(spike={"workflow": {"initial": "nowhere"}}), ["workflow.initial"]),
    ("unreachable-state", states("spike", stranded={"terminal": True}), ["stranded", "unreachable"]),
    ("terminal-state-moves-on", states("spike", answered={"to": ["open"]}), ["terminal"]),
    ("gate-on-undeclared-artifact", states("spike", answered={"requires_artifact": ["report.md"]}),
     ["report.md", "entity_types.spike.artifacts"]),
    ("tasks-gate-without-progress", states("spike", answered={"requires_tasks_complete": True}),
     ["tracks_progress"]),
    ("progress-without-artifact", types(work_item={"progress_artifact": None}), ["progress_artifact"]),
    # The layout actually declared is named: "a file layout entity cannot" is
    # confusing advice to read about a section one.
    ("section-with-artifacts", types(idea={"layout": "section", "artifacts": ["notes.md"]}),
     ["a `section` layout entity has nowhere to put an artifact"]),
    *((f"artifact-outside-{form}", types(spike={"artifacts": ["notes.md", name]}),
       ["entity_types.spike.artifacts", repr(name), "inside the entity"])
      for form, name in (("parent", "../../../outside.md"), ("inner-parent", "notes/../../outside.md"),
                         ("absolute", "/outside.md"), ("backslash", "..\\outside.md"), ("drive", "C:outside.md"),
                         ("itself", "."), ("nul", "no\0tes.md"))),
    ("journal-outside", types(spike={"journal_artifact": "../outside.md"}), ["entity_types.spike.journal_artifact"]),
    ("progress-outside", types(work_item={"progress_artifact": "/outside.md"}),
     ["entity_types.work_item.progress_artifact"]),
    ("file-with-artifacts", types(idea={"layout": "file", "artifacts": ["notes.md"]}),
     ["a `file` layout entity has nowhere to put an artifact"]),
    ("section-file-without-sections", types(idea={"layout": "file", "section_file": "ideas.md"}),
     ["not stored in a shared file"]),
    ("field-shadows-core", types(spike={"fields": {"status": {"type": "string"}}}), ["core frontmatter field"]),
    ("relation-to-unknown-type", relation("implements", source_types=["nonesuch"]),
     ["nonesuch", "relations.implements.source_types"]),
    ("inverse-shadows-relation", relation("informed_by", inverse="implements"), ["implements"]),
    ("duplicate-inverse", relation("informed_by", inverse="children"), ["children"]),
    ("required-but-not-authorable", relation("parent", required_on=["requirement"]), ["required_on"]),
    ("parent-target-cannot-parent", relation("parent", target_types=["work_item"]), ["can_parent"]),
    ("no-such-parent-relation", {"parent_relation": "belongs_to"}, ["parent_relation"]),
    ("no-such-dependency-relation", {"dependency_relation": "blocked_by"}, ["dependency_relation", "use one of:"]),
    ("derived-from-unknown-relation",
     types(requirement={"derived": {"covered": {"kind": "has_incoming", "relation": "satisfies"}}}), ["satisfies"]),
    ("derived-restates-an-inverse",
     types(idea={"derived": {"refined_into": {"kind": "incoming_refs", "relation": "refined_from"}}}),
     ["refined_into"]),
    ("schedules-unschedulable-type", scheduling(requirement="draft"), ["schedulable", "requirement"]),
    ("schedules-at-unknown-status", scheduling(spike="groomed"), ["groomed"]),
    ("schedules-at-terminal-status", scheduling(spike="answered"), ["terminal"]),
    ("id-pattern-without-prefix", {"id": {"pattern": "{number}"}}, ["{prefix}"]),
    ("id-key-not-in-pattern", {"id": {"key": "ACME"}}, ["{key}"]),
    ("path-escapes-project", {"paths": {"views": "../elsewhere"}}, ["escapes the project root"]),
    ("type-dropped-but-still-named", types(spike=None), ["config: relations.", "spike"]),
]


@pytest.mark.parametrize("override,says", [c[1:] for c in REFUSED], ids=[c[0] for c in REFUSED])
def test_a_config_that_cannot_work_is_refused(tmp_path, override, says):
    """C7: at most three lines, and always a runnable-or-actionable Fix."""
    err = load_failing(tmp_path, override)
    rendered = err.render()
    for text in says:
        assert text in rendered
    assert len(rendered.splitlines()) <= 3 and "Fix: " in rendered, rendered
    assert err.exit_code == EXIT_CONFIG


# ---------------------------------------------------------------------------
# Genericity: a project may replace the shipped model outright
# ---------------------------------------------------------------------------


CUSTOM = textwrap.dedent(
    """
    project:
      name: Wholly Custom

    parent_relation: belongs_to

    id:
      pattern: "{key}-{prefix}-{number}"
      key: ACME
      padding: 3

    entity_types:
      _replace: true
      ticket:
        prefix: TKT
        dir: tickets
        layout: directory
        actionable: true
        tracks_progress: true
        schedulable: true
        artifacts: [tasks.md]
        progress_artifact: tasks.md
        workflow:
          initial: new
          states:
            new: {to: [doing]}
            doing: {to: [shipped]}
            shipped: {terminal: true, requires_tasks_complete: true}
      bucket:
        prefix: BKT
        dir: buckets
        layout: directory
        can_parent: true
        workflow:
          initial: open
          states:
            open: {to: [closed]}
            closed: {terminal: true}

    relations:
      _replace: true
      belongs_to:
        inverse: holds
        source_types: [ticket]
        target_types: null
        cardinality: one
        acyclic: true
        required_on: [ticket]

    roadmaps:
      _replace: true
      release-1:
        horizons: [alpha, beta, ga]
        requires_scheduling:
          ticket: new

    views:
      _replace: true

    records: {}
    """
)


def test_a_wholly_custom_entity_type_set_loads(tmp_path):
    write_project(tmp_path, raw=CUSTOM)
    cfg = C.load(tmp_path)

    assert set(cfg.entity_types) == {"ticket", "bucket"}
    assert cfg.prefixes == ("BKT", "TKT")
    assert cfg.type_for_prefix("tkt").name == "ticket"

    # The parent axis is configuration too: a differently named relation, with
    # its targets still derived from can_parent.
    assert cfg.parent_relation.name == "belongs_to"
    assert cfg.parent_relation.target_types == ("bucket",)
    assert cfg.relation_for_inverse("holds").name == "belongs_to"

    assert cfg.only_roadmap().horizons == ("alpha", "beta", "ga")
    assert cfg.id_key == "ACME" and cfg.id_padding == 3
    assert cfg.views == {} and cfg.records == {}


def test_custom_set_resolves_its_own_paths(tmp_path):
    write_project(tmp_path, raw=CUSTOM)
    cfg = C.load(tmp_path)
    assert cfg.dir_for("ticket") == (tmp_path / "tickets").resolve()
    assert cfg.roadmap_path("release-1") == tmp_path.resolve() / "roadmaps" / "release-1.yml"


def test_find_project_root_is_a_retired_name(tmp_path):
    """WI-0066: it still answers, and warns naming its replacement."""
    from szsdlc import config as C

    (tmp_path / C.CONFIG_DIRNAME).mkdir()
    (tmp_path / C.CONFIG_DIRNAME / C.CONFIG_FILENAME).write_text("", encoding="utf-8")
    with pytest.warns(DeprecationWarning, match="find_project_sdlc_root"):
        assert C.find_project_root(tmp_path / "sub") == C.find_project_sdlc_root(tmp_path) == tmp_path


def test_an_added_status_goes_where_the_project_wrote_it(make_project):
    config = make_project(states("work_item", waiting={"to": ["executing"]},
                                 executing={"to": ["qa", "waiting", "shipped", "dropped"]},
                                 shipped={"terminal": True}, qa={"to": ["review", "dropped"]}))
    workflow = config.type_for("work_item").workflow
    names = list(workflow.steps)
    at = names.index("executing")
    assert names[at - 1:at + 2] == ["waiting", "executing", "qa"]
    assert names[-1] == "shipped" and workflow.completed_status == "done"
