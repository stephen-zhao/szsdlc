"""Shared fixtures: a real project on disk, built through the same config the
CLI uses, so no test invents a layout the framework does not actually produce.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from szsdlc import config as C
from szsdlc import sections
from szsdlc.ids import IdSpace


def _isolate(patch: pytest.MonkeyPatch, claude_dir: Path) -> None:
    """Point every settings source szsdlc reads at nothing."""
    import os

    patch.setenv("CLAUDE_CONFIG_DIR", str(claude_dir))
    patch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    # The suite may itself run inside Claude Code; tests opt into a turn.
    patch.delenv("CLAUDECODE", raising=False)
    for key in list(os.environ):
        if key.startswith("SZSDLC_"):
            patch.delenv(key)


@pytest.fixture(scope="session", autouse=True)
def clean_environment(tmp_path_factory):
    """The same isolation, once, before any fixture of any scope.

    The function-scoped fixture below is not enough on its own: pytest builds
    wider-scoped fixtures first, so a module-scoped one (the example project in
    `test_example.py`) used to load with the developer's backend still selected
    and resolve through it (WI-0052).
    """
    with pytest.MonkeyPatch.context() as patch:
        _isolate(patch, tmp_path_factory.mktemp("claude-config-session"))
        # Out of the checkout: its own `.claude/settings.json` selects the git
        # backend for szsdlc's tracking, and project settings are found by
        # walking up from the working directory.
        patch.chdir(tmp_path_factory.mktemp("cwd"))
        yield


@pytest.fixture(autouse=True)
def isolated_settings(clean_environment, tmp_path_factory, monkeypatch):
    """Keep the developer's own Claude settings — and any backend they select —
    out of every test, with a fresh, empty settings directory per test so no
    test's settings reach another. A test that wants a backend configures one
    itself."""
    claude_dir = tmp_path_factory.mktemp("claude-config")
    _isolate(monkeypatch, claude_dir)
    return claude_dir


@pytest.fixture
def make_project(tmp_path):
    """Build a project rooted at tmp_path and return its Config."""

    def build(override=None, raw=None, root: Path | None = None):
        root = root or tmp_path
        cfg_dir = root / C.CONFIG_DIRNAME
        cfg_dir.mkdir(parents=True, exist_ok=True)
        text = raw if raw is not None else yaml.safe_dump(override or {}, sort_keys=False)
        (cfg_dir / C.CONFIG_FILENAME).write_text(text, encoding="utf-8")
        cfg = C.load(root)
        for entity_type in cfg.entity_types.values():
            cfg.dir_for(entity_type).mkdir(parents=True, exist_ok=True)
        return cfg

    return build


@pytest.fixture
def project(make_project):
    return make_project()


@pytest.fixture
def write_entity_in():
    """`write_entity`, but against a project the test built itself.

    Needed wherever a test covers a layout the shipped config does not use for
    any type, which is the price of the defaults being opinionated.
    """
    return _writer


@pytest.fixture
def write_entity(project):
    return _writer(project)


def _writer(project):
    """Write one entity to disk in whatever layout its type declares.

    Returns the entity's directory for a `directory` type, its own file for a
    `file` type, and the shared file for a `section` type — the same thing
    `IdSpace.scan` reports in each case.
    """

    def write(type_name: str, number: int, frontmatter: str = "", body: str = "",
              *, slug: str = "thing", artifacts: dict[str, str] | None = None,
              raw: str | None = None, layout: str | None = None) -> Path:
        entity_type = project.type_for(type_name)
        # The shape an entry *arrives* in, which is the only one a type with
        # more than one of them can be asked for without being told.
        arrives_as = layout or entity_type.new_entry_layout
        ids = IdSpace(project)
        entity_id = ids.make(entity_type.prefix, number)
        name = f"{entity_id.text}-{slug}" if slug else entity_id.text

        text = raw if raw is not None else (
            f"---\nid: {entity_id.text}\n{frontmatter}---\n{body}"
        )

        # Bytes, not text: `write_text` translates newlines per platform, which
        # would make every fixture CRLF on Windows and silently change what
        # these tests are asserting about. CRLF has its own coverage in
        # test_frontmatter.py, by design rather than by accident.
        if arrives_as == "directory":
            home = project.dir_for(entity_type) / name
            home.mkdir(parents=True, exist_ok=True)
            (home / project.entity_filename).write_bytes(text.encode("utf-8"))
            for artifact_name, artifact_text in (artifacts or {}).items():
                (home / artifact_name).write_bytes(artifact_text.encode("utf-8"))
            return home

        if arrives_as == "section":
            def names(heading: str) -> str | None:
                found = ids.section_id(entity_type, heading)
                return found.text if found else None

            path = project.section_path(entity_type)
            heading = sections.heading_for(entity_id.text,
                                           slug.replace("-", " ") if slug else None)
            sections.write(path, sections.upsert(sections.read(path), names,
                                                 entity_id.text, heading, text), project.root)
            return path

        path = project.dir_for(entity_type) / f"{name}.md"
        path.write_bytes(text.encode("utf-8"))
        return path

    return write
