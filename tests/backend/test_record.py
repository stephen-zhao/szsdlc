"""The record of project sdlc stores (WI-0067): every backend type, keyed by project
sdlc root, with asset roots linked both ways; settings decide and the record follows.

Every test runs with szsdlc's home isolated (`isolated_settings`), so none writes
the developer's own record.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from backend.conftest import GIT, git, record_path, run, store_dir_of, write_record, write_settings
from szsdlc import backend, hooks, ops
from szsdlc.backend.dir import DirBackend


def record() -> dict:
    return json.loads(record_path().read_text(encoding="utf-8"))


def asset_root(tmp_path: Path, name: str, env: dict | None = None) -> Path:
    """An asset root with its own project settings (or none)."""
    path = tmp_path / name
    path.mkdir(parents=True)
    if env is not None:
        write_settings(path / ".claude" / "settings.json", env)
    return path


@pytest.fixture
def home(isolated_settings):
    return isolated_settings


@pytest.fixture
def remote(tmp_path) -> Path:
    path = tmp_path / "remote.git"
    git("init", "--bare", "--quiet", "--initial-branch=main", str(path))
    return path


def test_a_workdir_project_is_recorded_with_its_asset_root(home, tmp_path, monkeypatch):
    project = asset_root(tmp_path, "proj")
    monkeypatch.chdir(project)
    assert run("init") == 0
    [store] = backend.project_sdlc_stores()
    assert store.backend_type == "workdir" and store.asset_roots == (project,)
    assert store.project_sdlc_root == store.project_sdlc_store_dir == project
    assert backend.project_sdlc_store_for(project / "src").project_sdlc_root == project


def test_a_scratch_folder_records_nothing(home, tmp_path):
    scratch = asset_root(tmp_path, "scratch")
    assert backend.project_sdlc_root(scratch) is None
    assert backend.project_sdlc_stores() == []


def test_two_subdirectory_projects_sharing_one_clone_get_two_entries(home, tmp_path, remote, monkeypatch):
    env = {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote), f"{GIT}SUBDIR": "projects/{project}"}
    for name in ("alpha", "beta"):
        monkeypatch.chdir(asset_root(tmp_path, name, env))
        assert run("init") == 0
    alpha, beta = backend.project_sdlc_stores()
    assert (alpha.project_sdlc_root.name, beta.project_sdlc_root.name) == ("alpha", "beta")
    assert alpha.project_sdlc_store_dir == beta.project_sdlc_store_dir  # one clone
    # A path in one subdirectory project never resolves to its sibling.
    inside_beta = beta.project_sdlc_root / ".szsdlc" / "config.yml"
    assert backend.project_sdlc_store_for(inside_beta).project_sdlc_root == beta.project_sdlc_root


def test_a_project_switching_backend_type_is_served_by_its_settings(home, tmp_path, remote, monkeypatch):
    """Settings decide, and the record follows: workdir first, then git in its settings."""
    code = asset_root(tmp_path, "code")
    monkeypatch.chdir(code)
    assert run("init") == 0
    write_settings(code / ".claude" / "settings.json", {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote)})
    assert run("init") == 0  # the git store is new and empty, so it is initialised
    root = backend.project_sdlc_root(code)
    assert root != code
    stores = {s.project_sdlc_root: s for s in backend.project_sdlc_stores()}
    assert stores[root].backend_type == "git" and stores[root].asset_roots == (code,)
    assert stores[code].asset_roots == ()  # it left the project it used before


def test_a_workdir_project_adds_no_project_files_line_to_session_start(home, tmp_path, monkeypatch, capsys):
    project = asset_root(tmp_path, "proj")
    monkeypatch.chdir(project)
    assert run("init") == 0
    capsys.readouterr()
    assert hooks.session_start({"cwd": str(project)}) == 0
    assert "szsdlc project files" not in capsys.readouterr().out
    assert run("backend") == 0
    assert "inside its project sdlc store dir" not in capsys.readouterr().out


def test_an_old_stores_file_is_migrated_and_left_alone(home, tmp_path):
    store = DirBackend(tmp_path / "kept")
    (store.project_sdlc_root / ".szsdlc").mkdir(parents=True)
    (store.project_sdlc_root / ".szsdlc" / "config.yml").write_text("{}\n", encoding="utf-8")
    scratch = DirBackend(tmp_path / "scratch")  # no .szsdlc/config.yml: not a project
    scratch.project_sdlc_store_dir.mkdir()
    legacy = home / "szsdlc" / backend.LEGACY_STORES_FILE
    legacy.parent.mkdir(parents=True, exist_ok=True)
    old = json.dumps({str(s.project_sdlc_store_dir): {"type": "dir", "state": {}} for s in (store, scratch)})
    legacy.write_text(old, encoding="utf-8")
    [listed] = backend.project_sdlc_stores()
    assert (listed.project_sdlc_root, listed.backend_type) == (store.project_sdlc_root, "dir")
    assert not record_path().exists()  # a read never writes (validate included)
    backend.ensure(store)  # the next write saves the migration
    assert list(record()["project_sdlc_stores"]) == [str(store.project_sdlc_root)]
    assert legacy.read_text(encoding="utf-8") == old  # untouched, for older szsdlc versions


def test_stale_entries_are_reported_never_removed_until_pruned(home, tmp_path, monkeypatch, capsys):
    kept, gone = asset_root(tmp_path, "kept"), asset_root(tmp_path, "gone")
    for project in (kept, gone):
        monkeypatch.chdir(project)
        assert run("init") == 0
    elsewhere = asset_root(tmp_path, "elsewhere")
    backend.ensure(backend.resolve(kept), asset_root=elsewhere)  # a second asset root for `kept`
    elsewhere.rmdir()
    shutil.rmtree(gone)
    # Reported, and nothing removed. A store that is gone is one finding; `kept` lost an asset root.
    monkeypatch.chdir(kept)
    capsys.readouterr()
    assert run("backend") == 0
    assert re.search(r"stale records +2 \(szsdlc backend prune\)", capsys.readouterr().out)
    assert gone in [s.project_sdlc_root for s in backend.project_sdlc_stores()]
    # validate names only this project's own: its asset root that is gone.
    rows = [r for r in ops.call("validate", {"limit": 0}, str(kept)).rows if r.kind == "stale-record"]
    assert len(rows) == 1 and str(elsewhere) in rows[0].message and rows[0].level == "warning"
    # Pruned on request, one line per removal.
    assert run("backend", "prune") == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 2 and all(line.startswith("removed: ") for line in lines)
    [store] = backend.project_sdlc_stores()
    assert store.project_sdlc_root == kept and store.asset_roots == (kept,)
    assert run("backend", "prune") == 0 and capsys.readouterr().out == ""  # nothing left to prune


@pytest.mark.parametrize("name, text, problem", [
    ("project_sdlc_stores.json", "{broken", "cannot be read"),
    ("project_sdlc_stores.json",
     '{"project_sdlc_stores": {"/broken": {"dir": 3}}, "asset_roots": {}}', "holds an entry"),
    (backend.LEGACY_STORES_FILE, "{broken", "cannot be read to migrate it"),
], ids=["unreadable", "bad-entry", "unreadable-old-file"])
def test_a_record_that_cannot_be_read_is_kept_and_never_fails_init(home, tmp_path, monkeypatch, capsys,
                                                                   name, text, problem):
    """Overwriting it would drop every other project's entry with the part that did not parse."""
    path = home / "szsdlc" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    project = asset_root(tmp_path, "proj")
    monkeypatch.chdir(project)
    assert run("init") == 0  # the project is made; the record is the next command's to report
    assert (project / ".szsdlc" / "config.yml").is_file()
    assert path.read_text(encoding="utf-8") == text and backend.project_sdlc_stores() == []
    capsys.readouterr()
    assert run("backend") == 0
    assert re.search(rf"^  record +.*{problem}", capsys.readouterr().out, re.MULTILINE)


def test_pruning_repairs_lists_and_links_that_disagree(home, tmp_path, monkeypatch):
    first, second = asset_root(tmp_path, "first"), asset_root(tmp_path, "second")
    for project in (first, second):
        monkeypatch.chdir(project)
        assert run("init") == 0
    sound = record()

    def disagree(data):
        data["project_sdlc_stores"][str(first)]["asset_roots"].append(str(second))  # listed, linked elsewhere
        data["asset_roots"][str(asset_root(tmp_path, "other"))] = str(first)  # linked, not listed
        data["asset_roots"][str(tmp_path / "nowhere")] = str(tmp_path / "unrecorded")  # linked to nothing
    edit_record(disagree)
    assert run("backend", "prune") == 0
    assert record() == sound


# -- the home folder is never an asset root (WI-0087) -----------------------------
@pytest.fixture
def home_with_git(home, remote, monkeypatch):
    """Git selected by user settings, and HOME the folder holding szsdlc's clones."""
    write_settings(home / "settings.json", {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote)})
    monkeypatch.setenv("HOME", str(home))
    return home


def app_using_git(tmp_path: Path, name: str, monkeypatch, env: dict | None = None) -> Path:
    """A git checkout whose project is initialised, with the working directory inside it."""
    app = asset_root(tmp_path, name, env)
    git("init", "--quiet", str(app))
    monkeypatch.chdir(app)
    assert run("init") == 0
    return app


def edit_record(change) -> None:
    """Change the record as an older szsdlc, or a hand, would have left it."""
    data = record()
    change(data)
    write_record(json.dumps(data))


def commits(remote: Path) -> int:
    return int(git("--git-dir", str(remote), "rev-list", "--count", "main").strip() or 0)


def test_a_command_run_from_home_does_not_record_it_or_break_the_clone(home_with_git, tmp_path, remote, monkeypatch):
    app = app_using_git(tmp_path, "app", monkeypatch)
    clone = store_dir_of(app)
    assert home_with_git in clone.parents  # the clone lives under the home folder
    alias = tmp_path / "home-link"
    alias.symlink_to(home_with_git)
    for spelling in (home_with_git, alias):  # HOME may be spelt through a symlink; the cwd is the real path
        monkeypatch.setenv("HOME", str(spelling))
        monkeypatch.chdir(home_with_git)
        assert run("list") == 0  # the trigger: a command run from ~
    assert all(home_with_git not in s.asset_roots for s in backend.project_sdlc_stores())
    before = commits(remote)
    monkeypatch.chdir(clone)
    assert run("capture", "in the clone, after") == 0
    assert commits(remote) == before + 1  # sent


def test_a_home_folder_already_recorded_is_ignored_reported_and_pruned(home_with_git, tmp_path, monkeypatch, capsys):
    app = app_using_git(tmp_path, "app", monkeypatch)
    clone = store_dir_of(app)

    def link_home(data):  # as szsdlc 0.2.24 wrote it
        root = data["asset_roots"][str(app)]
        data["project_sdlc_stores"][root]["asset_roots"].append(str(home_with_git))
        data["asset_roots"][str(home_with_git)] = root
    edit_record(link_home)
    assert backend.locate(clone / ".szsdlc").project_sdlc_store_dir == clone
    monkeypatch.chdir(clone)
    assert run("list") == 0
    capsys.readouterr()
    assert run("backend", "prune") == 0
    [line] = capsys.readouterr().out.splitlines()
    assert "home folder" in line
    [store] = backend.project_sdlc_stores()
    assert store.asset_roots == (app,)


def test_a_recorded_folder_that_merely_contains_the_clone_does_not_count(home, tmp_path, remote, monkeypatch, capsys):
    code = app_using_git(tmp_path, "code", monkeypatch, {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote)})
    clone = store_dir_of(code)

    def list_the_folder_above(data):  # an unrelated folder, with no settings of its own
        [entry] = data["project_sdlc_stores"].values()
        entry["asset_roots"].append(str(clone.parent))
    edit_record(list_the_folder_above)
    monkeypatch.chdir(clone)
    assert run("list") == 0
    assert backend.locate(clone).project_sdlc_store_dir == clone
    capsys.readouterr()
    assert run("backend", "prune") == 0
    assert len(capsys.readouterr().out.splitlines()) == 1
    assert store_dir_of(code) == clone


def test_an_old_home_link_to_one_store_does_not_hide_another_clones_store(home_with_git, tmp_path, monkeypatch):
    apps = []
    for name in ("one", "two"):
        remote = tmp_path / f"{name}.git"
        git("init", "--bare", "--quiet", "--initial-branch=main", str(remote))
        apps.append(app_using_git(tmp_path, name, monkeypatch,
                                  {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote)}))
    one, two = apps

    def link_home(data):  # as an older szsdlc linked ~
        root = data["asset_roots"][str(one)]
        data["asset_roots"][str(home_with_git)] = root
        data["project_sdlc_stores"][root]["asset_roots"].append(str(home_with_git))
    edit_record(link_home)
    clone = store_dir_of(two)
    assert backend.locate(clone / ".szsdlc").project_sdlc_store_dir == clone


@pytest.fixture
def nested(home_with_git, tmp_path, monkeypatch):
    """`/code` uses store Y and holds store X's clone: `(code, x_dir, y_dir, x_root)`."""
    for name in ("x", "y"):
        git("init", "--bare", "--quiet", "--initial-branch=main", str(tmp_path / f"{name}.git"))
    code = app_using_git(tmp_path, "code", monkeypatch,
                         {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(tmp_path / "y.git")})
    y_dir, x_dir = store_dir_of(code), code / "x-clone"
    git("clone", "--quiet", str(tmp_path / "x.git"), str(x_dir))
    (x_dir / ".szsdlc").mkdir()
    x_root = str(x_dir / ".szsdlc")

    def add_x(data):
        [y_entry] = data["project_sdlc_stores"].values()
        data["project_sdlc_stores"][x_root] = {**y_entry, "dir": str(x_dir), "asset_roots": []}
    edit_record(add_x)
    return code, x_dir, y_dir, x_root


def test_pruning_a_wrong_link_leaves_the_folder_with_the_store_it_selects(nested, capsys):
    code, _, y_dir, x_root = nested

    def wrong_link(data):
        data["project_sdlc_stores"][x_root]["asset_roots"] = [str(code)]
        data["asset_roots"][str(code)] = x_root  # linked to the store it only contains
    edit_record(wrong_link)
    assert run("backend", "prune") == 0
    assert store_dir_of(code) == y_dir  # and no longer X's
    capsys.readouterr()
    assert run("backend", "prune") == 0 and capsys.readouterr().out == ""  # one prune settles it


def test_inside_a_clone_its_own_store_serves_not_a_link_above_it(nested):
    code, x_dir, y_dir, _ = nested
    for path, served_from in ((x_dir, x_dir), (x_dir / "deeper", x_dir), (code, y_dir)):
        assert backend.project_sdlc_store_for(path).project_sdlc_store_dir == served_from


def test_unreadable_settings_do_not_cost_an_asset_root_its_record(nested):
    code, x_dir, _, x_root = nested
    edit_record(lambda data: (data["project_sdlc_stores"][x_root].update(asset_roots=[str(code)]),
                              data["asset_roots"].update({str(code): x_root})))
    (code / ".claude" / "settings.json").write_text("{not json", encoding="utf-8")
    backend.prune_project_sdlc_stores()
    [x] = [s for s in backend.project_sdlc_stores() if s.project_sdlc_store_dir == x_dir]
    assert x.asset_roots == (code,)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_the_record_is_private_even_if_it_was_not(home, tmp_path, monkeypatch):
    for name in ("one", "two"):
        monkeypatch.chdir(asset_root(tmp_path, name))
        assert run("init") == 0
        assert record_path().stat().st_mode & 0o777 == 0o600
        record_path().chmod(0o644)
    assert len(backend.project_sdlc_stores()) == 2


# -- the config folder reached through a symlink (WI-0118) -------------------------
@pytest.fixture
def linked_clone(tmp_path, remote, monkeypatch) -> tuple[Path, Path, Path]:
    """An app using git, with `~/.claude` a symlink: `(app, its clone as spelt, its clone's real path)`."""
    real = tmp_path / "dotfiles" / "claude"
    real.mkdir(parents=True)
    spelt = tmp_path / "dot-claude"
    spelt.symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(spelt))
    app = app_using_git(tmp_path, "app", monkeypatch, {"SZSDLC_BACKEND": "git", f"{GIT}URL": str(remote)})
    clone = store_dir_of(app)
    return app, spelt / clone.resolve().relative_to(real), clone.resolve()


def as_recorded_before(app: Path, spelt: Path, real: Path):
    """What szsdlc 0.2.37 left: the clone as spelt, and again as a `workdir` project by its real path."""
    def change(data):
        [entry] = data["project_sdlc_stores"].values()
        data["project_sdlc_stores"] = {
            str(spelt): {**entry, "dir": str(spelt), "asset_roots": [str(app)]},
            str(real): {"asset_roots": [str(real)], "dir": str(real), "backend_type": "workdir", "backend_state": {}}}
        data["asset_roots"] = {str(app): str(spelt), str(real): str(real)}
    return change


@pytest.mark.parametrize("already_duplicated", [False, True], ids=["new record", "record with the duplicate"])
def test_a_command_in_a_clone_reached_through_a_symlink_is_sent(linked_clone, remote, monkeypatch, already_duplicated):
    app, spelt, real = linked_clone
    if already_duplicated:
        edit_record(as_recorded_before(app, spelt, real))
    for path in (spelt, real):
        assert backend.locate(path).type == "git"
        before = commits(remote)
        monkeypatch.chdir(path)
        assert run("capture", "from inside the clone") == 0
        assert commits(remote) == before + 1
    [store] = backend.project_sdlc_stores()
    assert (store.backend_type, store.project_sdlc_store_dir, store.asset_roots) == ("git", real, (app,))


@pytest.mark.parametrize("command", [("list",), ("backend", "prune")], ids=" ".join)
def test_a_duplicate_already_recorded_is_saved_merged(linked_clone, monkeypatch, command):
    app, spelt, real = linked_clone
    edit_record(as_recorded_before(app, spelt, real))
    monkeypatch.chdir(app)
    assert run(*command) == 0
    saved = record()
    assert list(saved["project_sdlc_stores"]) == [str(real)]
    assert saved["asset_roots"] == {str(app): str(real)}


def test_merging_keeps_every_asset_root_of_both_entries(linked_clone, tmp_path):
    app, spelt, real = linked_clone
    other = asset_root(tmp_path, "other")

    def change(data):
        as_recorded_before(app, spelt, real)(data)
        data["project_sdlc_stores"][str(real)]["asset_roots"].append(str(other))
        data["asset_roots"][str(other)] = str(real)
    edit_record(change)
    [store] = backend.project_sdlc_stores()
    assert store.asset_roots == (app, other)
    assert backend.project_sdlc_store_for(other).type == "git"


def test_a_link_pointed_at_another_project_since_does_not_hand_it_the_old_store(linked_clone, tmp_path, monkeypatch):
    app, spelt, real = linked_clone
    alias = tmp_path / "alias"

    def spell_through_alias(data):  # as recorded while the alias led to the clone
        as_recorded_before(app, alias, real)(data)
        del data["project_sdlc_stores"][str(real)], data["asset_roots"][str(real)]
    edit_record(spell_through_alias)
    alias.symlink_to(real, target_is_directory=True)
    assert backend.project_sdlc_store_for(real).type == "git"
    alias.unlink()
    unrelated = asset_root(tmp_path, "unrelated")
    alias.symlink_to(unrelated, target_is_directory=True)
    monkeypatch.chdir(unrelated)
    assert run("init") == 0
    assert backend.project_sdlc_store_for(unrelated).type == "workdir"
    assert run("backend", "prune") == 0
    assert backend.project_sdlc_store_for(unrelated).type == "workdir"


def test_a_store_link_that_leads_elsewhere_is_reported_and_pruned(linked_clone, tmp_path, monkeypatch, capsys):
    app, spelt, real = linked_clone
    alias = tmp_path / "alias"
    alias.symlink_to(asset_root(tmp_path, "unrelated"), target_is_directory=True)

    def add_alias(data):
        [entry] = data["project_sdlc_stores"].values()
        data["project_sdlc_stores"][str(alias)] = {**entry, "dir": str(alias), "asset_roots": []}
    edit_record(add_alias)
    monkeypatch.chdir(app)
    assert run("backend", "prune") == 0
    assert f"{alias} is a link that now leads to something else" in capsys.readouterr().out
    assert list(record()["project_sdlc_stores"]) == [str(real)]


def test_an_asset_root_link_pointed_at_another_folder_does_not_hand_it_the_store(linked_clone, tmp_path, monkeypatch,
                                                                                 capsys):
    app, _, real = linked_clone
    current = tmp_path / "current"

    def spell_through_link(data):  # as recorded while the link led to the app
        [entry] = data["project_sdlc_stores"].values()
        entry["asset_roots"] = [str(current)]
        data["asset_roots"] = {str(current): str(real)}
    edit_record(spell_through_link)
    current.symlink_to(app, target_is_directory=True)
    assert backend.project_sdlc_store_for(app).type == "git"
    current.unlink()
    app2 = asset_root(tmp_path, "app2")
    current.symlink_to(app2, target_is_directory=True)
    assert backend.project_sdlc_store_for(app2) is None
    monkeypatch.chdir(real)
    assert run("backend", "prune") == 0
    assert f"asset root {current} of {real} is a link that now leads" in capsys.readouterr().out
    assert backend.project_sdlc_store_for(app2) is None
    assert record()["asset_roots"] == {}


def test_an_asset_root_linked_under_two_spellings_belongs_to_the_store_it_selects(linked_clone, tmp_path):
    app, _, real = linked_clone
    alias, old = tmp_path / "alias", asset_root(tmp_path, "old-store")
    alias.symlink_to(app, target_is_directory=True)

    def link_the_real_one_elsewhere(data):
        [entry] = data["project_sdlc_stores"].values()
        entry["asset_roots"] = [str(alias)]
        data["project_sdlc_stores"][str(old)] = {"asset_roots": [str(app)], "dir": str(old),
                                                 "backend_type": "dir", "backend_state": {}}
        data["asset_roots"] = {str(alias): str(real), str(app): str(old)}
    edit_record(link_the_real_one_elsewhere)
    assert {s.project_sdlc_root: s.asset_roots for s in backend.project_sdlc_stores()} == {real: (app,), old: ()}
    assert backend.project_sdlc_store_for(app).project_sdlc_root == real
    assert backend.stale_project_sdlc_stores() == []


def test_validate_reports_this_projects_stale_records(linked_clone, tmp_path):
    app, _, real = linked_clone

    def add_a_gone_one(data):
        [entry] = data["project_sdlc_stores"].values()
        entry["asset_roots"].append(str(tmp_path / "gone"))
        data["asset_roots"][str(tmp_path / "gone")] = str(real)
    edit_record(add_a_gone_one)
    [row] = [r for r in ops.call("validate", {"limit": 0}, str(app)).rows if r.kind == "stale-record"]
    assert "gone" in row.message
