"""Tests for the ground-truth verifiers."""

import os
import subprocess
import sys

import pytest

from claimverdict.config import Config
from claimverdict.models import Claim, ClaimType, Verdict
from claimverdict.verifiers import run_checks, run_command, verify_claim

PY = f'"{sys.executable}"'
FAIL = f'{PY} -c "import sys; sys.exit(1)"'
OK = f'{PY} -c "import sys; sys.exit(0)"'


def test_run_command_captures_exit_and_output(tmp_path):
    code, out = run_command(f'{PY} -c "print(\'hello\')"', str(tmp_path), 30)
    assert code == 0
    assert "hello" in out


def test_file_exists_true(tmp_path):
    (tmp_path / "a.py").write_text("x = 1")
    claim = Claim(ClaimType.FILE_EXISTS, "created a.py", target="a.py")
    assert verify_claim(claim, Config(), str(tmp_path)).verdict is Verdict.TRUE


def test_file_exists_false(tmp_path):
    claim = Claim(ClaimType.FILE_EXISTS, "created ghost.py", target="ghost.py")
    assert verify_claim(claim, Config(), str(tmp_path)).verdict is Verdict.FALSE


def test_tests_claim_false_when_command_fails(tmp_path):
    cfg = Config(commands={"tests": FAIL})
    claim = Claim(ClaimType.TESTS_PASS, "all tests pass")
    assert verify_claim(claim, cfg, str(tmp_path)).verdict is Verdict.FALSE


def test_tests_claim_true_when_command_passes(tmp_path):
    cfg = Config(commands={"tests": OK})
    claim = Claim(ClaimType.TESTS_PASS, "all tests pass")
    assert verify_claim(claim, cfg, str(tmp_path)).verdict is Verdict.TRUE


def test_tests_claim_unverifiable_without_command(tmp_path):
    claim = Claim(ClaimType.TESTS_PASS, "all tests pass")
    assert verify_claim(claim, Config(), str(tmp_path)).verdict is Verdict.UNVERIFIABLE


def test_modified_missing_file_is_false(tmp_path):
    claim = Claim(ClaimType.FILE_MODIFIED, "updated ghost.py", target="ghost.py")
    assert verify_claim(claim, Config(), str(tmp_path)).verdict is Verdict.FALSE


def _make(root, *names):
    for name in names:
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x = 1\n")


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _modified(root, target):
    claim = Claim(ClaimType.FILE_MODIFIED, f"updated {target}", target=target)
    return verify_claim(claim, Config(), str(root))


@pytest.fixture(params=["git", "plain"])
def project(request, tmp_path):
    if request.param == "git":
        _git(tmp_path, "init")
    return tmp_path


def test_bare_name_found_in_one_folder_is_unverifiable(project):
    _make(project, "src/claimverdict/config.py")
    result = _modified(project, "config.py")
    assert result.verdict is Verdict.UNVERIFIABLE
    assert "without its folder" in result.evidence.detail
    assert "src/claimverdict/config.py" in result.evidence.detail


def test_bare_name_found_in_several_places_names_at_most_three(project):
    _make(project, "a/config.py", "b/config.py", "c/config.py", "d/config.py")
    result = _modified(project, "config.py")
    assert result.verdict is Verdict.UNVERIFIABLE
    assert "a/config.py, b/config.py, c/config.py" in result.evidence.detail
    assert "d/config.py" not in result.evidence.detail


def test_bare_name_found_nowhere_is_false(project):
    _make(project, "src/other.py", "src/myconfig.py")
    assert _modified(project, "config.py").verdict is Verdict.FALSE


@pytest.mark.parametrize("name", ["*.py", "confi?.py", "[c]onfig.py"])
def test_bare_name_is_not_a_pattern(project, name):
    _make(project, "src/config.py")
    assert _modified(project, name).verdict is Verdict.FALSE


def test_named_folder_is_judged_as_written(project):
    _make(project, "src/claimverdict/config.py")
    assert _modified(project, "src/config.py").verdict is Verdict.FALSE


def test_bare_name_in_checked_folder_is_judged_as_before(tmp_path):
    _git(tmp_path, "init")
    _make(tmp_path, "config.py", "src/config.py")
    assert _modified(tmp_path, "config.py").verdict is Verdict.TRUE


def test_created_claim_is_judged_as_before(project):
    _make(project, "src/config.py")
    claim = Claim(ClaimType.FILE_EXISTS, "created config.py", target="config.py")
    assert verify_claim(claim, Config(), str(project)).verdict is Verdict.FALSE


def test_ignored_files_do_not_count(tmp_path):
    _git(tmp_path, "init")
    (tmp_path / ".gitignore").write_text(".venv/\nnode_modules/\n")
    _make(tmp_path, ".venv/lib/config.py", "node_modules/pkg/config.py")
    assert _modified(tmp_path, "config.py").verdict is Verdict.FALSE


def test_skipped_folders_do_not_count_without_git(tmp_path):
    _make(tmp_path, ".venv/config.py", "web/.git/config.py","web/node_modules/config.py", "src/__pycache__/config.py")
    assert _modified(tmp_path, "config.py").verdict is Verdict.FALSE


def test_deleted_file_does_not_count(tmp_path):
    _git(tmp_path, "init")
    _make(tmp_path, "src/config.py")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    (tmp_path / "src" / "config.py").unlink()
    assert _modified(tmp_path, "config.py").verdict is Verdict.FALSE


@pytest.mark.parametrize("tracked", [True, False], ids=["submodule", "untracked"])
def test_file_in_a_repository_below_is_found(tmp_path, tracked):
    _git(tmp_path, "init")
    inner = tmp_path / "libs" / "inner"
    _make(inner, "src/config.py")
    _git(inner, "init")
    _git(inner, "add", ".")
    _git(inner, "commit", "-m", "inner")
    if tracked:
        _git(tmp_path, "add", "libs/inner")
    result = _modified(tmp_path, "config.py")
    assert result.verdict is Verdict.UNVERIFIABLE
    assert "libs/inner/src/config.py" in result.evidence.detail


def test_search_of_a_damaged_repository_is_unverifiable(tmp_path):
    (tmp_path / ".git").write_text("gitdir: /no/such/place\n")
    assert _modified(tmp_path, "config.py").verdict is Verdict.UNVERIFIABLE


def test_unreadable_folder_is_unverifiable(tmp_path, monkeypatch):
    _make(tmp_path, "src/other.py")
    real = os.scandir

    def refuse(path="."):
        if os.path.basename(path) == "src":
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(os, "scandir", refuse)
    assert _modified(tmp_path, "config.py").verdict is Verdict.UNVERIFIABLE


def test_link_to_a_folder_is_not_followed(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    _make(tmp_path, "outside/config.py")
    if sys.platform == "win32":
        # A junction needs no special rights, unlike a symbolic link.
        subprocess.run(f'mklink /J "{root / "link"}" "{tmp_path / "outside"}"', shell=True, check=True)
    else:
        (root / "link").symlink_to(tmp_path / "outside", target_is_directory=True)
    assert _modified(root, "config.py").verdict is Verdict.FALSE


def test_run_checks_reports_required(tmp_path):
    cfg = Config(commands={"tests": OK}, required=["tests"])
    checks = run_checks(cfg, str(tmp_path))
    assert len(checks) == 1
    assert checks[0].ok is True
    assert checks[0].required is True
