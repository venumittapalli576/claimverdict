"""A pull request must not replace the settings the GitHub Action pins."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from claimverdict.cli import app
from claimverdict.config import find_config

runner = CliRunner()

STRICT = b"required:\n  - tests\n"
WEAK = b"required: []\n"
NOT_PINNED = "settings were not pinned"


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch):
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", "-c", "core.autocrlf=false", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _write(repo, files):
    for name, data in files.items():
        target = repo / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def _repo(tmp_path, files):
    """A repository whose ``base`` branch holds ``files``; the checkout is the PR."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _write(repo, {"app.py": b"x = 1\n", **files})
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    _git(repo, "branch", "base")
    return repo


def _pin(path, base="base"):
    return runner.invoke(app, ["pin-config", "--path", str(path), "--base", base])


def _files(root):
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(root).parts
    }


def _link(target, link, is_dir=False):
    try:
        os.symlink(target, link, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("the system cannot make links")


def _found(folder):
    source = find_config(folder)
    return None if source is None else (source, source.read_bytes())


# -- the five reported cases -------------------------------------------------


@pytest.mark.parametrize("renamed", [False, True], ids=["added", "renamed"])
def test_added_yaml_does_not_override_base_yml(tmp_path, renamed):
    repo = _repo(tmp_path, {".claimverdict.yml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    if renamed:
        (repo / ".claimverdict.yml").unlink()
    result = _pin(repo)
    assert result.exit_code == 0
    assert not (repo / ".claimverdict.yaml").exists()
    assert _found(repo) == (repo.resolve() / ".claimverdict.yml", STRICT)
    assert "Removed .claimverdict.yaml" in result.output


def test_a_new_name_cannot_outrank_the_old_name_of_the_base(tmp_path):
    repo = _repo(tmp_path, {".veridict.yaml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    result = _pin(repo)
    assert result.exit_code == 0
    assert not (repo / ".claimverdict.yaml").exists()
    assert _found(repo) == (repo.resolve() / ".veridict.yaml", STRICT)


def test_settings_name_turned_into_a_folder(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    (repo / ".claimverdict.yaml").unlink()
    _write(repo, {".claimverdict.yaml/x": b"x", ".claimverdict.yml": WEAK})
    assert _pin(repo).exit_code == 0
    assert (repo / ".claimverdict.yaml").read_bytes() == STRICT
    assert not (repo / ".claimverdict.yml").exists()


def test_settings_in_a_subfolder_are_pinned(tmp_path):
    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    _write(repo, {"sub/.claimverdict.yaml": WEAK})
    result = _pin(repo / "sub")
    assert result.exit_code == 0
    assert (repo / "sub" / ".claimverdict.yaml").read_bytes() == STRICT
    assert "Restored sub/.claimverdict.yaml" in result.output


def test_subfolder_cannot_override_the_top_settings(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yml": STRICT, "sub/code.py": b""})
    _write(repo, {"sub/.claimverdict.yaml": WEAK})
    assert _pin(repo / "sub").exit_code == 0
    assert _found(repo / "sub") == (repo.resolve() / ".claimverdict.yml", STRICT)


def test_top_settings_are_not_copied_over_the_subfolders(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yaml": WEAK, "sub/.claimverdict.yaml": STRICT})
    before = _files(repo)
    result = _pin(repo / "sub")
    assert result.exit_code == 0
    assert _files(repo) == before
    assert result.output == ""


# -- the rule ----------------------------------------------------------------


def test_deleted_settings_and_folder_are_restored(tmp_path):
    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    (repo / "sub" / ".claimverdict.yaml").unlink()
    (repo / "sub").rmdir()
    assert _pin(repo / "sub").exit_code == 0
    assert (repo / "sub" / ".claimverdict.yaml").read_bytes() == STRICT


def test_folder_between_top_and_path(tmp_path):
    repo = _repo(tmp_path, {"a/.claimverdict.yml": STRICT, "a/b/code.py": b""})
    _write(repo, {"a/.claimverdict.yml": WEAK, ".claimverdict.yaml": WEAK})
    assert _pin(repo / "a" / "b").exit_code == 0
    assert (repo / "a" / ".claimverdict.yml").read_bytes() == STRICT
    assert not (repo / ".claimverdict.yaml").exists()


def test_other_files_are_untouched(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT, "sub/code.py": b"1", "other/.claimverdict.yaml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK, "sub/code.py": b"2", "other/.claimverdict.yaml": WEAK, "new.txt": b"n"})
    before = _files(repo)
    assert _pin(repo / "sub").exit_code == 0
    assert _files(repo) == {**before, ".claimverdict.yaml": STRICT}


def test_windows_line_endings_are_kept(tmp_path):
    data = b"required:\r\n  - tests\r\n"
    repo = _repo(tmp_path, {".claimverdict.yaml": data})
    _write(repo, {".claimverdict.yaml": WEAK})
    assert _pin(repo).exit_code == 0
    assert (repo / ".claimverdict.yaml").read_bytes() == data


@pytest.mark.parametrize("exists", [True, False], ids=["to-a-file", "dangling"])
def test_link_in_the_way_is_not_written_through(tmp_path, exists):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    outside = tmp_path / "outside.yaml"
    if exists:
        outside.write_bytes(WEAK)
    (repo / ".claimverdict.yaml").unlink()
    _link(outside, repo / ".claimverdict.yaml")
    assert _pin(repo).exit_code == 0
    assert not (repo / ".claimverdict.yaml").is_symlink()
    assert (repo / ".claimverdict.yaml").read_bytes() == STRICT
    assert (outside.read_bytes() == WEAK) if exists else (not outside.exists())


def test_folder_replaced_by_a_link_is_not_followed(tmp_path):
    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    outside = tmp_path / "outside"
    _write(outside, {".claimverdict.yaml": WEAK})
    (repo / "sub" / ".claimverdict.yaml").unlink()
    (repo / "sub").rmdir()
    _link(outside, repo / "sub", is_dir=True)
    assert _pin(repo / "sub").exit_code == 0
    assert not (repo / "sub").is_symlink()
    assert (repo / "sub" / ".claimverdict.yaml").read_bytes() == STRICT
    assert _files(outside) == {".claimverdict.yaml": WEAK}


def test_settings_that_are_a_link_on_the_base(tmp_path):
    repo = _repo(tmp_path, {"ci/settings.yaml": STRICT})
    _link("ci/settings.yaml", repo / ".claimverdict.yaml")
    _git(repo, "-c", "core.symlinks=true", "add", ".")
    _git(repo, "commit", "-m", "link")
    _git(repo, "branch", "-f", "base")
    _write(repo, {"ci/settings.yaml": WEAK})
    assert _pin(repo).exit_code == 0
    assert (repo / ".claimverdict.yaml").read_bytes() == STRICT
    assert (repo / "ci" / "settings.yaml").read_bytes() == WEAK


@pytest.mark.skipif(os.name != "nt", reason="junctions are Windows only")
@pytest.mark.parametrize("where", ["sub", "sub/.claimverdict.yaml"], ids=["folder", "file"])
def test_junction_in_the_way_is_not_followed(tmp_path, where):
    import _winapi

    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    outside = tmp_path / "outside"
    _write(outside, {".claimverdict.yaml": WEAK})
    (repo / "sub" / ".claimverdict.yaml").unlink()
    if where == "sub":
        (repo / "sub").rmdir()
    _winapi.CreateJunction(str(outside), str(repo / where))
    assert _pin(repo / "sub").exit_code == 0
    assert (repo / "sub" / ".claimverdict.yaml").read_bytes() == STRICT
    assert _files(outside) == {".claimverdict.yaml": WEAK}


def test_link_committed_on_the_base_gives_the_bytes_it_points_to(tmp_path):
    # Added through the index, so this runs where the system cannot make links.
    repo = _repo(tmp_path, {"ci/settings.yaml": STRICT, ".claimverdict.yaml": b"ci/settings.yaml"})
    blob = subprocess.run(
        ["git", "hash-object", ".claimverdict.yaml"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()
    _git(repo, "update-index", "--cacheinfo", f"120000,{blob},.claimverdict.yaml")
    _git(repo, "commit", "-m", "link")
    _git(repo, "branch", "-f", "base")
    _write(repo, {"ci/settings.yaml": WEAK})
    assert _pin(repo).exit_code == 0
    assert (repo / ".claimverdict.yaml").read_bytes() == STRICT
    assert (repo / "ci" / "settings.yaml").read_bytes() == WEAK


# -- a git program or a repository the pull request brings along --------------


def _plant_git(folder):
    """Put a program named git in ``folder`` that is not git."""
    folder.mkdir(exist_ok=True)
    if os.name == "nt":
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", folder / "git.exe")
    else:
        (folder / "git").write_text("#!/bin/sh\nexit 1\n")
        (folder / "git").chmod(0o755)


@pytest.mark.parametrize("entries", [[], ["", "."], ["{repo}/bin"]], ids=["cwd", "relative", "in-checkout"])
def test_git_from_the_checkout_is_not_run(tmp_path, monkeypatch, entries):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    _plant_git(repo)
    _plant_git(repo / "bin")
    # When set, this makes Windows skip the current directory; runners don't set it.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    search = [entry.format(repo=repo) for entry in entries] + [os.environ["PATH"]]
    monkeypatch.setenv("PATH", os.pathsep.join(search))
    monkeypatch.chdir(repo)
    result = _pin(".")
    assert result.exit_code == 0
    assert "Restored .claimverdict.yaml" in result.output
    assert (repo / ".claimverdict.yaml").read_bytes() == STRICT


def _commit_submodule(repo, name, files):
    """Make ``name`` a repository of its own holding ``files``, and record it in ``repo``."""
    inner = repo / name
    _git(repo, "rm", "-r", "-q", "--cached", "--ignore-unmatch", name)
    _write(inner, files)
    _git(inner, "init", "-b", "main")
    _git(inner, "add", ".")
    _git(inner, "commit", "-m", "inner")
    _git(repo, "add", name)
    _git(repo, "commit", "-m", f"{name} is a submodule")
    return inner


def test_folder_replaced_by_a_submodule_is_pinned(tmp_path):
    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    sub = _commit_submodule(repo, "sub", {".claimverdict.yaml": WEAK})
    assert _pin(sub).exit_code == 0
    assert (sub / ".claimverdict.yaml").read_bytes() == STRICT


def test_added_submodule_does_not_override_the_top_settings(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    sub = _commit_submodule(repo, "sub", {".claimverdict.yaml": WEAK, "a/.claimverdict.yml": WEAK})
    assert _pin(sub / "a").exit_code == 0
    assert _found(sub / "a") == (repo.resolve() / ".claimverdict.yaml", STRICT)


def test_submodule_cannot_supply_the_base(tmp_path):
    # The base name exists only in the submodule, whose author picks what it holds.
    repo = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    sub = _commit_submodule(repo, "sub", {".claimverdict.yaml": WEAK})
    _git(sub, "branch", "only-here")
    result = _pin(sub, base="only-here")
    assert result.exit_code == 1
    assert "submodule" in result.output


def test_moved_submodule_gets_the_settings_of_the_commit_on_the_base(tmp_path):
    repo = _repo(tmp_path, {})
    sub = _commit_submodule(repo, "sub", {".claimverdict.yaml": STRICT})
    _git(repo, "branch", "-f", "base")
    _write(sub, {".claimverdict.yaml": WEAK})
    _git(sub, "commit", "-am", "weak")
    _git(repo, "commit", "-am", "move sub")
    assert _pin(sub).exit_code == 0
    assert (sub / ".claimverdict.yaml").read_bytes() == STRICT


def test_submodule_whose_base_commit_is_missing_exits_1(tmp_path):
    repo = _repo(tmp_path, {})
    sub = _commit_submodule(repo, "sub", {".claimverdict.yaml": STRICT})
    _git(repo, "branch", "-f", "base")
    (sub / ".git").rename(tmp_path / "gone")
    _write(sub, {".claimverdict.yaml": WEAK})
    result = _pin(sub)
    assert result.exit_code == 1
    assert "sub is a submodule on the base" in result.output


def test_separate_checkout_inside_another_uses_its_own_base(tmp_path):
    # Not a submodule: the workflow put a second repository there.
    outer = _repo(tmp_path, {".claimverdict.yaml": b"required: [lint]\n"})
    inner = _repo(outer, {".claimverdict.yaml": STRICT})
    _write(inner, {".claimverdict.yaml": WEAK})
    assert _pin(inner).exit_code == 0
    assert (inner / ".claimverdict.yaml").read_bytes() == STRICT


def test_repository_reached_through_a_link_is_not_the_top(tmp_path):
    repo = _repo(tmp_path, {"sub/x/.claimverdict.yaml": STRICT})
    other = _repo(tmp_path / "repo", {".claimverdict.yaml": WEAK})
    (repo / "sub").rename(tmp_path / "old")
    (repo / "links").mkdir()
    other.rename(repo / "links" / "x")
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(repo / "links"), str(repo / "sub"))
    else:
        _link(repo / "links", repo / "sub", is_dir=True)
    assert _pin(repo / "sub" / "x").exit_code == 0
    assert (repo / "sub" / "x" / ".claimverdict.yaml").read_bytes() == STRICT
    assert (repo / "links" / "x" / ".claimverdict.yaml").read_bytes() == WEAK


# -- stay as today -----------------------------------------------------------


def test_first_settings_file_can_be_added(tmp_path):
    repo = _repo(tmp_path, {"sub/code.py": b""})
    _write(repo, {".claimverdict.yaml": WEAK, "sub/.claimverdict.yml": WEAK})
    before = _files(repo)
    result = _pin(repo / "sub")
    assert (result.exit_code, result.output) == (0, "")
    assert _files(repo) == before


def test_no_base_changes_nothing(tmp_path):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    result = _pin(repo, base="")
    assert (result.exit_code, result.output) == (0, "")
    assert (repo / ".claimverdict.yaml").read_bytes() == WEAK


@pytest.mark.parametrize("base", ["no-such-ref", "--all", "-h", "--output=x"])
def test_unreadable_base_warns_once(tmp_path, base):
    repo = _repo(tmp_path, {".claimverdict.yaml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    before = _files(repo)
    result = _pin(repo, base=base)
    assert result.exit_code == 0
    assert NOT_PINNED in result.output
    assert len(result.output.splitlines()) == 1
    assert _files(repo) == before


def test_folder_outside_git_warns_once(tmp_path):
    _write(tmp_path, {".claimverdict.yaml": WEAK})
    result = _pin(tmp_path)
    assert result.exit_code == 0
    assert NOT_PINNED in result.output
    assert len(result.output.splitlines()) == 1
    assert (tmp_path / ".claimverdict.yaml").read_bytes() == WEAK


# -- failure and wiring ------------------------------------------------------


def test_failure_halfway_exits_1_and_says_why(tmp_path, monkeypatch):
    repo = _repo(tmp_path, {".claimverdict.yml": STRICT})
    _write(repo, {".claimverdict.yaml": WEAK})
    real_unlink = os.unlink

    def locked(path, *args, **kwargs):
        if Path(path).name == ".claimverdict.yaml":
            raise PermissionError("file is locked")
        real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", locked)
    result = _pin(repo)
    assert result.exit_code == 1
    assert "file is locked" in result.output


def test_command_is_hidden():
    assert "pin-config" not in runner.invoke(app, ["--help"]).output


def _step_script():
    action = yaml.safe_load((Path(__file__).parents[1] / "action.yml").read_text(encoding="utf-8"))
    return next(s for s in action["runs"]["steps"] if s.get("id") == "verdict")["run"]


def _bash():
    if os.name != "nt":
        return shutil.which("bash")
    # Plain "bash" can be WSL on Windows; take the one that comes with git.
    for parent in Path(shutil.which("git") or "").parents:
        if (parent / "bin" / "bash.exe").is_file():
            return str(parent / "bin" / "bash.exe")
    return None


@pytest.mark.parametrize("path", ["sub", "app.py/gone"], ids=["submodule", "missing-folder"])
def test_action_step_fetches_the_base_into_the_outer_repository(tmp_path, path):
    bash = _bash()
    if bash is None or (os.name == "nt" and subprocess.run([bash, "-c", "true"], capture_output=True).returncode):
        pytest.skip("bash cannot run here")
    origin = _repo(tmp_path, {"sub/.claimverdict.yaml": STRICT})
    base = subprocess.run(
        ["git", "rev-parse", "base"], cwd=origin, check=True, capture_output=True, text=True
    ).stdout.strip()
    _commit_submodule(origin, "sub", {".claimverdict.yaml": WEAK})
    clone = tmp_path / "clone"
    _git(tmp_path, "clone", "--depth", "1", origin.as_uri(), str(clone))
    _git(clone / "sub", "init", "-b", "main")
    has_base = ["git", "cat-file", "-e", f"{base}^{{commit}}"]
    assert subprocess.run(has_base, cwd=clone, capture_output=True).returncode != 0

    script = _step_script()
    fetch = script[script.index('base="$VD_DIFF_BASE"') : script.index("pinned=0")]
    env = {**os.environ, "VD_PATH": path, "VD_DIFF_BASE": base, "VD_PR_BASE": ""}
    subprocess.run([bash, "-c", fetch], cwd=clone, env=env, check=True, capture_output=True, timeout=60)
    assert subprocess.run(has_base, cwd=clone, capture_output=True).returncode == 0


def test_action_step_calls_the_command():
    script = _step_script()
    assert 'claimverdict pin-config --path "$VD_PATH" --base "$base"' in script
    assert "for f in" not in script
    assert "vd-base-config" not in script
    assert "python -m" not in script
