"""`claimverdict run --strict` also fails when something asked for was not checked."""

import json
import os
import subprocess
import sys

import pytest
import yaml
from typer.testing import CliRunner

from claimverdict.cli import app

runner = CliRunner()

# Assembled at runtime so no key-shaped literal appears in this repo.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
STRICT_HEADLINE = "--strict failed: not everything asked for was checked"

PASS = f'"{sys.executable}" -c "pass"'
FAIL = f'"{sys.executable}" -c "raise SystemExit(3)"'
SLOW = f'"{sys.executable}" -c "import time; time.sleep(3)"'

STRICT = pytest.mark.parametrize("strict", [False, True], ids=["plain", "strict"])


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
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


def _configure(folder, commands=None, required=(), secrets=False, todos=False, **extra):
    config = {
        "commands": {"tests": PASS} if commands is None else commands,
        "checks": {"no_secrets": secrets, "no_new_todos": todos},
        "required": list(required),
        **extra,
    }
    (folder / ".claimverdict.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")


def _repo(folder):
    """Commit whatever is in ``folder`` so the working tree is clean."""
    _git(folder, "init", "-b", "main")
    _git(folder, "add", ".")
    _git(folder, "commit", "--allow-empty", "-m", "base")


def _run(folder, strict, *args):
    flags = ["--strict"] if strict else []
    return runner.invoke(app, ["run", "--path", str(folder), *flags, *args])


def _report(folder, strict, *args):
    result = _run(folder, strict, "--json", *args)
    return result.exit_code, json.loads(result.stdout)


def _names(report):
    return [failure["name"] for failure in report["strict_failures"]]


def _assert_outcome(folder, strict, names, *args):
    code, report = _report(folder, strict, *args)
    if strict:
        assert code == 1
        assert _names(report) == names
        assert all(failure["reason"] for failure in report["strict_failures"])
        assert report["headline"] == STRICT_HEADLINE
    else:
        assert code == 0
        assert report["strict_failures"] == []
        assert "strict" not in report["headline"]


# -- the five cases ------------------------------------------------------


@STRICT
@pytest.mark.parametrize(
    "commands, name",
    [({"tests": None, "lint": PASS}, "tests"), ({"tests": PASS}, "tsets"), ({"e2e": PASS, "tests": PASS}, "e2e")],
    ids=["null", "misspelled", "not-a-slot"],
)
def test_required_name_that_is_no_check(tmp_path, strict, commands, name):
    _configure(tmp_path, commands=commands, required=[name])
    _assert_outcome(tmp_path, strict, [name])


@STRICT
def test_required_written_as_one_word_names_that_word(tmp_path, strict):
    (tmp_path / ".claimverdict.yaml").write_text(
        yaml.safe_dump({"commands": {"tests": PASS}, "checks": {"no_secrets": False}, "required": "tsets"})
    )
    _assert_outcome(tmp_path, strict, ["tsets"])


@STRICT
def test_timed_out_command_that_is_not_required(tmp_path, strict):
    _configure(tmp_path, commands={"tests": PASS, "lint": SLOW}, timeout=1)
    _assert_outcome(tmp_path, strict, ["lint"])


@STRICT
def test_scanner_that_could_not_scan_and_is_not_required(tmp_path, strict):
    _configure(tmp_path, todos=True)
    _repo(tmp_path)
    _assert_outcome(tmp_path, strict, ["no_new_todos"], "--diff-base", "no-such-ref")


@STRICT
def test_scanner_skipped_outside_a_git_project(tmp_path, strict):
    _configure(tmp_path, secrets=True)
    _assert_outcome(tmp_path, strict, ["no_secrets"])


@STRICT
def test_nothing_ran_and_nothing_was_skipped(tmp_path, strict):
    _configure(tmp_path, commands={})
    _assert_outcome(tmp_path, strict, [""])


# -- still exit 0 --------------------------------------------------------


def test_unconfigured_slots_that_are_not_required_pass(tmp_path):
    _configure(tmp_path, required=["tests"])
    code, report = _report(tmp_path, strict=True)
    assert code == 0
    assert report["strict_failures"] == []
    assert report["headline"] == "Verified — claims hold up"


@pytest.mark.parametrize("command", [FAIL, "claimverdict-no-such-command"], ids=["failed", "not-found"])
def test_failed_check_that_is_not_required_passes(tmp_path, command):
    _configure(tmp_path, commands={"tests": PASS, "lint": command}, required=["tests"])
    code, report = _report(tmp_path, strict=True)
    assert code == 0
    assert report["strict_failures"] == []


def test_clean_tree_with_nothing_to_scan_passes(tmp_path):
    _configure(tmp_path, commands={}, secrets=True, todos=True)
    _repo(tmp_path)
    code, report = _report(tmp_path, strict=True)
    assert code == 0
    assert report["strict_failures"] == []


def test_required_scanner_that_is_switched_off_passes(tmp_path):
    _configure(tmp_path, required=["tests", "no_secrets", "no_new_todos"])
    code, report = _report(tmp_path, strict=True)
    assert code == 0
    assert report["strict_failures"] == []


# -- combinations --------------------------------------------------------


def test_two_reasons_at_once(tmp_path):
    _configure(tmp_path, required=["tsets"], secrets=True)
    _assert_outcome(tmp_path, True, ["tsets", "no_secrets"])


def test_failed_required_check_keeps_its_headline_and_lists_reasons(tmp_path):
    _configure(tmp_path, commands={"tests": FAIL}, required=["tests", "tsets"])
    code, report = _report(tmp_path, strict=True)
    assert code == 1
    assert report["headline"] == "Required checks failed"
    assert _names(report) == ["tsets"]


@STRICT
def test_leaked_key_never_exits_zero(tmp_path, strict):
    _configure(tmp_path, secrets=True)
    _repo(tmp_path)
    (tmp_path / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    code, report = _report(tmp_path, strict)
    assert code == 1
    assert report["headline"] == "Required checks failed"
    assert report["strict_failures"] == []


# -- report formats ------------------------------------------------------


@pytest.mark.parametrize("flags", [[], ["--md"], ["--json"]], ids=["terminal", "markdown", "json"])
def test_every_format_lists_every_reason(tmp_path, flags):
    _configure(tmp_path, required=["tsets"], secrets=True)
    result = _run(tmp_path, True, *flags)
    assert result.exit_code == 1
    assert STRICT_HEADLINE in result.stdout
    for text in ("tsets", "no_secrets", "not a configured command", "skipped: not a git repository"):
        assert text in result.stdout
    assert "Verified" not in result.stdout


def test_markdown_badge_is_not_a_pass(tmp_path):
    _configure(tmp_path, required=["tsets"])
    assert _run(tmp_path, True, "--md").stdout.startswith("### ❌")
    assert _run(tmp_path, False, "--md").stdout.startswith("### ✅")


def test_report_without_strict_says_nothing_about_it(tmp_path):
    _configure(tmp_path, required=["tsets"])
    for flags in ([], ["--md"]):
        assert "strict" not in _run(tmp_path, False, *flags).stdout


# -- check is unchanged --------------------------------------------------


@STRICT
@pytest.mark.parametrize("summary, unverifiable", [("Created `real.py`.", False), ("All tests pass.", True)])
def test_check_is_unchanged(tmp_path, strict, summary, unverifiable):
    _configure(tmp_path, commands={}, required=["tsets"], secrets=True)
    (tmp_path / "real.py").write_text("x = 1\n")
    transcript = tmp_path / "summary.md"
    transcript.write_text(summary)
    flags = ["--strict"] if strict else []
    result = runner.invoke(app, ["check", str(transcript), "--path", str(tmp_path), "--json", *flags])
    report = json.loads(result.stdout)
    assert result.exit_code == (1 if strict and unverifiable else 0)
    assert report["strict_failures"] == []
    assert "strict" not in report["headline"]
