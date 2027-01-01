"""Tests for the diff scanners (new TODOs, leaked secrets)."""

import io
import os
import subprocess
import sys

import pytest
from rich.console import Console
from typer.testing import CliRunner

from claimverdict.cli import app
from claimverdict.config import Config
from claimverdict.models import CheckResult, Claim, ClaimType, Evidence, Report, Verdict
from claimverdict.report import render_terminal
from claimverdict.scanners import collect_added_lines, find_new_todos, find_secrets
from claimverdict.verifiers import run_checks, verify_claim

# Obviously fake fixtures, shaped like the real thing, assembled at runtime so
# the literals never appear in this repo's own diffs. The AWS key is Amazon's
# own documentation example.
FAKE_AWS_KEY = "AKIA" + "IOSFODNN7EXAMPLE"
FAKE_GH_TOKEN = "ghp_" + "a1B2" * 9  # 36 chars after the prefix


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "user.email=t@t.t", "-c", "user.name=t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / "base.py").write_text("x = 1\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    return tmp_path


def test_not_a_repo_reports_error(tmp_path):
    scan = collect_added_lines(str(tmp_path))
    assert scan.error == "not a git repository"


def test_clean_tree_saw_no_changes(repo):
    scan = collect_added_lines(str(repo))
    assert scan.error is None
    assert scan.saw_changes is False
    assert scan.lines == []


def test_untracked_file_lines_are_added_lines(repo):
    (repo / "new.py").write_text("a = 1\n# TODO: finish this\n")
    scan = collect_added_lines(str(repo))
    assert scan.saw_changes is True
    findings = find_new_todos(scan)
    assert len(findings) == 1
    assert findings[0].startswith("new.py:2")
    assert "TODO" in findings[0]


def test_pending_modification_is_scanned(repo):
    (repo / "base.py").write_text("x = 1\ny = 2  # FIXME: wrong\n")
    scan = collect_added_lines(str(repo))
    findings = find_new_todos(scan)
    assert len(findings) == 1
    assert findings[0].startswith("base.py:2")


def test_diff_base_covers_committed_changes(repo):
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()
    (repo / "feature.py").write_text(f'token = "{FAKE_AWS_KEY}"\n')
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feature")

    # Without a base, the clean tree hides the committed secret.
    assert collect_added_lines(str(repo)).saw_changes is False
    # With a base, the committed lines are scanned.
    scan = collect_added_lines(str(repo), base=base_sha)
    findings = find_secrets(scan)
    assert len(findings) == 1
    assert "AWS access key ID" in findings[0]


def test_diff_base_falls_back_when_merge_base_missing(repo):
    # An orphan branch shares no history with main, so `main...HEAD` has no
    # merge-base (like a shallow CI clone) and the two-dot fallback must kick in.
    _git(repo, "checkout", "--orphan", "detached-history")
    _git(repo, "rm", "-rf", "--cached", ".")
    (repo / "base.py").unlink()
    (repo / "orphan.py").write_text("# TODO: orphan work\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "orphan")

    scan = collect_added_lines(str(repo), base="main")
    assert scan.error is None
    assert any("orphan.py" in f for f in find_new_todos(scan))


def test_secret_is_masked_in_findings(repo):
    (repo / "cfg.py").write_text(f'gh = "{FAKE_GH_TOKEN}"\n')
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert FAKE_GH_TOKEN not in findings[0]
    assert "GitHub token" in findings[0]


def test_placeholder_credentials_are_ignored(repo):
    (repo / "cfg.py").write_text('password = "your-password-here"\napi_key = "<API_KEY_PLACEHOLDER>"\n')
    assert find_secrets(collect_added_lines(str(repo))) == []


def test_hardcoded_credential_detected(repo):
    fake = "hunter2" * 3  # assembled so the literal never sits in this repo
    (repo / "cfg.py").write_text(f'db_password = "{fake}"\n')
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert "hardcoded credential" in findings[0]


# -- claim-level integration ------------------------------------------------


def test_no_secrets_claim_false_when_secret_added(repo):
    (repo / "cfg.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    claim = Claim(ClaimType.NO_SECRETS, "no secrets committed")
    result = verify_claim(claim, Config(), str(repo))
    assert result.verdict is Verdict.FALSE
    assert FAKE_AWS_KEY not in result.evidence.output  # masked


def test_no_new_todos_claim_true_when_diff_clean(repo):
    (repo / "ok.py").write_text("done = True\n")
    claim = Claim(ClaimType.NO_NEW_TODOS, "no TODOs left")
    assert verify_claim(claim, Config(), str(repo)).verdict is Verdict.TRUE


def test_scanner_claims_unverifiable_on_clean_tree(repo):
    claim = Claim(ClaimType.NO_SECRETS, "no secrets committed")
    assert verify_claim(claim, Config(), str(repo)).verdict is Verdict.UNVERIFIABLE


def test_scanner_claims_unverifiable_outside_git(tmp_path):
    claim = Claim(ClaimType.NO_NEW_TODOS, "no TODOs left")
    assert verify_claim(claim, Config(), str(tmp_path)).verdict is Verdict.UNVERIFIABLE


# -- `claimverdict run` integration ----------------------------------------------


def test_run_checks_includes_enabled_scanners(repo):
    (repo / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n# TODO: remove\n')
    cfg = Config(checks={"no_secrets": True, "no_new_todos": True}, required=["no_secrets"])
    results = {c.name: c for c in run_checks(cfg, str(repo))}
    assert results["no_secrets"].ok is False
    assert results["no_secrets"].required is True
    assert results["no_new_todos"].ok is False


def test_run_checks_scanners_pass_on_clean_tree(repo):
    cfg = Config(checks={"no_secrets": True, "no_new_todos": True})
    results = {c.name: c for c in run_checks(cfg, str(repo))}
    assert results["no_secrets"].ok is True
    assert results["no_new_todos"].ok is True


def test_run_checks_skips_scanners_outside_git(tmp_path):
    cfg = Config(checks={"no_secrets": True, "no_new_todos": True})
    assert run_checks(cfg, str(tmp_path)) == []


def test_run_checks_fails_scanners_when_diff_base_is_bad(repo):
    (repo / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    cfg = Config(
        checks={"no_secrets": True, "no_new_todos": True},
        required=["no_secrets"],
        diff_base="no-such-ref",
    )
    results = {c.name: c for c in run_checks(cfg, str(repo))}
    assert results["no_secrets"].ok is False
    assert results["no_secrets"].required is True
    assert "no-such-ref" in results["no_secrets"].evidence.detail
    assert results["no_new_todos"].ok is False
    assert results["no_new_todos"].required is False


def test_staged_secret_is_scanned_before_the_first_commit(tmp_path):
    # With no commits there is no HEAD to diff against; staged files are not
    # "untracked" either, so they must still be picked up.
    _git(tmp_path, "init", "-b", "main")
    (tmp_path / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    _git(tmp_path, "add", ".")
    scan = collect_added_lines(str(tmp_path))
    assert scan.error is None
    assert len(find_secrets(scan)) == 1


def test_failed_pending_diff_is_an_error(repo):
    # A corrupt index makes git unable to diff the working tree.
    (repo / ".git" / "index").write_bytes(b"not an index")
    scan = collect_added_lines(str(repo))
    assert scan.error is not None
    assert "git diff" in scan.error


# -- unusual file names -------------------------------------------------------

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot create this name")

UNUSUAL_NAMES = [
    "clé.py",
    "漢字 🔑.py",
    " leading space.py",
    "it's #1 & [id].py",
    pytest.param("trailing space.py ", marks=_POSIX_ONLY),
    pytest.param('say "hi".py', marks=_POSIX_ONLY),
    pytest.param("back\\slash.py", marks=_POSIX_ONLY),
    pytest.param("tab\there.py", marks=_POSIX_ONLY),
    pytest.param("new\nline.py", marks=_POSIX_ONLY),
    pytest.param("carriage\rreturn.py", marks=_POSIX_ONLY),
]


@pytest.mark.parametrize("name", UNUSUAL_NAMES)
def test_secret_in_untracked_file_with_unusual_name(repo, name):
    (repo / name).write_text(f'key = "{FAKE_AWS_KEY}"\n', encoding="utf-8")
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert findings[0].startswith(f"{name}:1 — AWS access key ID")


@pytest.mark.parametrize("name", UNUSUAL_NAMES)
def test_secret_in_diff_of_file_with_unusual_name(repo, name):
    (repo / name).write_text(f'key = "{FAKE_AWS_KEY}"\n', encoding="utf-8")
    _git(repo, "add", ".")
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert findings[0].startswith(f"{name}:1 — AWS access key ID")


@pytest.mark.parametrize(
    "setting", ["core.quotePath=false", "diff.noprefix=true", "diff.mnemonicPrefix=true"]
)
def test_diff_names_do_not_depend_on_git_config(repo, setting):
    _git(repo, "config", *setting.split("="))
    (repo / "b").mkdir()
    (repo / "b" / "clé.py").write_text(f'key = "{FAKE_AWS_KEY}"\n', encoding="utf-8")
    _git(repo, "add", ".")
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert findings[0].startswith("b/clé.py:1 — ")


@pytest.mark.skipif(sys.platform != "linux", reason="needs a file name that is not valid UTF-8")
def test_secret_in_untracked_file_with_non_utf8_name(repo):
    with open(os.fsencode(repo) + b"/bad\xff.py", "w") as handle:
        handle.write(f'key = "{FAKE_AWS_KEY}"\n')
    findings = find_secrets(collect_added_lines(str(repo)))
    assert len(findings) == 1
    assert findings[0].startswith("bad\\xff.py:1 — ")


def test_run_fails_on_secret_in_non_english_file_name(repo):
    (repo / "clé.py").write_text(f'key = "{FAKE_AWS_KEY}"\n', encoding="utf-8")
    result = CliRunner().invoke(app, ["run", "--path", str(repo), "--json"])
    assert result.exit_code == 1


@pytest.mark.parametrize("name", ["[id].py", "a[", pytest.param("[/x].py", marks=_POSIX_ONLY)])
def test_terminal_report_shows_bracketed_names_literally(name):
    detail = f"{name}:1"
    check = CheckResult(
        name="no_secrets",
        ok=False,
        required=True,
        evidence=Evidence(method="scanned added lines", detail=detail, output=detail),
    )
    console = Console(record=True, width=120, legacy_windows=False, file=io.StringIO())
    render_terminal(Report(check_results=[check]), console=console, show_output=True)
    assert console.export_text().count(detail) == 2


# -- diffs that are misread or hidden ------------------------------------------


def _write(repo, name, *lines):
    (repo / name).write_bytes("".join(f"{line}\n" for line in lines).encode("utf-8"))


def _stage_or_commit(repo, committed):
    """Stage everything; when ``committed``, also commit and return the base ref."""
    _git(repo, "add", ".")
    if not committed:
        return None
    _git(repo, "commit", "-m", "change")
    return "HEAD~1"


def _assert_leak_at(repo, base, location):
    findings = find_secrets(collect_added_lines(str(repo), base=base))
    assert len(findings) == 1
    assert findings[0].startswith(f"{location} — AWS access key ID")
    args = ["run", "--path", str(repo), "--json"]
    if base:
        args += ["--diff-base", base]
    assert CliRunner().invoke(app, args).exit_code == 1


STAGED_OR_COMMITTED = pytest.mark.parametrize("committed", [False, True], ids=["staged", "base"])


@STAGED_OR_COMMITTED
@pytest.mark.parametrize("prefix", ["++", "++ ", "++ b/other.py ", "++ /dev/null "])
def test_secret_on_line_that_looks_like_a_diff_header(repo, committed, prefix):
    _write(repo, "leak.py", "a = 1", f"{prefix}{FAKE_AWS_KEY}")
    _assert_leak_at(repo, _stage_or_commit(repo, committed), "leak.py:2")


@STAGED_OR_COMMITTED
@pytest.mark.parametrize("header", ["++ b/other.py", "++ /dev/null", "@@ -1 +90 @@"])
def test_header_lookalike_does_not_move_later_findings(repo, committed, header):
    _write(repo, "leak.py", "a = 1", header, f"key = '{FAKE_AWS_KEY}'")
    _assert_leak_at(repo, _stage_or_commit(repo, committed), "leak.py:3")


@STAGED_OR_COMMITTED
@pytest.mark.parametrize(
    "char",
    ["\r", "\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"],
    ids=lambda char: f"U+{ord(char):04X}",
)
def test_secret_after_a_line_break_lookalike(repo, committed, char):
    _write(repo, "leak.py", "a = 1", f"# note{char}{FAKE_AWS_KEY}", "b = 2")
    _assert_leak_at(repo, _stage_or_commit(repo, committed), "leak.py:2")


@STAGED_OR_COMMITTED
@pytest.mark.parametrize(
    "attributes, config",
    [
        (None, ("diff.external", "echo")),
        ("*.py diff=hide", ("diff.hide.textconv", "echo")),
        ("*.py -diff", None),
        ("*.py binary", None),
    ],
    ids=["external", "textconv", "no-diff-attribute", "binary-attribute"],
)
def test_secret_is_found_when_git_would_hide_it(repo, committed, attributes, config):
    if attributes:
        _write(repo, ".gitattributes", attributes)
    if config:
        _git(repo, "config", *config)
    _write(repo, "leak.py", "a = 1", f"key = '{FAKE_AWS_KEY}'")
    _assert_leak_at(repo, _stage_or_commit(repo, committed), "leak.py:2")


@STAGED_OR_COMMITTED
def test_line_number_in_modified_file_with_blank_lines(repo, committed):
    _git(repo, "config", "diff.suppressBlankEmpty", "true")
    _write(repo, "mod.py", "a = 1", "", "b = 2", "", "c = 3")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "mod")
    _write(repo, "mod.py", "a = 0", "", "b = 2", "", "c = 3", f"# {FAKE_AWS_KEY}")
    _assert_leak_at(repo, _stage_or_commit(repo, committed), "mod.py:6")


@STAGED_OR_COMMITTED
@pytest.mark.parametrize("attributes", [None, "*.bin -diff"], ids=["plain", "no-diff-attribute"])
def test_binary_files_raise_no_alarm(repo, committed, attributes):
    if attributes:
        _write(repo, ".gitattributes", attributes)
    (repo / "blob.bin").write_bytes(b"\0\1\2\n" + FAKE_AWS_KEY.encode() + b"\n")
    base = _stage_or_commit(repo, committed)
    assert find_secrets(collect_added_lines(str(repo), base=base)) == []


@STAGED_OR_COMMITTED
def test_modified_binary_file_raises_no_alarm(repo, committed):
    # The NUL byte is on a line the change does not touch.
    unchanged = b"\0\n" + b"filler\n" * 20
    (repo / "blob.bin").write_bytes(unchanged)
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "blob")
    (repo / "blob.bin").write_bytes(unchanged + FAKE_AWS_KEY.encode() + b"\n")
    base = _stage_or_commit(repo, committed)
    assert find_secrets(collect_added_lines(str(repo), base=base)) == []


def test_windows_line_endings_are_not_part_of_the_line(repo):
    (repo / "crlf.py").write_bytes(b"a = 1\r\nb = 2\r\n")
    _git(repo, "-c", "core.autocrlf=false", "add", "crlf.py")
    scan = collect_added_lines(str(repo))
    lines = [(added.line, added.text) for added in scan.lines if added.path == "crlf.py"]
    assert lines == [(1, "a = 1"), (2, "b = 2")]


def test_run_checks_respects_disabled_scanners(repo):
    (repo / "leak.py").write_text(f'key = "{FAKE_AWS_KEY}"\n')
    cfg = Config(checks={"no_secrets": False, "no_new_todos": False})
    assert run_checks(cfg, str(repo)) == []
