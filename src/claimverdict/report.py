"""Render a :class:`Report` as a terminal view, JSON, or Markdown."""

from __future__ import annotations

import json
import re

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from claimverdict.models import Report, Verdict, printable

# verdict -> (icon, rich style, label, markdown emoji)
_VERDICT = {
    Verdict.TRUE: ("✔", "green", "true", "✅"),
    Verdict.FALSE: ("✘", "bold red", "FALSE", "❌"),
    Verdict.UNVERIFIABLE: ("?", "yellow", "unverifiable", "⚠️"),
}


def _score_style(report: Report) -> str:
    if report.lies or report.strict_failures:
        return "bold red"
    score = report.trust_score
    if score is None:
        return "dim"
    if score >= 90:
        return "yellow" if report.skipped_checks else "bold green"
    if score >= 60:
        return "yellow"
    return "bold red"


def _score_text(report: Report) -> str:
    score = report.trust_score
    return "n/a" if score is None else f"{score}/100"


def _shown(text: str) -> str:
    """Evidence can quote a file name, a line or a git message from the checked project."""
    lines = text.replace("\r\n", "\n").replace("\t", " ").split("\n")
    return "\n".join(printable(line) for line in lines)


def render_terminal(report: Report, console: Console | None = None, show_output: bool = False) -> None:
    """Pretty-print the report to the terminal."""
    # legacy_windows=False avoids the win32 console path, which chokes on
    # non-cp1252 glyphs when output is redirected.
    console = console or Console(legacy_windows=False)
    style = _score_style(report)

    header = Text()
    header.append("CLAIMVERDICT", style="bold white")
    header.append("  ·  ")
    header.append(report.headline, style=style)
    header.append("  ·  trust ")
    header.append(_score_text(report), style=style)
    console.print(Panel(header, border_style=style, expand=False))

    if report.claim_results:
        table = Table(title="Claims vs. reality", title_justify="left", header_style="bold", expand=True)
        table.add_column("Verdict", no_wrap=True)
        table.add_column("Claim", overflow="fold")
        table.add_column("Evidence", overflow="fold")
        for result in report.claim_results:
            icon, st, label, _ = _VERDICT[result.verdict]
            # Text() so brackets in a claimed name are not read as Rich markup.
            claim = Text(result.claim.label())
            table.add_row(Text(f"{icon} {label}", style=st), claim, Text(_shown(result.evidence.detail)))
        console.print(table)

    if report.check_results or report.skipped_checks:
        table = Table(title="Ground-truth checks", title_justify="left", header_style="bold", expand=True)
        table.add_column("Result", no_wrap=True)
        table.add_column("Check", no_wrap=True)
        table.add_column("Evidence", overflow="fold")
        for check in report.check_results:
            if check.ok:
                result_cell = Text("✔ pass", style="green")
            else:
                result_cell = Text("✘ fail", style="bold red")
            name = check.name + ("  (required)" if check.required else "")
            # Text() so a file name like "[id].py" is not read as Rich markup.
            table.add_row(result_cell, name, Text(_shown(check.evidence.detail)))
        for skip in report.skipped_checks:
            name = skip.name + ("  (required)" if skip.required else "")
            table.add_row(Text("– skipped", style="yellow"), name, Text(f"not run: {_shown(skip.reason)}"))
        console.print(table)

    if report.strict_failures:
        console.print(Text("--strict failures:", style="bold red"))
        for failure in report.strict_failures:
            prefix = f"{_shown(failure.name)}: " if failure.name else ""
            console.print(Text(f"  • {prefix}{_shown(failure.reason)}"))

    # Optionally surface captured output for anything that went wrong.
    if show_output:
        flagged = [r for r in report.claim_results if r.verdict is Verdict.FALSE and r.evidence.output]
        flagged += [c for c in report.check_results if not c.ok and c.evidence.output]  # type: ignore[arg-type]
        for item in flagged:
            body = Text(item.evidence.output)
            console.print(Panel(body, title=item.evidence.method, border_style="red", expand=False))

    summary = (
        f"{len(report.verified)} verified · {len(report.lies)} false · "
        f"{len(report.unverifiable)} unverifiable"
    )
    console.print(Text(summary, style="dim"))


def render_json(report: Report) -> str:
    return json.dumps(report.to_dict(), indent=2)


def _md_code(text: str) -> str:
    """``text`` as a code span that backticks inside it cannot close.

    In plain Markdown, text from a pull request could add links, images and
    mentions to the comment.
    """
    text = _shown(text).replace("\n", " ")
    if not text.strip():
        return ""
    runs = re.findall(r"`+", text)
    if not runs:
        return f"`{text}`"
    fence = "`" * (len(max(runs, key=len)) + 1)
    return f"{fence} {text} {fence}"


def _md_cell(text: str) -> str:
    """A code span for a table, where a bare ``|`` would end the cell."""
    return _md_code(text).replace("|", "\\|")


def render_markdown(report: Report) -> str:
    """Render a compact Markdown summary, suitable for a PR comment."""
    lines: list[str] = []
    score = report.trust_score
    clean = (score or 0) >= 90 and not report.skipped_checks
    badge = "❌" if report.lies or report.strict_failures else ("✅" if clean else "⚠️")
    lines.append(f"### {badge} ClaimVerdict — {report.headline}  ·  trust **{_score_text(report)}**")
    lines.append("")

    if report.claim_results:
        lines.append("| Verdict | Claim | Evidence |")
        lines.append("| --- | --- | --- |")
        for result in report.claim_results:
            _, _, label, emoji = _VERDICT[result.verdict]
            lines.append(
                f"| {emoji} {label} | {_md_cell(result.claim.label())} | {_md_cell(result.evidence.detail)} |"
            )
        lines.append("")

    if report.check_results or report.skipped_checks:
        lines.append("| Result | Check | Evidence |")
        lines.append("| --- | --- | --- |")
        for check in report.check_results:
            emoji = "✅" if check.ok else "❌"
            name = check.name + (" (required)" if check.required else "")
            lines.append(f"| {emoji} | `{name}` | {_md_cell(check.evidence.detail)} |")
        for skip in report.skipped_checks:
            name = skip.name + (" (required)" if skip.required else "")
            lines.append(f"| ⚠️ skipped | `{name}` | not run: {_md_cell(skip.reason)} |")
        lines.append("")

    if report.strict_failures:
        lines.append("**--strict failures:**")
        lines.append("")
        for failure in report.strict_failures:
            prefix = f"{_md_code(failure.name)}: " if failure.name else ""
            lines.append(f"- {prefix}{_md_code(failure.reason)}")
        lines.append("")

    lines.append(
        f"_{len(report.verified)} verified · {len(report.lies)} false · "
        f"{len(report.unverifiable)} unverifiable_"
    )
    return "\n".join(lines)
