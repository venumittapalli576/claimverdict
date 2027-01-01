"""A scan git cannot run must never pass, and a skipped one must never be hidden."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from claimverdict.cli import app
from claimverdict.config import Config
from claimverdict.models import Claim, ClaimType, Verdict
from claimverdict.scanners import _git_bytes, collect_added_lines
from claimverdict.verifiers import verify_claim

runner = CliRunner()

# Assembled at runtime so no key-shaped literal appears in this repo.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
PLAIN_VERIFIED = "Verified — claims hold up"
PARTLY_CHECKED = "Checks passed — but not everything was checked"


@pytest.fixture(autouse=True)
def _clean_git_env(monkeypatch):
    # A developer's own settings (safe.directory, GIT_DIR) must not decide these.
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_WORK_TREE", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("COLUMNS", "200")


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


def _repo(path):
    path.mkdir(exist_ok=True)
    _git(path, "init", "-b", "main")
    (path / "base.py").write_text("x = 1\n")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "base")
    return path


def _configure(folder, *, secrets=True, todos=False):
    (folder / ".claimverdict.yaml").write_text(
        "commands:\n"
        f"  tests: '\"{sys.executable}\" -c \"pass\"'\n"
        "checks:\n"
        f"  no_secrets: {str(secrets).lower()}\n"
        f"  no_new_todos: {str(todos).lower()}\n"
        "required:\n"
        "  - tests\n"
    )


def _leak(folder):
    (folder / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    _git(folder, "add", "leak.py")


def _refuse(monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_TEST_ASSUME_DIFFERENT_OWNER", "1")


def _hide_git(monkeypatch, tmp_path):
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))


BREAKAGES = pytest.mark.parametrize("break_git", [_refuse, _hide_git], ids=["refused", "missing"])


def _run(folder, *args):
    return runner.invoke(app, ["run", "--path", str(folder), *args])


def _run_json(folder, *args):
    result = _run(folder, "--json", *args)
    return result.exit_code, json.loads(result.stdout)


def _assert_could_not_scan(folder):
    code, report = _run_json(folder)
    checks = {c["name"]: c for c in report["checks"]}
    assert code == 1
    assert checks["no_secrets"]["ok"] is False
    assert checks["no_secrets"]["evidence"]["detail"].startswith("could not scan: ")
    assert report["headline"] != PLAIN_VERIFIED


# -- git cannot be used ------------------------------------------------------


@BREAKAGES
@pytest.mark.parametrize("strict", [[], ["--strict"]], ids=["plain", "strict"])
def test_leak_is_not_verified_when_git_cannot_be_used(tmp_path, monkeypatch, break_git, strict):
    repo = _repo(tmp_path / "repo")
    _configure(repo)
    _leak(repo)
    break_git(monkeypatch, tmp_path)
    result = _run(repo, "--md", *strict)
    assert result.exit_code == 1
    assert "could not scan: " in result.output
    assert PLAIN_VERIFIED not in result.output


def test_refusal_gives_gits_own_reason(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _refuse(monkeypatch, tmp_path)
    error = collect_added_lines(str(repo)).error
    assert "safe.directory" in error
    assert "\n" not in error
    assert len(error) < 600


def test_missing_git_says_so(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _hide_git(monkeypatch, tmp_path)
    assert "not found on PATH" in collect_added_lines(str(repo)).error


def test_git_timeout_is_an_error(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")

    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("git", 7)

    monkeypatch.setattr(subprocess, "run", slow)
    scan = collect_added_lines(str(repo), timeout=7)
    assert scan.not_a_repo is False
    assert "timed out after 7s" in scan.error


def test_damaged_git_folder_is_an_error(tmp_path):
    repo = _repo(tmp_path / "repo")
    _configure(repo)
    _leak(repo)
    (repo / ".git" / "HEAD").write_text("garbage\n")
    _assert_could_not_scan(repo)


def test_git_file_pointing_nowhere_is_an_error(tmp_path):
    _configure(tmp_path)
    (tmp_path / ".git").write_text("gitdir: /no/such/place\n")
    _assert_could_not_scan(tmp_path)


def test_git_dir_variable_means_it_is_not_a_plain_folder(tmp_path, monkeypatch):
    _configure(tmp_path)
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "gone"))
    _assert_could_not_scan(tmp_path)


@BREAKAGES
@pytest.mark.parametrize("layout", ["worktree", "subfolder"])
def test_worktrees_and_subfolders_are_repositories(tmp_path, monkeypatch, break_git, layout):
    repo = _repo(tmp_path / "repo")
    if layout == "worktree":
        folder = tmp_path / "tree"
        _git(repo, "worktree", "add", str(folder))
        assert (folder / ".git").is_file()
    else:
        folder = repo / "a" / "b"
        folder.mkdir(parents=True)
    _configure(folder)
    _leak(folder)
    assert _run(folder, "--json").exit_code == 1
    break_git(monkeypatch, tmp_path)
    _assert_could_not_scan(folder)


def test_todo_scan_fails_but_does_not_gate_when_git_refuses(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    _configure(repo, secrets=False, todos=True)
    _refuse(monkeypatch, tmp_path)
    code, report = _run_json(repo)
    checks = {c["name"]: c for c in report["checks"]}
    assert code == 0
    assert checks["no_new_todos"]["ok"] is False
    assert checks["no_new_todos"]["required"] is False
    assert checks["no_new_todos"]["evidence"]["detail"].startswith("could not scan: ")
    assert report["headline"] != PLAIN_VERIFIED


@BREAKAGES
def test_no_secrets_claim_gives_the_true_reason(tmp_path, monkeypatch, break_git):
    repo = _repo(tmp_path / "repo")
    break_git(monkeypatch, tmp_path)
    result = verify_claim(Claim(ClaimType.NO_SECRETS, "no secrets"), Config(), str(repo))
    assert result.verdict is Verdict.UNVERIFIABLE
    assert result.evidence.detail != "not a git repository"
    assert "git" in result.evidence.detail


# -- a git program that lies in the checked project --------------------------


def _plant_git(folder):
    """Put a program named git in ``folder`` that is not git."""
    folder.mkdir(exist_ok=True)
    if os.name == "nt":
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "whoami.exe", folder / "git.exe")
    else:
        # Succeeds and prints nothing, as git does when there are no changes.
        (folder / "git").write_text("#!/bin/sh\nexit 0\n")
        (folder / "git").chmod(0o755)


def _leaking_repo_with_planted_git(tmp_path, monkeypatch):
    repo = _repo(tmp_path / "repo")
    (repo / "sub").mkdir()
    for folder in (repo, repo / "sub"):
        _configure(folder)
        _leak(folder)
        _plant_git(folder)
    _plant_git(repo / "bin")
    # When set, this makes Windows skip the current directory; runners don't set it.
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    return repo


def _secret_check(folder):
    code, report = _run_json(folder)
    [check] = [c for c in report["checks"] if c["name"] == "no_secrets"]
    assert code == 1
    assert check["ok"] is False
    return check["evidence"]["detail"]


PLANTED = pytest.mark.parametrize(
    "entries",
    [[], ["", "."], ["{repo}"], ["{repo}/bin"]],
    ids=["cwd", "relative", "project", "in-project"],
)


@PLANTED
@pytest.mark.parametrize("checked", [".", "sub"])
def test_git_from_the_project_is_not_run(tmp_path, monkeypatch, entries, checked):
    repo = _leaking_repo_with_planted_git(tmp_path, monkeypatch)
    search = [entry.format(repo=repo) for entry in entries] + [os.environ["PATH"]]
    monkeypatch.setenv("PATH", os.pathsep.join(search))
    monkeypatch.chdir(repo / checked)
    assert "leak.py:1 — AWS access key ID" in _secret_check(".")


@PLANTED
@pytest.mark.parametrize("checked", [".", "sub"])
def test_only_git_from_the_project_means_the_scan_could_not_run(tmp_path, monkeypatch, entries, checked):
    repo = _leaking_repo_with_planted_git(tmp_path, monkeypatch)
    monkeypatch.setenv("PATH", os.pathsep.join(entry.format(repo=repo) for entry in entries))
    monkeypatch.chdir(repo / checked)
    detail = _secret_check(".")
    assert detail.startswith("could not scan: ")
    assert "git was not found on PATH" in detail
    # The part of the scan that reads the diff says the same.
    code, out, err = _git_bytes(["diff"], ".", 60)
    assert (code, out) == (1, b"")
    assert "git was not found on PATH" in err


def test_git_from_a_project_reached_through_a_link_is_not_run(tmp_path, monkeypatch):
    repo = _leaking_repo_with_planted_git(tmp_path, monkeypatch)
    link = tmp_path / "link"
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(repo / "sub"), str(link))
    else:
        os.symlink(repo / "sub", link, target_is_directory=True)
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo / "bin"), os.environ["PATH"]]))
    assert "leak.py:1 — AWS access key ID" in _secret_check(link)


def test_git_from_the_work_tree_variable_is_not_run(tmp_path, monkeypatch):
    repo = _leaking_repo_with_planted_git(tmp_path, monkeypatch)
    (repo / ".git").rename(tmp_path / "elsewhere")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "elsewhere"))
    monkeypatch.setenv("GIT_WORK_TREE", str(repo))
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo / "bin"), os.environ["PATH"]]))
    assert "leak.py:1 — AWS access key ID" in _secret_check(repo / "sub")


def _plant_git_script(folder, marker):
    """Put a script named git in ``folder`` that leaves ``marker`` and claims a change."""
    folder.mkdir(exist_ok=True)
    if os.name == "nt":
        (folder / "git.bat").write_text(f'@echo off\necho ran > "{marker}"\necho  M base.py\n')
    else:
        (folder / "git").write_text(f"#!/bin/sh\necho ran > '{marker}'\necho ' M base.py'\n")
        (folder / "git").chmod(0o755)


def _modified_claim(folder):
    claim = Claim(ClaimType.FILE_MODIFIED, "I updated base.py", target="base.py")
    return verify_claim(claim, Config(), str(folder)).verdict


@PLANTED
@pytest.mark.parametrize("real_git", [True, False], ids=["real-git", "no-other-git"])
def test_modified_claim_does_not_run_git_from_the_project(tmp_path, monkeypatch, entries, real_git):
    repo = _repo(tmp_path / "repo")
    marker = tmp_path / "ran"
    _plant_git_script(repo, marker)
    _plant_git_script(repo / "bin", marker)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    search = [entry.format(repo=repo) for entry in entries] + [os.environ["PATH"]] * real_git
    monkeypatch.setenv("PATH", os.pathsep.join(search))
    monkeypatch.chdir(repo)
    # base.py is unchanged, so only the planted program would call it modified.
    assert _modified_claim(repo) is Verdict.UNVERIFIABLE
    assert not marker.exists()


@PLANTED
def test_modified_claim_uses_the_real_git(tmp_path, monkeypatch, entries):
    repo = _repo(tmp_path / "repo")
    (repo / "base.py").write_text("x = 2\n")
    _plant_git(repo)
    _plant_git(repo / "bin")
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    search = [entry.format(repo=repo) for entry in entries] + [os.environ["PATH"]]
    monkeypatch.setenv("PATH", os.pathsep.join(search))
    monkeypatch.chdir(repo)
    assert _modified_claim(repo) is Verdict.TRUE


# -- a folder that really is not a git project -------------------------------


def test_non_repository_json_reports_the_skipped_scan(tmp_path):
    _configure(tmp_path)
    code, report = _run_json(tmp_path)
    assert code == 0
    assert report["headline"] == PARTLY_CHECKED
    assert report["trust_score"] == 100
    assert [c["name"] for c in report["checks"]] == ["tests"]
    assert report["summary"]["checks_passed"] == 1
    assert report["summary"]["checks_failed"] == 0
    assert report["summary"]["checks_skipped"] == 1
    # An enabled no_secrets is always required, listed or not.
    assert report["skipped_checks"] == [{"name": "no_secrets", "required": True, "reason": "not a git repository"}]


@pytest.mark.parametrize("flags", [[], ["--md"]], ids=["terminal", "markdown"])
def test_non_repository_text_reports_the_skipped_scan(tmp_path, flags):
    _configure(tmp_path)
    result = _run(tmp_path, *flags)
    assert result.exit_code == 0
    assert PARTLY_CHECKED in result.output
    assert PLAIN_VERIFIED not in result.output
    assert "no_secrets" in result.output
    assert "skipped" in result.output
    assert "not a git repository" in result.output
    if flags:
        assert result.output.startswith("### ⚠️")


def test_non_repository_with_nothing_else_to_run_still_shows_the_skip(tmp_path):
    result = _run(tmp_path, "--md")
    assert result.exit_code == 0
    assert "Nothing was checked" in result.output
    assert "not a git repository" in result.output


@pytest.mark.parametrize("flags", [[], ["--md"], ["--json"]], ids=["terminal", "markdown", "json"])
def test_disabled_scan_is_not_mentioned_outside_git(tmp_path, flags):
    _configure(tmp_path, secrets=False)
    result = _run(tmp_path, *flags)
    assert result.exit_code == 0
    # JSON escapes the dash, so compare the parsed headline there.
    shown = json.loads(result.stdout)["headline"] if flags == ["--json"] else result.output
    assert PLAIN_VERIFIED in shown
    assert "no_secrets" not in result.output
    assert "not a git repository" not in result.output


# -- a normal repository is unchanged ----------------------------------------


@pytest.mark.parametrize("leaked", [True, False], ids=["leak", "clean"])
def test_normal_repository(tmp_path, leaked):
    repo = _repo(tmp_path / "repo")
    _configure(repo)
    if leaked:
        _leak(repo)
    code, report = _run_json(repo)
    assert code == int(leaked)
    assert report["headline"] == ("Required checks failed" if leaked else PLAIN_VERIFIED)
    assert report["skipped_checks"] == []
    assert [c["name"] for c in report["checks"]] == ["tests", "no_secrets"]
