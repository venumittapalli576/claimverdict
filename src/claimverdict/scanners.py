"""Scan what an agent *added* — newly introduced TODOs and leaked secrets.

These scanners look only at added lines (the git diff plus untracked files),
never the whole tree: the question they answer is "did the agent's changes
introduce this?", not "does the project contain it somewhere?". Secrets are
reported by kind and location with the matched value masked, so the report
itself never re-leaks a credential.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from claimverdict.gitpath import GIT_NOT_FOUND, find_git

_MAX_UNTRACKED_BYTES = 512 * 1024  # ignore huge untracked files (vendored blobs etc.)
_BINARY_PROBE_BYTES = 8000  # as git does: a NUL this early means the file is binary
_WHOLE_FILE = 1_000_000_000  # diff context lines; more than any file has
_HUNK_HEADER = re.compile(rb"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# The single-character escapes git uses when it quotes a path.
_C_ESCAPES = {
    b"a": b"\a",
    b"b": b"\b",
    b"f": b"\f",
    b"n": b"\n",
    b"r": b"\r",
    b"t": b"\t",
    b"v": b"\v",
    b'"': b'"',
    b"\\": b"\\",
}

# Markers that flag unfinished work when *introduced* by a change.
_TODO_PATTERN = re.compile(r"\b(TODO|FIXME|HACK|XXX)\b")

# Values that look secret-shaped but are clearly samples, not credentials.
_PLACEHOLDER = re.compile(r"(?i)example|placeholder|your[_-]|changeme|dummy|redacted|[<{$*]|x{4,}")

# (kind, pattern). Specific, well-known token shapes first; the generic
# assignment rule last because it is the only one that needs the placeholder
# filter to stay precise.
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS access key ID", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36,}\b")),
    ("GitHub fine-grained token", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{22,}\b")),
    ("Anthropic API key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{32,}\b")),
    ("OpenAI API key", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9]{32,}\b")),
    ("Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("Stripe live key", re.compile(r"\b[sr]k_live_[A-Za-z0-9]{24,}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY( BLOCK)?-----")),
    (
        "hardcoded credential",
        re.compile(
            r"(?i)\b[\w.-]*(?:password|passwd|secret|api[_-]?key|auth[_-]?token|access[_-]?token)\b"
            r"\s*[:=]\s*['\"](?P<value>[^'\"\s]{12,})['\"]"
        ),
    ),
]


@dataclass
class AddedLine:
    """One line of content a change introduced."""

    path: str
    line: int  # 1-based line number in the new file
    text: str


@dataclass
class DiffScan:
    """Every line the pending change (and optional ref range) added."""

    lines: list[AddedLine] = field(default_factory=list)
    tree_dirty: bool = False  # any pending working-tree change (incl. untracked)
    base: str | None = None  # ref the committed range was diffed against
    error: str | None = None  # set when the changes could not be read from git
    not_a_repo: bool = False  # there is nothing to diff here at all

    @property
    def saw_changes(self) -> bool:
        """Whether there was any change to inspect (added lines may still be 0)."""
        return self.tree_dirty or self.base is not None


def _checkouts(cwd: str) -> list[Path]:
    """The folders whose programs must not be run when ``cwd`` is checked.

    That is the outermost repository around it, or the folder itself without one,
    both for the path as written and for where its links lead.
    """
    starts = [cwd]
    if work_tree := os.environ.get("GIT_WORK_TREE"):
        starts.append(os.path.join(cwd, work_tree))
    tops: list[Path] = []
    for start in starts:
        for folder in (Path(os.path.abspath(start)), Path(os.path.realpath(start))):
            repos = [above for above in (folder, *folder.parents) if os.path.lexists(above / ".git")]
            tops.append(repos[-1] if repos else folder)
    return tops


def _git(args: list[str], cwd: str, timeout: int) -> tuple[int, str]:
    git = find_git(_checkouts(cwd))
    if git is None:
        return 1, GIT_NOT_FOUND
    try:
        proc = subprocess.run(
            [git, *args],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired:
        return 1, f"git timed out after {timeout}s"
    except OSError as exc:
        return 1, f"git could not be run: {exc}"


def _has_git_entry(cwd: str) -> bool:
    """Whether ``cwd`` or any folder above it holds a ``.git`` folder or file."""
    folder = Path(cwd).resolve()
    for candidate in (folder, *folder.parents):
        try:
            os.lstat(candidate / ".git")
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            return True  # cannot tell, so do not assume there is no repository
        return True
    return False


def _shorten(message: str, head: int = 160, tail: int = 300) -> str:
    """git's message on one line. The middle is cut from a long one, because the
    remedy (such as the ``safe.directory`` command) comes last."""
    text = " ".join(message.split())
    if len(text) <= head + tail:
        return text
    return f"{text[:head]} … {text[-tail:]}"


def _git_bytes(args: list[str], cwd: str, timeout: int) -> tuple[int, bytes, str]:
    """Run git and return ``(exit code, raw stdout, error text)``.

    Nothing is decoded or newline-translated, and stderr is kept apart so a git
    warning cannot become part of the output.
    """
    git = find_git(_checkouts(cwd))
    if git is None:
        return 1, b"", GIT_NOT_FOUND
    try:
        proc = subprocess.run([git, *args], cwd=cwd, capture_output=True, timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        return 1, b"", "git unavailable or timed out"
    return proc.returncode, proc.stdout, proc.stderr.decode("utf-8", errors="replace")


def _git_paths(args: list[str], cwd: str, timeout: int) -> tuple[int, list[str], str]:
    """Run a git command that prints NUL-terminated paths (``-z``).

    Returns ``(exit code, paths, error text)``. Paths are decoded the way the
    filesystem encodes them, so each one can be opened exactly as listed.
    """
    code, out, err = _git_bytes(args, cwd, timeout)
    paths = [os.fsdecode(part) for part in out.split(b"\0") if part]
    return code, paths, err


def _unquote(name: str) -> str:
    """Undo git's C-style quoting of unusual path names (``"b/cl\\303\\251.py"``)."""
    if len(name) < 2 or not (name.startswith('"') and name.endswith('"')):
        return name

    def unescape(match: re.Match[bytes]) -> bytes:
        code = match.group(1)
        if len(code) == 3:
            return bytes([int(code, 8)])
        return _C_ESCAPES.get(code, match.group(0))

    raw = re.sub(rb"\\([0-3][0-7]{2}|.)", unescape, name[1:-1].encode("utf-8"))
    return raw.decode("utf-8", errors="backslashreplace")


def _diff(revisions: list[str], cwd: str, timeout: int) -> tuple[int, bytes, str]:
    # Fix the output format whatever the user's git config says: always quote
    # unusual names (so _unquote can reverse it) and always use a/ and b/.
    options = ["--no-color", "--src-prefix=a/", "--dst-prefix=b/"]
    # Show the real content of every file: no external diff or textconv tool,
    # and no "Binary files differ" for a text file that attributes mark -diff.
    options += ["--no-ext-diff", "--no-textconv", "--text"]
    # Whole files as context, so _parse_added can tell which ones are binary.
    options.append(f"--unified={_WHOLE_FILE}")
    return _git_bytes(["-c", "core.quotePath=true", "diff", *revisions, *options], cwd, timeout)


def _parse_added(diff: bytes) -> list[AddedLine]:
    """Pull (path, line, text) for every ``+`` line out of unified diff output.

    Files whose new content is binary are left out.
    """
    added: list[AddedLine] = []
    binary: set[str] = set()
    path: str | None = None
    lineno = 0
    offset = 0  # bytes of the new file seen so far
    old_left = new_left = 0  # lines the current hunk still has to show
    # Only "\n" ends a diff line; a "\r" or U+2028 inside one is file content.
    for raw in diff.split(b"\n"):
        if old_left > 0 or new_left > 0:
            # Inside a hunk every line is content, even one that looks like a header.
            marker, content = raw[:1], raw[1:]
            if marker == b"\\":  # "\ No newline at end of file"
                continue
            if marker != b"+":
                old_left -= 1
            if marker == b"-":
                continue
            new_left -= 1
            if path is not None:
                if b"\0" in content[: max(_BINARY_PROBE_BYTES - offset, 0)]:
                    binary.add(path)
                if marker == b"+":
                    text = content.removesuffix(b"\r").decode("utf-8", errors="replace")
                    added.append(AddedLine(path=path, line=lineno, text=text))
            offset += len(content) + 1
            lineno += 1
        elif raw.startswith(b"+++ "):
            # git ends the header with a tab when the name contains a space.
            name = raw[4:].decode("utf-8", errors="replace").removesuffix("\t")
            target = _unquote(name)
            path = None if target == "/dev/null" else target.removeprefix("b/")
            offset = 0
        elif match := _HUNK_HEADER.match(raw):
            old_left = int(match.group(1) or 1)
            lineno = int(match.group(2))
            new_left = int(match.group(3) or 1)
    return [line for line in added if line.path not in binary]


def collect_added_lines(cwd: str, base: str | None = None, timeout: int = 300) -> DiffScan:
    """Gather every added line: pending changes, untracked files, and (when
    ``base`` is given) everything committed since ``base``."""
    code, out = _git(["rev-parse", "--is-inside-work-tree"], cwd, timeout)
    if code != 0:
        # git fails this way for many reasons. Ask the file system, not git's
        # message, whether there is really no repository here.
        if "GIT_DIR" not in os.environ and not _has_git_entry(cwd):
            return DiffScan(error="not a git repository", not_a_repo=True)
        return DiffScan(error=_shorten(out) or f"git rev-parse exited {code}")

    scan = DiffScan(base=base)

    if base:
        code, out, err = _diff([f"{base}...HEAD"], cwd, timeout)
        if code != 0:
            # Three-dot needs a merge-base, which shallow CI clones often lack.
            # A two-dot tree diff doesn't, and matches it when base is the
            # branch point (the typical PR case).
            code, out, err = _diff([base, "HEAD"], cwd, timeout)
        if code != 0:
            return DiffScan(error=f"git diff against `{base}` failed: {err.strip()[:200]}")
        scan.lines.extend(_parse_added(out))

    # Pending (staged + unstaged) changes against HEAD. Before the first commit
    # there is no HEAD, so diff against the empty tree to still see staged files.
    target = "HEAD"
    code, _ = _git(["rev-parse", "--verify", "--quiet", "HEAD"], cwd, timeout)
    if code != 0:
        code, out = _git(["hash-object", "-t", "tree", "/dev/null"], cwd, timeout)
        if code == 0:
            target = out.strip()
    code, out, err = _diff([target], cwd, timeout)
    if code != 0:
        return DiffScan(error=f"git diff of pending changes failed: {err.strip()[:200]}")
    if out.strip():
        scan.tree_dirty = True
        scan.lines.extend(_parse_added(out))

    # Untracked files: every line in them is an added line.
    code, names, err = _git_paths(["ls-files", "-z", "--others", "--exclude-standard"], cwd, timeout)
    if code != 0:
        return DiffScan(error=f"git ls-files failed: {err.strip()[:200]}")
    for name in names:
        scan.tree_dirty = True
        file_path = Path(cwd) / name
        try:
            if file_path.stat().st_size > _MAX_UNTRACKED_BYTES:
                continue
            text = file_path.read_text(encoding="utf-8", errors="strict")
        except (OSError, UnicodeDecodeError):
            continue  # unreadable or binary — nothing line-based to scan
        # Bytes that are not UTF-8 are shown escaped so the report can be printed.
        shown = os.fsencode(name).decode("utf-8", errors="backslashreplace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            scan.lines.append(AddedLine(path=shown, line=lineno, text=line))

    return scan


def _mask(value: str) -> str:
    if len(value) <= 8:
        return "********"
    return f"{value[:4]}…{value[-2:]}"


def find_new_todos(scan: DiffScan, limit: int = 20) -> list[str]:
    """``path:line — marker: excerpt`` for each added TODO/FIXME/HACK/XXX."""
    findings: list[str] = []
    for added in scan.lines:
        match = _TODO_PATTERN.search(added.text)
        if not match:
            continue
        findings.append(f"{added.path}:{added.line} — {match.group(1)}: {added.text.strip()[:120]}")
        if len(findings) >= limit:
            break
    return findings


def find_secrets(scan: DiffScan, limit: int = 20) -> list[str]:
    """``path:line — kind (masked)`` for each secret-shaped added line."""
    findings: list[str] = []
    for added in scan.lines:
        for kind, pattern in _SECRET_PATTERNS:
            match = pattern.search(added.text)
            if not match:
                continue
            value = match.groupdict().get("value") or match.group(0)
            if kind == "hardcoded credential" and _PLACEHOLDER.search(value):
                continue
            findings.append(f"{added.path}:{added.line} — {kind} ({_mask(value)})")
            break  # one finding per line is enough
        if len(findings) >= limit:
            break
    return findings
