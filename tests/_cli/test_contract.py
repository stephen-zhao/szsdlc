"""Task 9a — the command surface contract, enforced mechanically.

Every command here is consumed by an agent, so both halves cost tokens: a
hard-to-produce input causes retry loops, and a verbose output pollutes context
for the rest of the session. The audit table in REQ-0012 (szsdlc-szsdlc) *is* the
specification, and this module is what makes it one rather than an aspiration.

The two-shot property is the sharp end. For every error class: stderr is at
most three lines, it contains a `Fix:`, and that fix line is either a complete
command that **actually succeeds against the same fixture**, or a template
whose placeholders the caller must fill — in which case it must still name a
real command. A fix hint that does not work fails CI.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import subprocess
import sys

import pytest
import yaml

from szsdlc import config as C
from szsdlc.cli import COMMANDS, HIDDEN_COMMANDS, build_parser, main
from szsdlc.errors import (
    EXIT_BAD_INPUT,
    EXIT_CONFIG,
    EXIT_INVALID,
    EXIT_REFUSED,
    InternalError,
)
from szsdlc.ids import IdSpace
from szsdlc.model import create_entity

PLACEHOLDER = re.compile(r"<[^>]+>")


def registered_commands() -> set[str]:
    """Commands a person can type.

    Hidden commands are excluded deliberately: `hook` is reachable from the
    parser but is invoked by hooks.json, so it is neither documented in
    `--help` nor ever legitimate to name in a `Fix:` line.
    """
    choices = set(build_parser()._subparsers._group_actions[0].choices)
    return choices - HIDDEN_COMMANDS


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def build_project(root, *, entities: int = 0, ideas: int = 0):
    """A project every contract case can run against, sized on demand."""
    cfg_dir = root / C.CONFIG_DIRNAME
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / C.CONFIG_FILENAME).write_text("project:\n  name: contract\n",
                                             encoding="utf-8")
    config = C.load(root)
    for entity_type in config.entity_types.values():
        config.dir_for(entity_type).mkdir(parents=True, exist_ok=True)

    ids = IdSpace(config)
    epic = create_entity(config, ids, config.type_for("epic"), title="An epic")
    create_entity(config, ids, config.type_for("requirement"), title="A requirement")
    create_entity(config, ids, config.type_for("idea"), body="a captured thought\n")
    create_entity(config, ids, config.type_for("work_item"), title="Work item one",
                  relations={"parent": epic.id.text})
    create_entity(config, ids, config.type_for("work_item"), title="Work item two",
                  status="ready", relations={"parent": epic.id.text})

    for number in range(entities):
        create_entity(config, ids, config.type_for("work_item"),
                      title=f"Bulk work item {number}", status="ready",
                      tags=["bulk"], relations={"parent": epic.id.text})
    for number in range(ideas):
        create_entity(config, ids, config.type_for("idea"), body=f"thought {number}\n")
    return config


@pytest.fixture
def contract(tmp_path):
    return build_project(tmp_path)


@pytest.fixture
def invoke(capsys):
    def call(root, *argv: str):
        code = main(["-C", str(root), *argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err
    return call


def files(root) -> dict:
    return {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.fixture(autouse=True)
def never_a_tty(monkeypatch):
    """Reading stdin must never hang a contract case."""
    monkeypatch.setattr("sys.stdin", io.StringIO(""))


# ---------------------------------------------------------------------------
# C2 / C7 / Step 2a — two-shot recovery
# ---------------------------------------------------------------------------


def gate_ready(config, invoke):
    """Drive WI-0002 to `review` with one box unticked — the tasks gate."""
    root = config.root
    entity_dir = next(config.dir_for("work_item").glob("WI-0002-*"))
    (entity_dir / "design.md").write_text("a design\n", encoding="utf-8")
    (entity_dir / "plan.md").write_text("- [x] one\n- [ ] two\n", encoding="utf-8")
    for status in ("designing", "designed", "planning", "planned", "executing", "review"):
        invoke(root, "set", "WI-0002", f"status={status}")


def gate_designing(config, invoke):
    invoke(config.root, "set", "WI-0002", "status=designing")


def schedule_it(config, invoke):
    invoke(config.root, "schedule", "WI-0002", "--horizon", "now")


#: (name, setup, failing argv, expected exit code, what the refusal says that makes it
#: this refusal and not another with the same exit code)
ERROR_CASES = [
    ("unknown-ref-near", None, ("show", "WI-0020"),
     EXIT_BAD_INPUT, "did you mean WI-0002"),
    ("unknown-ref-far", None, ("show", "WI-9999"),
     EXIT_BAD_INPUT, "no such entity 'WI-9999'"),
    ("unknown-prefix", None, ("show", "TASK-0001"),
     EXIT_BAD_INPUT, "TASK"),
    ("malformed-ref", None, ("show", "not an id"),
     EXIT_BAD_INPUT, "not an id"),
    ("illegal-transition", None, ("set", "WI-0001", "status=done"),
     EXIT_REFUSED, "idea → done is not a legal transition"),
    ("unknown-status", None, ("set", "WI-0001", "status=marinating"),
     EXIT_REFUSED, "is not a status of work_item"),
    ("already-in-status", None, ("set", "WI-0001", "status=idea"),
     EXIT_REFUSED, "already idea"),
    ("gate-artifact", gate_designing, ("set", "WI-0002", "status=designed"),
     EXIT_REFUSED, "design.md is missing or empty"),
    ("gate-tasks", gate_ready, ("set", "WI-0002", "status=done"),
     EXIT_REFUSED, "1/2 tasks complete, 1 unchecked"),
    ("set-relations", None, ("set", "WI-0001", "relations=x"),
     EXIT_BAD_INPUT, "szsdlc link WI-0001 <relation> <ref>"),
    ("set-tags", None, ("set", "WI-0001", "tags=x"),
     EXIT_BAD_INPUT, "szsdlc tag WI-0001 <tag>"),
    ("set-id", None, ("set", "WI-0001", "id=x"),
     EXIT_BAD_INPUT, "szsdlc convert WI-0001 <TYPE>"),
    ("set-unknown-field", None, ("set", "WI-0001", "stauts=groomed"),
     EXIT_BAD_INPUT, "did you mean status"),
    ("set-malformed", None, ("set", "WI-0001", "status"),
     EXIT_BAD_INPUT, "is not field=value"),
    ("set-bad-date", None, ("set", "WI-0001", "opened=yesterday"),
     EXIT_BAD_INPUT, "not a valid date"),
    ("link-bad-target-type", None, ("link", "WI-0001", "parent", "WI-0002"),
     EXIT_BAD_INPUT, "may not point at a work_item"),
    ("link-inverse", None, ("link", "EPIC-0001", "children", "WI-0001"),
     EXIT_BAD_INPUT, "generated inverse"),
    ("link-unknown-relation", None, ("link", "WI-0001", "implement", "REQ-0001"),
     EXIT_BAD_INPUT, "implement"),
    ("link-duplicate", None, ("link", "WI-0001", "parent", "EPIC-0001"),
     EXIT_BAD_INPUT, "already parent"),
    ("link-self", None, ("link", "EPIC-0001", "parent", "EPIC-0001"),
     EXIT_BAD_INPUT, "cannot parent itself"),
    ("unlink-absent", None, ("unlink", "WI-0001", "implements", "REQ-0001"),
     EXIT_BAD_INPUT, "does not implements"),
    ("schedule-not-schedulable", None, ("schedule", "REQ-0001", "--horizon", "now"),
     EXIT_REFUSED, "not schedulable"),
    ("schedule-not-ready", None, ("schedule", "WI-0001", "--horizon", "now"),
     EXIT_REFUSED, "has not reached ready"),
    ("schedule-bad-horizon", None, ("schedule", "WI-0002", "--horizon", "someday"),
     EXIT_BAD_INPUT, "someday"),
    ("schedule-absent-anchor", None, ("schedule", "WI-0002", "--horizon", "now", "--after", "EPIC-0001"),
     EXIT_BAD_INPUT, "EPIC-0001"),
    ("unschedule-absent", None, ("unschedule", "WI-0002"),
     EXIT_BAD_INPUT, "is not on roadmap"),
    ("convert-same-type", None, ("convert", "WI-0001", "work_item"),
     EXIT_BAD_INPUT, "already a work_item"),
    ("drop-no-reason", None, ("drop", "IDEA-0001"),
     EXIT_BAD_INPUT, "needs a reason"),
    ("log-no-journal", None, ("log", "REQ-0001", "x"),
     EXIT_BAD_INPUT, "no journal artifact"),
    ("capture-empty", None, ("capture",),
     EXIT_BAD_INPUT, "szsdlc capture"),
    ("body-empty", None, ("body", "set", "WI-0001"),
     EXIT_BAD_INPUT, "the body was empty"),
    ("body-splits-section", None, ("body", "set", "IDEA-0001", "One\n\n## IDEA-0009 — two"),
     EXIT_BAD_INPUT, "would start another entry"),
    ("refine-typed", None, ("refine", "WI-0001", "--into", "spike"),
     EXIT_BAD_INPUT, "not an intake entity"),
    ("refine-into-intake", None, ("refine", "IDEA-0001", "--into", "idea"),
     EXIT_BAD_INPUT, "only make another idea"),
    ("standards-no-paths", None, ("standards", "match"),
     EXIT_BAD_INPUT, "szsdlc standards match <path>"),
    ("unknown-type", None, ("new", "ticket", "--title", "T"),
     EXIT_CONFIG, "work_item"),
    ("new-unknown-status", None, ("new", "decision", "--title", "Use TLS", "--status", "nope"),
     EXIT_BAD_INPUT, "nope"),
    ("new-intake-status", None, ("new", "idea", "--title", "a thought", "--status", "refined"),
     EXIT_BAD_INPUT, "capture"),
    ("set-force-no-reason", None, ("set", "WI-0002", "status=groomed", "--force"),
     EXIT_BAD_INPUT, "--reason"),
    ("set-force-no-status", None, ("set", "WI-0002", "title=T", "--force", "--reason", "x"),
     EXIT_BAD_INPUT, "status="),
    ("set-reason-no-force", None, ("set", "WI-0002", "status=designing", "--reason", "x"),
     EXIT_BAD_INPUT, "--force"),
    ("argparse", None, ("refine", "IDEA-0001"),
     EXIT_BAD_INPUT, "--into"),
    ("init-twice", None, ("init",),
     EXIT_BAD_INPUT, "already exists"),
]


@pytest.mark.parametrize("name,setup,argv,expected,says",
                         ERROR_CASES, ids=[c[0] for c in ERROR_CASES])
def test_every_refusal_is_bounded_and_its_fix_works(tmp_path, invoke, name, setup,
                                                    argv, expected, says):
    """C2/C7 and Step 2a — at most three lines, the right exit code, nothing
    written, and the second call *is* the suggested fix.

    A fix with no placeholders must run and succeed against the same fixture.
    A fix containing `<...>` is a form the caller must fill in — those are held
    to naming a real command instead, since we cannot invent the value.
    """
    config = build_project(tmp_path)
    if setup:
        setup(config, invoke)
    before = files(config.root)

    code, output, err = invoke(config.root, *argv)

    assert code == expected, err
    assert output == "", "a refusal must write nothing to stdout"
    lines = err.strip().splitlines()
    assert 2 <= len(lines) <= 3, err
    assert lines[1].startswith("Fix: "), err
    assert says in err
    assert "Traceback" not in err
    assert "usage:" not in err, "an argparse usage dump is how one typo costs 1000 tokens"
    assert files(config.root) == before, "a refusal must change nothing"

    fix = lines[1][len("Fix: "):].strip()
    if not fix.startswith("szsdlc "):
        # A remedy rather than a command — writing a file, editing a config
        # key. It must still be specific enough to act on without re-reading
        # docs, which means naming the actual path or key.
        assert any(marker in fix for marker in (".yml", ".md", "entity_types.")), fix
        return

    # shlex, not split(): a fix that quotes an argument is still one argument.
    words = shlex.split(fix)
    assert words[1] in registered_commands(), fix
    if PLACEHOLDER.search(fix):
        return
    assert main(["-C", str(config.root), *words[1:]]) == 0, f"suggested fix failed: {fix}"


@pytest.mark.parametrize("fault", [RuntimeError("boom"), InternalError("bad state")],
                         ids=["unexpected", "invariant"])
def test_an_internal_fault_is_reported_as_szsdlcs_own(tmp_path, invoke, monkeypatch, fault):
    """Never a traceback, and never conflated with a finding about the project."""
    config = build_project(tmp_path)

    def explode(*_args, **_kwargs):
        raise fault

    monkeypatch.setattr("szsdlc.ops.Project.__init__", explode)
    code, output, err = invoke(config.root, "list")
    assert code == 1
    assert output == ""
    assert err.startswith("internal error:")
    assert "Traceback" not in err and "Fix: " in err


# ---------------------------------------------------------------------------
# C1 — mutations report the resulting state
# ---------------------------------------------------------------------------


MUTATIONS = [
    (("capture", "a thought"), 1),
    (("new", "spike", "--title", "Investigate"), 1),
    (("new", "work_item", "--title", "Imported", "--status", "done"), 1),
    (("set", "WI-0001", "status=groomed"), 1),
    (("set", "WI-0002", "status=groomed", "--force", "--reason", "not next"), 1),
    (("tag", "WI-0001", "dns"), 1),
    (("untag", "WI-0001", "dns"), 1),
    (("link", "WI-0001", "implements", "REQ-0001"), 1),
    (("unlink", "WI-0001", "parent", "EPIC-0001"), 1),
    (("schedule", "WI-0002", "--horizon", "now"), 1),
    (("unschedule", "WI-0002"), 1),
    (("convert", "WI-0001", "spike"), 2),
    (("refine", "IDEA-0001", "--into", "work_item", "--title", "W"), 1),
    (("drop", "IDEA-0001", "--reason", "covered elsewhere"), 1),
    (("log", "WI-0001", "a note"), 0),
    (("body", "set", "WI-0001", "What it is.\n\nAnd why."), 1),
]


@pytest.mark.parametrize("argv,budget", MUTATIONS, ids=[a[0] for a, _ in MUTATIONS])
def test_a_mutation_reports_its_result_within_budget(tmp_path, invoke, argv, budget):
    """C1 — the post-state, so no confirming `show` is ever needed."""
    config = build_project(tmp_path)
    if argv[0] == "unschedule":
        invoke(config.root, "schedule", "WI-0002", "--horizon", "now")

    code, output, err = invoke(config.root, *argv)
    assert code == 0, err
    lines = output.strip().splitlines() if output.strip() else []
    assert len(lines) == budget, output
    if budget:
        # Every reported line names an entity, so it reads as a result rather
        # than an acknowledgement — that is what removes the confirming `show`.
        assert re.search(r"[A-Z]+-\d{4}", output), output


# ---------------------------------------------------------------------------
# Step 7 — golden output budgets, from the audit table
# ---------------------------------------------------------------------------


#: (argv, max lines). The audit table in REQ-0012 (szsdlc-szsdlc) is the specification;
#: a command that outgrows its budget fails here.
BUDGETS = [
    (("inbox",), 21),
    (("next",), 11),
    (("list",), 21),
    (("list", "--type", "work_item"), 21),
    (("trace", "EPIC-0001"), 21),
    (("show", "WI-0001"), 40),
    (("show", "WI-0001", "--context"), 20),
    (("context",), 12),
    (("standards", "match", "docs/plan.md"), 10),
]


@pytest.mark.parametrize("argv,budget", BUDGETS, ids=[" ".join(a) for a, _ in BUDGETS])
def test_output_stays_within_its_budget_whatever_the_project_size(tmp_path, invoke, argv, budget):
    config = build_project(tmp_path, entities=60)  # several times any listing's cap
    code, output, err = invoke(config.root, *argv)
    assert code == 0, err
    assert len(output.splitlines()) <= budget, output


@pytest.mark.parametrize("argv,shown", [(("list",), 20), (("next",), 10), (("inbox",), 20),
                                        (("trace", "EPIC-0001"), 20)],
                         ids=["list", "next", "inbox", "trace"])
def test_a_listing_is_capped_and_says_so(tmp_path, invoke, argv, shown):
    """A silently capped list reads as "nothing more to see"."""
    config = build_project(tmp_path, entities=25, ideas=25)
    _, output, _ = invoke(config.root, *argv)
    *rows, last = output.strip().splitlines()
    assert len(rows) == shown
    total = re.fullmatch(rf"showing {shown} of (\d+) — rerun with --limit 0", last)
    assert total, last
    _, everything, _ = invoke(config.root, *argv, "--limit", "0")
    assert len(everything.strip().splitlines()) == int(total[1])


@pytest.mark.parametrize("argv", [("list",), ("next",), ("inbox",)],
                         ids=["list", "next", "inbox"])
def test_json_is_one_line_and_exempt_from_the_limit(tmp_path, invoke, argv):
    config = build_project(tmp_path, entities=25, ideas=25)
    _, output, _ = invoke(config.root, *argv, "--json")
    assert len(json.loads(output)) > 20
    assert len(output.splitlines()) == 1


# ---------------------------------------------------------------------------
# C5 — human output is the default
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# C6 — --help documents everything reachable
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# C3 — one job per command
# ---------------------------------------------------------------------------


def test_set_never_edits_a_list_valued_field(tmp_path, invoke):
    config = build_project(tmp_path)
    cfg = C.config_path_for(config.root)
    cfg.write_text(yaml.safe_dump({
        "entity_types": {"work_item": {"fields": {"reviewers": {"type": "array"}}}}
    }), encoding="utf-8")

    code, _, err = invoke(config.root, "set", "WI-0001", "reviewers=a,b")
    assert code == EXIT_BAD_INPUT
    assert "list-valued" in err


# ---------------------------------------------------------------------------
# C6 — a bounded listing is bounded in both directions
# ---------------------------------------------------------------------------


PARAGRAPH = (
    "People keep pasting the same three-line disclaimer into every export. It "
    "should be a template we own, so legal can change it once instead of "
    "chasing twelve teams, which is what happens today and is why the wording "
    "in the PDF writer has been wrong since March."
)


def test_no_listing_row_is_unbounded(tmp_path, invoke):
    """Row *count* was capped from the start; row *width* was not.

    Capture costs one command precisely so a paragraph can be captured
    without ceremony, and a captured paragraph becomes the entity's derived
    title. Unclipped, that single entity costs more context than the twenty
    rows around it and turns every markdown table it appears in into one
    unreadable line — the same failure C6 forbids, along the other axis.
    """
    config = build_project(tmp_path)
    invoke(config.root, "capture", PARAGRAPH)

    for argv in (["inbox"], ["list"], ["next"], ["context"]):
        _, output, _ = invoke(config.root, *argv)
        for line in output.splitlines():
            assert len(line) <= 100, f"{argv[0]}: {len(line)} chars"


def test_json_output_is_never_clipped(tmp_path, invoke):
    """`--json` has a consumer that wants the value, not a rendering of it."""
    config = build_project(tmp_path)
    invoke(config.root, "capture", PARAGRAPH)
    _, output, _ = invoke(config.root, "inbox", "--json")
    assert PARAGRAPH.split(". ")[0] in json.dumps(json.loads(output))


# ---------------------------------------------------------------------------
# C1 — a mutation that succeeded must never report failure
# ---------------------------------------------------------------------------


def test_output_survives_a_non_utf8_console(tmp_path, monkeypatch):
    """A Windows console is cp1252, and transitions are reported with an arrow.

    Writing happens before printing, so an unencodable character does not lose
    the edit -- it loses the *report* of the edit, exits non-zero, and tells a
    caller their mutation failed when it is already on disk. That inverts C1,
    so the streams are made encodable before any command runs.
    """
    config = build_project(tmp_path)
    stdout, stderr = io.BytesIO(), io.BytesIO()
    monkeypatch.setattr(
        "sys.stdout", io.TextIOWrapper(stdout, encoding="cp1252", newline=""))
    monkeypatch.setattr(
        "sys.stderr", io.TextIOWrapper(stderr, encoding="cp1252", newline=""))

    code = main(["-C", str(config.root), "set", "WI-0002", "status=designing"])
    sys.stdout.flush()
    sys.stderr.flush()

    assert code == 0, stderr.getvalue().decode("utf-8", "replace")
    assert "→" in stdout.getvalue().decode("utf-8")


@pytest.mark.parametrize("unbuffered", ["", "1"], ids=["buffered", "unbuffered"])
@pytest.mark.parametrize("argv,status", [
    (["list"], 141), (["next"], 141), (["backend"], 141), (["capture", "nobody reads this"], 141),
    (["set", "--help"], 141),
    (["show", "WI-0099"], EXIT_BAD_INPUT), (["validate"], EXIT_INVALID),  # a failure keeps its own
], ids=lambda value: value[0] if isinstance(value, list) else "")
def test_a_closed_pipe_ends_a_command_quietly(tmp_path, argv, status, unbuffered):
    """`szsdlc list | head -1`: not a fault, and what follows the report still happens (WI-0127)."""
    root = build_project(tmp_path).root
    assert main(["-C", str(root), "render"]) == 0
    if argv == ["validate"]:
        (root / "views" / "inbox.md").write_text("out of date\n", encoding="utf-8")
    reader, writer = os.pipe()
    os.close(reader)
    try:
        ended = subprocess.run([sys.executable, "-m", "szsdlc.cli", "-C", str(root), *argv],
                               stdout=writer, stderr=subprocess.PIPE, text=True, check=False,
                               env={**os.environ, "PYTHONUNBUFFERED": unbuffered})
    finally:
        os.close(writer)
    assert ended.returncode == status, ended.stderr
    assert ("Fix: " in ended.stderr) if status == EXIT_BAD_INPUT else ended.stderr == ""
    if argv[0] == "capture":
        assert "nobody reads this" in (root / "ideas" / "index.md").read_text(encoding="utf-8")
        assert "nobody reads this" in (root / "views" / "inbox.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The surface itself
# ---------------------------------------------------------------------------
def test_help_has_one_line_for_everything_a_person_can_type(capsys):
    """One line per row, a header and a footer: the help grows only as the surface does."""
    assert main(["--help"]) == 0
    output = capsys.readouterr().out
    documented = {verb for invocation, _ in COMMANDS
                  for verb in invocation.split()[0].split("|")}
    assert registered_commands() == documented  # `hook` is never typed, so never listed
    for invocation, _ in COMMANDS:
        assert invocation in output
    assert len(output.splitlines()) <= len(COMMANDS) + 4


def test_no_arguments_prints_help_to_stderr_not_stdout(capsys):
    assert main([]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "usage:" in captured.err


def test_running_outside_a_project_names_init(tmp_path, capsys):
    from szsdlc.errors import EXIT_CONFIG

    assert main(["-C", str(tmp_path), "inbox"]) == EXIT_CONFIG
    assert "Fix: szsdlc init" in capsys.readouterr().err
