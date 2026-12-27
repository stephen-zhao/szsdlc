"""szsdlc init: scaffolding a project."""

from __future__ import annotations

from szsdlc import config as C
from szsdlc.cli import main


# ---------------------------------------------------------------------------
# init
# ---------------------------------------------------------------------------
def test_init_scaffolds_a_working_project(tmp_path, capsys):
    assert main(["-C", str(tmp_path), "init"]) == 0
    output = capsys.readouterr().out
    assert len(output.splitlines()) <= 15

    config = C.load(tmp_path)
    for entity_type in config.entity_types.values():
        assert config.dir_for(entity_type).is_dir()
    assert config.roadmap_path("roadmap").is_file()
    assert config.views_dir.is_dir() and config.standards_dir.is_dir()


def test_a_scaffolded_project_captures_immediately(tmp_path, capsys):
    main(["-C", str(tmp_path), "init"])
    capsys.readouterr()
    assert main(["-C", str(tmp_path), "capture", "a thought"]) == 0
    assert capsys.readouterr().out == "IDEA-0001\n"
