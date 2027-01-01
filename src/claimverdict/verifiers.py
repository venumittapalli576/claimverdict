"""Establish ground truth: actually run the checks and inspect the filesystem.

Nothing here trusts the agent's words. A claim of "tests pass" is verified by
*running the tests*; a claim of "created foo.py" is verified by *looking for
foo.py*. Each verifier returns a :class:`Verdict` plus the :class:`Evidence`
that produced it, so every conclusion is auditable.
"""

from __future__ import annotations

import os
import stat
import subprocess
from functools import lru_cache
from pathlib import Path

from claimverdict.claims import is_safe_to_look_up
from claimverdict.config import Config
from claimverdict.models import (
    CheckResult,
    Claim,
    ClaimResult,
    ClaimType,
    Evidence,
    SkippedCheck,
    Verdict,
)
from claimverdict.scanners import (
    DiffScan,
    _git,
    _git_paths,
    _has_git_entry,
    collect_added_lines,
    find_new_todos,
    find_secrets,
)

_MAX_OUTPUT = 2000  # characters of command output kept as evidence


def _trim(text: str) -> str:
    text = (text or "").strip()
    if len(text) <= _MAX_OUTPUT:
        return text
    return "…(trimmed)…\n" + text[-_MAX_OUTPUT:]


def run_command(command: str, cwd: str, timeout: int) -> tuple[int | None, str]:
    """Run ``command`` in a shell and return ``(exit_code, output)``.

    ``exit_code`` is ``None`` when the command timed out (i.e. we could not
    determine an outcome).
    """
    try:
        proc = subprocess.run(
            command,
            cwd=cwd,
            shell=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
        return proc.returncode, _trim(proc.stdout)
    except subprocess.TimeoutExpired:
        return None, f"timed out after {timeout}s"


@lru_cache(maxsize=64)
def _is_git_repo(cwd: str) -> bool:
    code, _ = _git(["rev-parse", "--is-inside-work-tree"], cwd, timeout=15)
    return code == 0


def _git_shows_change(target: str, cwd: str) -> bool | None:
    """True/False if git can decide whether ``target`` has pending changes.

    Returns ``None`` when git cannot help (not a repo). A return of ``False``
    means git sees no working-tree change for the file (it may still exist).
    """
    if not _is_git_repo(cwd):
        return None
    code, out = _git(["status", "--porcelain", "--", target], cwd, timeout=30)
    if code != 0:
        return None
    return bool(out.strip())


def _verify_command_slot(claim: Claim, slot: str, config: Config, cwd: str) -> ClaimResult:
    command = config.command_for(slot)
    if not command:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method=f"no `{slot}` command configured", detail=f"set commands.{slot} in .claimverdict.yaml"),
        )
    code, out = run_command(command, cwd, config.timeout)
    if code is None:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method=f"ran `{command}`", exit_code=None, detail="command timed out", output=out),
        )
    verdict = Verdict.TRUE if code == 0 else Verdict.FALSE
    detail = "passed" if code == 0 else f"exited {code}"
    return ClaimResult(claim, verdict, Evidence(method=f"ran `{command}`", exit_code=code, detail=detail, output=out))


def _verify_file_exists(claim: Claim, cwd: str) -> ClaimResult:
    target = claim.target or ""
    exists = (Path(cwd) / target).exists()
    return ClaimResult(
        claim,
        Verdict.TRUE if exists else Verdict.FALSE,
        Evidence(
            method="checked filesystem",
            detail="file exists" if exists else "file does not exist",
        ),
    )


def _is_folder_link(path: str) -> bool:
    """Whether ``path`` is a symbolic link or a Windows junction."""
    info = os.lstat(path)
    junction = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
    return stat.S_ISLNK(info.st_mode) or (junction is not None and getattr(info, "st_reparse_tag", 0) == junction)


def _is_file_below(root: str, path: str) -> bool:
    """Whether ``path`` is a file under ``root`` that is reached through no linked folder."""
    folder = root
    try:
        for part in path.split("/")[:-1]:
            folder = os.path.join(folder, part)
            if _is_folder_link(folder):
                return False
        return stat.S_ISREG(os.stat(os.path.join(root, path)).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False  # listed by git but deleted since


def _search_with_git(name: str, cwd: str) -> list[str]:
    """Files called ``name`` among those git knows and the new ones it does not ignore.

    Raises ``OSError`` when the listing fails or may be incomplete.
    """
    found: set[str] = set()
    warnings = ""
    prefixes = [""]  # the checked folder, then each repository inside it
    while prefixes:
        prefix = prefixes.pop()
        args = ["ls-files", "-z", "--cached", "--others", "--exclude-standard"]
        code, paths, err = _git_paths(args, os.path.join(cwd, prefix), timeout=30)
        if code != 0:
            raise OSError("git could not list the files")
        warnings += err.strip()
        for listed in set(paths):
            path = prefix + listed.rstrip("/")
            if path.rsplit("/", 1)[-1] == name and _is_file_below(cwd, path):
                found.add(path)
            # git names a submodule or nested repository, but not the files in it.
            full = os.path.join(cwd, path)
            if os.path.isdir(full) and not _is_folder_link(full) and os.path.lexists(os.path.join(full, ".git")):
                prefixes.append(f"{path}/")
    if warnings and not found:
        raise OSError("git warned while listing the files")
    return sorted(found)


def _raise(error: OSError) -> None:
    raise error


def _search_folders(name: str, cwd: str) -> list[str]:
    """Files called ``name`` in any folder below ``cwd``, for a folder without git."""
    found: list[str] = []
    for folder, subfolders, files in os.walk(cwd, onerror=_raise):
        subfolders[:] = [
            sub
            for sub in subfolders
            if not sub.startswith(".")
            and sub not in ("node_modules", "__pycache__")
            and not _is_folder_link(os.path.join(folder, sub))
        ]
        if name in files:
            path = Path(folder, name).relative_to(cwd).as_posix()
            if _is_file_below(cwd, path):
                found.append(path)
    return sorted(found)


def _find_by_name(name: str, cwd: str) -> list[str]:
    """Paths below ``cwd`` of the files called exactly ``name``.

    Raises ``OSError`` when the search cannot be finished.
    """
    code, _ = _git(["rev-parse", "--is-inside-work-tree"], cwd, timeout=15)
    if code == 0:
        return _search_with_git(name, cwd)
    # A repository git cannot read: walking it would count the files git ignores.
    if "GIT_DIR" in os.environ or _has_git_entry(cwd):
        raise OSError("git could not be used")
    return _search_folders(name, cwd)


def _verify_missing_modified(claim: Claim, cwd: str) -> ClaimResult:
    target = claim.target or ""
    if target and "/" not in target and "\\" not in target:
        try:
            found = _find_by_name(target, cwd)
        except OSError as exc:
            return ClaimResult(
                claim,
                Verdict.UNVERIFIABLE,
                Evidence(method="searched for the file name", detail=f"could not search the folders below: {exc}"),
            )
        if found:
            # A name that is not UTF-8 is shown escaped so the report can be printed.
            places = ", ".join(os.fsencode(path).decode("utf-8", errors="backslashreplace") for path in found[:3])
            if len(found) > 3:
                places += f" and {len(found) - 3} more"
            return ClaimResult(
                claim,
                Verdict.UNVERIFIABLE,
                Evidence(
                    method="searched for the file name",
                    detail=f"name given without its folder; found {places}",
                ),
            )
    return ClaimResult(
        claim,
        Verdict.FALSE,
        Evidence(method="checked filesystem", detail="file does not exist, so it cannot have been modified"),
    )


def _verify_file_modified(claim: Claim, cwd: str) -> ClaimResult:
    target = claim.target or ""
    exists = (Path(cwd) / target).exists()
    if not exists:
        return _verify_missing_modified(claim, cwd)
    changed =_git_shows_change(target, cwd)
    if changed is True:
        return ClaimResult(
            claim,
            Verdict.TRUE,
            Evidence(method="checked `git status`", detail="file has pending changes"),
        )
    if changed is False:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(
                method="checked `git status`",
                detail="no pending changes (already committed, or not modified) — run before committing to confirm",
            ),
        )
    # Not a git repo: existence is all we can prove.
    return ClaimResult(
        claim,
        Verdict.UNVERIFIABLE,
        Evidence(method="checked filesystem", detail="file exists, but no VCS available to confirm a modification"),
    )


def _verify_command_succeeds(claim: Claim, config: Config, cwd: str) -> ClaimResult:
    command = claim.target
    if not command:
        return ClaimResult(claim, Verdict.UNVERIFIABLE, Evidence(method="no command captured"))
    code, out = run_command(command, cwd, config.timeout)
    if code is None:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method=f"ran `{command}`", detail="timed out", output=out),
        )
    verdict = Verdict.TRUE if code == 0 else Verdict.FALSE
    return ClaimResult(
        claim,
        verdict,
        Evidence(
            method=f"ran `{command}`",
            exit_code=code,
            detail="passed" if code == 0 else f"exited {code}",
            output=out,
        ),
    )


_SLOT_FOR_CLAIM = {
    ClaimType.TESTS_PASS: "tests",
    ClaimType.BUILD_PASSES: "build",
    ClaimType.LINT_PASSES: "lint",
    ClaimType.TYPECHECK_PASSES: "typecheck",
}

# Built-in diff scanners shared by claims and `claimverdict run` checks:
# name -> (finder, what a finding means, what a clean scan means)
_SCANNERS = {
    "no_new_todos": (find_new_todos, "added TODO/FIXME markers", "no new TODO/FIXME markers in added lines"),
    "no_secrets": (find_secrets, "secret-shaped values in added lines", "no secrets detected in added lines"),
}

_SCANNER_FOR_CLAIM = {
    ClaimType.NO_NEW_TODOS: "no_new_todos",
    ClaimType.NO_SECRETS: "no_secrets",
}


def _verify_scanner_claim(claim: Claim, scanner: str, config: Config, cwd: str) -> ClaimResult:
    find, found_means, clean_means = _SCANNERS[scanner]
    scan = collect_added_lines(cwd, config.diff_base, config.timeout)
    if scan.error:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method="scanned git diff", detail=scan.error),
        )
    if not scan.saw_changes:
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(
                method="scanned git diff",
                detail="working tree clean (changes may already be committed) — "
                "run before committing, or pass --diff-base",
            ),
        )
    findings = find(scan)
    if findings:
        return ClaimResult(
            claim,
            Verdict.FALSE,
            Evidence(
                method="scanned added lines",
                detail=f"found {found_means}: {findings[0]}",
                output="\n".join(findings),
            ),
        )
    return ClaimResult(
        claim,
        Verdict.TRUE,
        Evidence(method="scanned added lines", detail=clean_means),
    )


def verify_claim(claim: Claim, config: Config, cwd: str) -> ClaimResult:
    """Independently verify a single :class:`Claim`."""
    if claim.type in _SLOT_FOR_CLAIM:
        return _verify_command_slot(claim, _SLOT_FOR_CLAIM[claim.type], config, cwd)
    if claim.maybe_command and not is_safe_to_look_up(claim.target or ""):
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method="read the name only", detail="not looked up: the name may point outside the project"),
        )
    if claim.maybe_command and not os.path.exists(os.path.join(cwd, claim.target or "")):
        return ClaimResult(
            claim,
            Verdict.UNVERIFIABLE,
            Evidence(method="checked filesystem", detail="no file has this name, and it may be a command"),
        )
    if claim.type is ClaimType.FILE_EXISTS:
        return _verify_file_exists(claim, cwd)
    if claim.type is ClaimType.FILE_MODIFIED:
        return _verify_file_modified(claim, cwd)
    if claim.type is ClaimType.COMMAND_SUCCEEDS:
        return _verify_command_succeeds(claim, config, cwd)
    if claim.type in _SCANNER_FOR_CLAIM:
        return _verify_scanner_claim(claim, _SCANNER_FOR_CLAIM[claim.type], config, cwd)
    # NO_ERRORS and UNKNOWN are too vague to check without guessing.
    return ClaimResult(
        claim,
        Verdict.UNVERIFIABLE,
        Evidence(method="no precise check", detail="claim is too vague to verify without guessing"),
    )


def run_checks(config: Config, cwd: str, skipped: list[SkippedCheck] | None = None) -> list[CheckResult]:
    """Run every configured command and built-in scanner, reporting each outcome.

    Enabled checks that had nothing to run on are added to ``skipped``.
    """
    results: list[CheckResult] = []
    for slot in ("tests", "build", "lint", "typecheck"):
        command = config.command_for(slot)
        if not command:
            continue
        code, out = run_command(command, cwd, config.timeout)
        ok = code == 0
        if code is None:
            detail = "timed out"
        elif ok:
            detail = "passed"
        else:
            detail = f"exited {code}"
        results.append(
            CheckResult(
                name=slot,
                ok=ok,
                required=slot in config.required,
                evidence=Evidence(method=f"ran `{command}`", exit_code=code, detail=detail, output=out),
                completed=code is not None,
            )
        )
    results.extend(_run_scanner_checks(config, cwd, skipped))
    return results


def _run_scanner_checks(config: Config, cwd: str, skipped: list[SkippedCheck] | None) -> list[CheckResult]:
    enabled = [name for name in _SCANNERS if config.checks.get(name)]
    if not enabled:
        return []
    scan: DiffScan = collect_added_lines(cwd, config.diff_base, config.timeout)
    if scan.not_a_repo:
        # Nothing to diff here, so no verdict to invent — but say it was skipped.
        if skipped is not None:
            skipped.extend(SkippedCheck(name, name in config.required, scan.error or "") for name in enabled)
        return []
    results: list[CheckResult] = []
    for name in enabled:
        find, found_means, clean_means = _SCANNERS[name]
        if scan.error:
            # The scan was asked for and did not run: that must never look like a pass.
            evidence = Evidence(method="scanned git diff", detail=f"could not scan: {scan.error}")
            required = name in config.required
            results.append(CheckResult(name=name, ok=False, required=required, evidence=evidence, completed=False))
            continue
        if not scan.saw_changes:
            evidence = Evidence(method="scanned git diff", detail="working tree clean — nothing new to scan")
            results.append(CheckResult(name=name, ok=True, required=name in config.required, evidence=evidence))
            continue
        findings = find(scan)
        ok = not findings
        evidence = Evidence(
            method="scanned added lines",
            detail=clean_means if ok else f"found {found_means}: {findings[0]}",
            output="" if ok else "\n".join(findings),
        )
        results.append(CheckResult(name=name, ok=ok, required=name in config.required, evidence=evidence))
    return results
