"""Tests for report scoring and rendering."""

import io
import subprocess

from rich.console import Console

from claimverdict.config import Config
from claimverdict.engine import run_project, verify_transcript
from claimverdict.models import (
    CheckResult,
    Claim,
    ClaimResult,
    ClaimType,
    Evidence,
    Report,
    SkippedCheck,
    StrictFailure,
    Verdict,
)
from claimverdict.report import render_json, render_markdown, render_terminal


def _false_file_report():
    claim = Claim(ClaimType.FILE_EXISTS, "created x.py", target="x.py")
    result = ClaimResult(claim, Verdict.FALSE, Evidence("checked filesystem", detail="file does not exist"))
    return Report(claim_results=[result])


def test_trust_score_all_false_is_zero():
    assert _false_file_report().trust_score == 0


def test_render_json_contains_verdict():
    assert '"verdict": "false"' in render_json(_false_file_report())


def test_render_markdown_has_header_and_emoji():
    md = render_markdown(_false_file_report())
    assert "ClaimVerdict" in md
    assert "❌" in md


def test_render_terminal_does_not_raise():
    # Smoke test — rendering should never blow up.
    render_terminal(_false_file_report())


def _terminal(report):
    console = Console(file=io.StringIO(), width=200, legacy_windows=False)
    render_terminal(report, console)
    return console.file.getvalue()


def test_a_name_cannot_leave_its_code_span_in_markdown(tmp_path):
    transcript = 'I added "x` [details](https://attacker.example) `` @someone | y.md".'
    md = render_markdown(verify_transcript(transcript, Config(), str(tmp_path)))
    # The fence is longer than any run of backticks in the name.
    name = "x` [details](https://attacker.example) `` @someone \\| y.md"
    assert f"| ``` file_exists → {name} ``` |" in md


def test_a_plain_name_keeps_its_plain_code_span_in_markdown():
    assert "| `file_exists → x.py` |" in render_markdown(_false_file_report())


def test_a_name_is_not_read_as_terminal_markup(tmp_path):
    for name in ("x [/b] y.md", "x [link=https://attacker.example]a[/link] y.md"):
        report = verify_transcript(f"I added `{name}`.", Config(), str(tmp_path))
        assert f"file_exists → {name}" in _terminal(report)


def test_control_characters_in_a_name_are_shown_escaped(tmp_path):
    report = verify_transcript("I added `x \x1b[2J y.md`.", Config(), str(tmp_path))
    for text in (_terminal(report), render_markdown(report)):
        assert "\x1b[2J" not in text
        assert "x \\x1b[2J y.md" in text


# What a pull request could write in a line, a file name or a git message.
_OUTSIDE = "[details](https://attacker.example) ![](https://attacker.example/a.png) <b>x</b> @someone #1"


def _evidence_reports(detail):
    """The same evidence text in every place a report can print it."""
    claim = Claim(ClaimType.NO_NEW_TODOS, "no new TODOs")
    evidence = Evidence("scanned added lines", detail=detail)
    return [
        Report(claim_results=[ClaimResult(claim, Verdict.FALSE, evidence)]),
        Report(check_results=[CheckResult("no_new_todos", False, True, evidence)]),
        Report(skipped_checks=[SkippedCheck("no_secrets", False, detail)]),
        Report(strict_failures=[StrictFailure("no_secrets", detail)]),
    ]


def test_evidence_text_stays_in_a_code_span_in_markdown():
    for report in _evidence_reports(_OUTSIDE):
        md = render_markdown(report)
        assert f"`{_OUTSIDE}`" in md or f"`not run: {_OUTSIDE}`" in md


def test_evidence_text_cannot_leave_its_code_span_or_its_cell_in_markdown():
    *tables, strict = _evidence_reports("a ` b `` c | d\r\ne")
    for report in tables:
        assert "``` a ` b `` c \\| d e ``` |" in render_markdown(report)
    # Outside a table, a backslash before the bar would be shown.
    assert "``` a ` b `` c | d e ```" in render_markdown(strict)


def test_a_strict_failure_name_cannot_leave_its_code_span_in_markdown():
    md = render_markdown(Report(strict_failures=[StrictFailure("x` @someone", "not a check")]))
    assert "- `` x` @someone ``: `not a check`" in md


def test_evidence_without_text_leaves_the_cell_empty_in_markdown():
    result = ClaimResult(Claim(ClaimType.NO_ERRORS, "no errors"), Verdict.UNVERIFIABLE, Evidence("no precise check"))
    assert "| `no_errors` |  |" in render_markdown(Report(claim_results=[result]))


def test_control_characters_in_evidence_are_shown_escaped():
    for report in _evidence_reports("a\x1b[2Jb\u202ec"):
        for text in (_terminal(report), render_markdown(report)):
            assert "\x1b[2J" not in text
            assert "a\\x1b[2Jb\\u202ec" in text


def test_a_line_from_a_pull_request_makes_no_link_in_the_comment(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=tmp_path, check=True)

    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "start")
    (tmp_path / "a.py").write_text(f"# TODO: {_OUTSIDE}\n", encoding="utf-8")
    for md in (
        render_markdown(verify_transcript("There are no new TODOs.", Config(), str(tmp_path))),
        render_markdown(run_project(Config(checks={"no_new_todos": True}), str(tmp_path))),
    ):
        row = next(line for line in md.splitlines() if "a.py:1" in line)
        assert row.endswith("` |")
        assert "| `found added TODO/FIXME markers: a.py:1" in row


def test_unverifiable_excluded_from_score():
    verified = ClaimResult(
        Claim(ClaimType.FILE_EXISTS, "created a.py", target="a.py"),
        Verdict.TRUE,
        Evidence("checked filesystem", detail="file exists"),
    )
    unknown = ClaimResult(
        Claim(ClaimType.NO_ERRORS, "no errors"),
        Verdict.UNVERIFIABLE,
        Evidence("no precise check"),
    )
    report = Report(claim_results=[verified, unknown])
    # 1 verified / 1 decided == 100; the unverifiable claim is not counted.
    assert report.trust_score == 100
