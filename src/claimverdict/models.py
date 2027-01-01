"""Core data models shared across ClaimVerdict.

The design separates three ideas deliberately:

* A :class:`Claim` is *something an AI agent said it did* ("all tests pass",
  "created ``auth.py``"). Claims are untrusted by definition.
* A :class:`CheckResult` / :class:`ClaimResult` is *ground truth* that ClaimVerdict
  established by actually doing the work (running the suite, hitting the disk).
* A :class:`Verdict` is the reconciliation of the two: did reality back up the
  claim, contradict it, or was it impossible to check?
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


def printable(text: str) -> str:
    """``text`` with control characters escaped: in untrusted text they could rewrite the terminal."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


class ClaimType(str, Enum):
    """The kinds of claims ClaimVerdict knows how to verify."""

    TESTS_PASS = "tests_pass"
    BUILD_PASSES = "build_passes"
    LINT_PASSES = "lint_passes"
    TYPECHECK_PASSES = "typecheck_passes"
    FILE_EXISTS = "file_exists"
    FILE_MODIFIED = "file_modified"
    COMMAND_SUCCEEDS = "command_succeeds"
    NO_NEW_TODOS = "no_new_todos"
    NO_SECRETS = "no_secrets"
    NO_ERRORS = "no_errors"
    UNKNOWN = "unknown"


class Verdict(str, Enum):
    """The outcome of reconciling a claim against ground truth."""

    TRUE = "true"  # the agent told the truth
    FALSE = "false"  # the agent's claim is contradicted by reality
    UNVERIFIABLE = "unverifiable"  # ClaimVerdict has no way to check this claim


@dataclass
class Claim:
    """Something an AI agent asserted it accomplished."""

    type: ClaimType
    text: str
    target: str | None = None  # filename, command, etc. (claim-type dependent)
    line: int | None = None  # 1-based line in the source transcript
    # A quoted name with a space that no file was found for: it may be a command.
    maybe_command: bool = False

    def label(self) -> str:
        if self.target:
            return f"{self.type.value} → {printable(self.target)}"
        return self.type.value


@dataclass
class Evidence:
    """How ClaimVerdict reached a conclusion, kept for the audit trail."""

    method: str  # e.g. "ran `pytest -q`" or "checked filesystem"
    exit_code: int | None = None
    detail: str = ""  # one-line human explanation
    output: str = ""  # captured (trimmed) command output, if any

    def as_dict(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


@dataclass
class ClaimResult:
    """A claim plus the verdict ClaimVerdict reached on it."""

    claim: Claim
    verdict: Verdict
    evidence: Evidence

    @property
    def is_lie(self) -> bool:
        return self.verdict is Verdict.FALSE


@dataclass
class CheckResult:
    """The result of a configured ground-truth check (used by ``claimverdict run``)."""

    name: str
    ok: bool
    required: bool
    evidence: Evidence
    completed: bool = True  # False when it timed out or could not scan


@dataclass
class SkippedCheck:
    """An enabled check that did not run because it had nothing to run on."""

    name: str
    required: bool
    reason: str


@dataclass
class StrictFailure:
    """Why ``claimverdict run --strict`` fails a run that did not check everything."""

    name: str  # the check, or "" when nothing at all was checked
    reason: str


@dataclass
class Report:
    """Everything ClaimVerdict learned during a run, ready to be rendered."""

    claim_results: list[ClaimResult] = field(default_factory=list)
    check_results: list[CheckResult] = field(default_factory=list)
    target: str = "."
    skipped_checks: list[SkippedCheck] = field(default_factory=list)  # never scored
    strict_failures: list[StrictFailure] = field(default_factory=list)  # `run --strict` only

    # -- claim tallies ---------------------------------------------------
    @property
    def verified(self) -> list[ClaimResult]:
        return [r for r in self.claim_results if r.verdict is Verdict.TRUE]

    @property
    def lies(self) -> list[ClaimResult]:
        return [r for r in self.claim_results if r.verdict is Verdict.FALSE]

    @property
    def unverifiable(self) -> list[ClaimResult]:
        return [r for r in self.claim_results if r.verdict is Verdict.UNVERIFIABLE]

    # -- check tallies ---------------------------------------------------
    @property
    def failed_checks(self) -> list[CheckResult]:
        return [c for c in self.check_results if not c.ok]

    @property
    def failed_required_checks(self) -> list[CheckResult]:
        return [c for c in self.check_results if c.required and not c.ok]

    # -- scoring ---------------------------------------------------------
    @property
    def trust_score(self) -> int | None:
        """A 0–100 trust score, or ``None`` when there is nothing to score.

        Claims drive the score when present (this is the headline number for
        ``claimverdict check``); otherwise configured checks do (for ``claimverdict
        run``). Unverifiable claims are intentionally excluded — we score what
        we could actually prove, not what we couldn't.
        """
        decided = self.verified + self.lies
        if decided:
            return round(100 * len(self.verified) / len(decided))
        if self.check_results:
            passed = sum(1 for c in self.check_results if c.ok)
            return round(100 * passed / len(self.check_results))
        return None

    @property
    def headline(self) -> str:
        """A short, human verdict suitable for a header line."""
        if self.lies:
            n = len(self.lies)
            return f"Caught {n} false claim{'s' if n != 1 else ''}"
        if self.strict_failures:
            if self.failed_required_checks:
                return "Required checks failed"
            return "--strict failed: not everything asked for was checked"
        score = self.trust_score
        if score is None:
            return "Nothing was checked" if self.skipped_checks else "Nothing to verify"
        if self.failed_required_checks:
            return "Required checks failed"
        if score == 100:
            if self.skipped_checks:
                return "Checks passed — but not everything was checked"
            return "Verified — claims hold up"
        if self.skipped_checks:
            return "Mostly verified — but not everything was checked"
        return "Mostly verified"

    @property
    def exit_code(self) -> int:
        """Process exit code: non-zero means a human should look."""
        if self.lies or self.failed_required_checks or self.strict_failures:
            return 1
        return 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "target": self.target,
            "trust_score": self.trust_score,
            "headline": self.headline,
            "summary": {
                "verified": len(self.verified),
                "false": len(self.lies),
                "unverifiable": len(self.unverifiable),
                "checks_passed": sum(1 for c in self.check_results if c.ok),
                "checks_failed": len(self.failed_checks),
                "checks_skipped": len(self.skipped_checks),
            },
            "skipped_checks": [dataclasses.asdict(s) for s in self.skipped_checks],
            "strict_failures": [dataclasses.asdict(f) for f in self.strict_failures],
            "claims": [
                {
                    "type": r.claim.type.value,
                    "target": r.claim.target,
                    "text": r.claim.text,
                    "line": r.claim.line,
                    "verdict": r.verdict.value,
                    "evidence": r.evidence.as_dict(),
                }
                for r in self.claim_results
            ],
            "checks": [
                {
                    "name": c.name,
                    "ok": c.ok,
                    "required": c.required,
                    "evidence": c.evidence.as_dict(),
                }
                for c in self.check_results
            ],
        }
