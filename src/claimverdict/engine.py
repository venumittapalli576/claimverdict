"""Orchestration: turn input + config into a :class:`Report`."""

from __future__ import annotations

from claimverdict.claims import extract_claims
from claimverdict.config import Config
from claimverdict.models import CheckResult, Report, SkippedCheck, StrictFailure
from claimverdict.verifiers import run_checks, verify_claim


def verify_transcript(text: str, config: Config, cwd: str = ".") -> Report:
    """Extract claims from an agent transcript and verify each against reality."""
    results = [verify_claim(claim, config, cwd) for claim in extract_claims(text, cwd)]
    return Report(claim_results=results, target=cwd)


def run_project(config: Config, cwd: str = ".", strict: bool = False) -> Report:
    """Run all configured ground-truth checks for a project.

    With ``strict``, the report also lists why the run did not check everything.
    """
    skipped: list[SkippedCheck] = []
    results = run_checks(config, cwd, skipped)
    failures = _strict_failures(config, results, skipped) if strict else []
    return Report(check_results=results, skipped_checks=skipped, target=cwd, strict_failures=failures)


def _strict_failures(config: Config, results: list[CheckResult], skipped: list[SkippedCheck]) -> list[StrictFailure]:
    """What was asked for and did not happen. A required check that ran or tried
    to run and did not pass is left out: it fails the run without ``--strict``."""
    failures = [
        StrictFailure(name, "listed under required, but it is not a configured command or a scanner")
        for name in config.unmet_required
    ]
    failures += [StrictFailure(c.name, c.evidence.detail) for c in results if not c.completed and not c.required]
    failures += [StrictFailure(s.name, f"skipped: {s.reason}") for s in skipped]
    if not results and not skipped:
        failures.append(StrictFailure("", "nothing was checked: no command and no scanner ran"))
    return failures
