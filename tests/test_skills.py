"""The skills are prose, so nothing but a test keeps them true.

Two failure modes matter here and neither is caught by reading:

1. **Drift.** A skill tells the model to run `szsdlc groom WI-1` long after
   that command was renamed. The model then burns a turn on a usage error and
   trusts the next instruction less. Every `szsdlc …` line in every skill is
   parsed by the real parser below.
2. **Bloat.** A skill is read in full, by a model, on every invocation, so
   each kind has a budget. Budgets that are not asserted are aspirations.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path

import pytest
import yaml

from szsdlc.cli import build_parser

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"

#: Named in the plan's file map. Listed rather than globbed so that deleting a
#: skill is a decision someone makes here, not a silent shrinking of the set.
EXPECTED = {
    "capture", "refine", "spike", "design", "plan",
    "execute", "close", "decide", "roadmap", "trace",
    # Roles: a whole job on a loop, composed from the stage skills above.
    "role-engineer", "role-reviewer",
}

#: Mutating skills the model must not invoke on its own initiative. Each writes
#: to the project *and* to the codebase, so they are typed deliberately.
MUST_NOT_SELF_INVOKE = {"execute", "close", "role-engineer", "role-reviewer"}

#: A primitive wraps judgment around one stage: 50 lines and 12 commands.
#: A role (`role-…`) does a whole job by composing the primitives, so it gets
#: more room — but still a budget, because it is re-read on every tick.
BUDGETS = {"primitive": (50, 12), "role": (120, 20)}


def kind(path: Path) -> str:
    return "role" if path.parent.name.startswith("role-") else "primitive"

#: `szsdlc …` as it appears in prose: fenced, inline in backticks, or bare.
COMMAND_LINE = re.compile(r"szsdlc [^`\n]+")

#: Placeholders in example commands — a real value goes here, and shlex would
#: otherwise hand the parser a literal `<tag>`.
PLACEHOLDER = re.compile(r"<[^>]+>")

#: Trailing `# what this does` in a fenced example. Stripped before parsing,
#: since the shell would not pass it either.
TRAILING_COMMENT = re.compile(r"\s+#.*$")


def skill_paths() -> list[Path]:
    return sorted(SKILLS_DIR.glob("*/SKILL.md"))


def frontmatter(path: Path) -> tuple[dict, str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{path.parent.name}: no frontmatter"
    _, block, body = text.split("---\n", 2)
    return yaml.safe_load(block), body


@pytest.fixture(params=skill_paths(), ids=lambda p: p.parent.name)
def skill(request) -> Path:
    return request.param


# ---------------------------------------------------------------------------
# The set itself
# ---------------------------------------------------------------------------


def test_every_planned_skill_exists():
    assert {p.parent.name for p in skill_paths()} == EXPECTED


# ---------------------------------------------------------------------------
# Frontmatter
# ---------------------------------------------------------------------------


def test_name_matches_its_directory(skill):
    # The directory is what `/szsdlc:<name>` resolves through; a mismatch
    # gives one name in the listing and another in the invocation.
    meta, _ = frontmatter(skill)
    assert meta["name"] == skill.parent.name


def test_description_says_when_to_use_it(skill):
    """The description is the only part loaded before invocation.

    It is what the model matches against, so it has to name the situation
    rather than restate the title.
    """
    meta, _ = frontmatter(skill)
    description = meta["description"].lower()
    assert len(description) >= 80, "too thin to match against"
    assert "when" in description, "names no situation"


@pytest.mark.parametrize("path", [p for p in skill_paths() if kind(p) == "role"], ids=lambda p: p.parent.name)
def test_a_role_signs_what_it_posts_with_the_name_it_holds_items_by(path):
    """Roles post through a person's account, so the signature is all that tells one agent from another."""
    body = frontmatter(path)[1]
    assert "as=<name>" in body and "--who <name>" in body, "no name of its own"
    rule = next((item for item in re.split(r"\n(?=- |\n)", body) if "`— <name>, Agent`" in item), None)
    assert rule, "states no signature"
    rule = " ".join(rule.split())
    assert rule.startswith("- Sign everything you post"), "does not say to sign, only mentions the signature"
    for text in ("PR descriptions", "review replies", "comments", "with your own name, alone on its last line"):
        assert text in rule, text


def test_only_the_mutating_skills_refuse_self_invocation(skill):
    meta, _ = frontmatter(skill)
    disabled = bool(meta.get("disable-model-invocation", False))
    assert disabled == (skill.parent.name in MUST_NOT_SELF_INVOKE)


def test_frontmatter_carries_nothing_unrecognised(skill):
    meta, _ = frontmatter(skill)
    assert set(meta) <= {"name", "description", "disable-model-invocation",
                         "allowed-tools"}


# ---------------------------------------------------------------------------
# Budget
# ---------------------------------------------------------------------------


def test_within_the_line_budget(skill):
    lines = skill.read_text(encoding="utf-8").splitlines()
    budget = BUDGETS[kind(skill)][0]
    assert len(lines) <= budget, f"{len(lines)} lines, budget {budget}"


# ---------------------------------------------------------------------------
# Drift against the real parser
# ---------------------------------------------------------------------------


def commands_in(path: Path) -> list[str]:
    return [TRAILING_COMMENT.sub("", line).rstrip(".")
            for line in COMMAND_LINE.findall(frontmatter(path)[1])]


def test_every_command_mentioned_actually_parses(skill):
    parser = build_parser()
    for line in commands_in(skill):
        argv = shlex.split(PLACEHOLDER.sub("PLACEHOLDER", line))[1:]
        if not argv:
            continue
        try:
            parser.parse_args(argv)
        except SystemExit:  # pragma: no cover - the failure message is the point
            pytest.fail(f"{skill.parent.name}: `{line}` does not parse")


def test_the_skills_for_a_stage_of_work_name_no_status(skill):
    """Every project names its own, so `set <ref> 'status=?'` is how a skill finds the next.

    A spike and a decision are types szsdlc ships whole, and their skills are about them.
    """
    if skill.parent.name in {"spike", "decide"}:
        return
    named = re.findall(r"status=(\S+)", frontmatter(skill)[1])
    assert [status for status in named if not status.startswith("?")] == []


def test_skills_are_cross_referenced_by_slash_name(skill):
    """A cross-reference to a skill that does not exist is a dead end."""
    body = frontmatter(skill)[1]
    for name in re.findall(r"/szsdlc:([a-z-]+)", body):
        assert name in EXPECTED, name


def test_no_skill_names_a_command_that_writes_without_saying_so():
    """`render`, `commit` and `sync` are the hooks' job, not a skill's.

    Views are regenerated on every edit already, and the turn boundary commits
    and syncs. A skill that tells the model to run one of them teaches a habit
    that is redundant at best and, when the model runs `render` instead of
    `validate`, actively hides findings. `commit` and `sync` are worse than
    redundant in a skill: they move the commit boundary back off the turn,
    which is the thing Task 27 took it off.
    """
    for path in skill_paths():
        for line in commands_in(path):
            for verb in ("render", "commit", "sync"):
                assert not line.startswith(f"szsdlc {verb}"), (path.parent.name, verb)


def test_the_engineer_reviews_as_the_reviewer_does():
    """One set of reviewing rules: the engineer follows the reviewer's file from a heading it must keep."""
    engineer = frontmatter(SKILLS_DIR / "role-engineer" / "SKILL.md")[1]
    step = next(s for s in re.split(r"\n(?=\d\. |\n)", engineer) if s.startswith("3. **Review"))
    reviewer = frontmatter(SKILLS_DIR / "role-reviewer" / "SKILL.md")[1]
    assert '`role-reviewer`\'s `SKILL.md`, beside this skill\'s directory, from "A tick" on' in " ".join(step.split())
    assert "\n## A tick\n" in reviewer
    after = reviewer.split("\n## A tick\n")[1]
    for needed in ("review claim", "review verdict", "Never review an item that you had in execution", "— <name>, Agent"):
        assert needed in after, needed
