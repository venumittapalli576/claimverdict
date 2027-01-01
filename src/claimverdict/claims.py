"""Extract verifiable claims from an AI agent's natural-language summary.

This is deliberately transparent and pattern-based rather than a black box: you
can read every rule below, and add your own. The goal is high precision on the
claims agents *actually* make ("all tests pass", "created ``auth.py``") rather
than trying to understand arbitrary prose. Anything not matched here is simply
not claimed, and therefore never produces a false sense of verification.

For fully reliable input, an agent (or you) can also emit a structured config
instead of relying on extraction — see ``claimverdict run`` and ``.claimverdict.yaml``.
"""

from __future__ import annotations

import ntpath
import os
import re
from collections.abc import Iterator

from claimverdict.models import Claim, ClaimType

# A filename token: optional path segments + a stem + an *alphabetic* extension.
# Requiring an alphabetic extension keeps version strings like "3.12" or "v0.1"
# from being mistaken for files; the trailing lookahead keeps method calls like
# `x.split('=')` from being mistaken for them too. The last lookahead takes a name
# whole or not at all, so the field `report.exit_code` is not the file `report.exit`.
# A trailing underscore is let through: it looks exactly like Markdown italics.
_FILE = (
    r"(?:[\w.-]+[\\/])*[\w.-]*[A-Za-z0-9]\.[A-Za-z]{1,8}(?!\w*\s*\()"
    r"(?!_*[^\W_]|[-.]\w|[\\/][\w.\\/-]*?\.\w)"
)
_WRAP = r"[`'\"(\[]?"  # optional opening quote/bracket around a filename

# Text between backticks or quotes, where a file name may hold spaces. A quote
# next to a letter is an apostrophe, and the length limit keeps long lines fast.
_QUOTED = [
    re.compile(pattern)
    for pattern in (
        r"`([^`]{1,260})`",
        r'"([^"]{1,260})"',
        r"“([^“”]{1,260})”",
        r"(?<!\w)'(?=\S)(.{1,260}?)'(?!\w)",
        r"(?<!\w)‘(?=\S)(.{1,260}?)’(?!\w)",
    )
]

_ENDS_AS_FILE = re.compile(r"\w\.[A-Za-z]{1,8}$")
_LINE_NUMBER = re.compile(r"(?<=\w):\d+(?:[:-]\d+)*$")  # "my file.py:12" is about my file.py

# Simple, target-less claims: (type, compiled pattern). Case-insensitive.
_SIMPLE_PATTERNS: list[tuple[ClaimType, re.Pattern[str]]] = [
    (
        ClaimType.TESTS_PASS,
        re.compile(
            r"\b(all\s+|the\s+)?(unit\s+|integration\s+|e2e\s+)?tests?\b[^.\n]{0,40}?"
            r"\b(pass(?:ed|es|ing)?|are\s+green|succeed(?:ed|s)?|are\s+passing|green)\b",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.TESTS_PASS,
        re.compile(r"\btest\s+suite\b[^.\n]{0,40}?\b(pass(?:es|ed)?|green|succeeds?)\b", re.IGNORECASE),
    ),
    (
        ClaimType.BUILD_PASSES,
        re.compile(
            r"\b(build|compilation)\b[^.\n]{0,40}?"
            r"\b(succeed(?:ed|s)?|passes|is\s+green|works|successful|complete[ds]?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.BUILD_PASSES,
        re.compile(r"\b(builds?|compiles?)\b[^.\n]{0,20}?\b(successfully|cleanly|without\s+errors?)\b", re.IGNORECASE),
    ),
    (
        ClaimType.LINT_PASSES,
        re.compile(
            r"\b(lint(?:ing|er)?|ruff|eslint|flake8|pylint)\b[^.\n]{0,40}?"
            r"\b(pass(?:es|ed)?|clean|is\s+clean|happy|no\s+(?:issues|errors|warnings))\b",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.LINT_PASSES,
        re.compile(r"\bno\s+lint(?:ing)?\s+(?:errors|issues|warnings)\b", re.IGNORECASE),
    ),
    (
        ClaimType.TYPECHECK_PASSES,
        re.compile(
            r"\b(type[\s-]?check(?:ing|s|ed)?|mypy|pyright|tsc)\b[^.\n]{0,40}?"
            r"\b(pass(?:es|ed)?|clean|happy|no\s+errors)\b",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.TYPECHECK_PASSES,
        re.compile(r"\bno\s+type\s+errors?\b", re.IGNORECASE),
    ),
    (
        ClaimType.NO_NEW_TODOS,
        re.compile(
            r"\b(?:no\s+(?:new\s+|remaining\s+|outstanding\s+|leftover\s+)?(?:todos?|fixmes?)\b"
            r"|(?:removed|resolved|cleaned\s+up|addressed)\s+(?:all\s+)?(?:the\s+)?(?:remaining\s+)?(?:todos?|fixmes?)\b"
            r"|no\s+todos?\s+(?:left|remain(?:ing)?)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.NO_SECRETS,
        re.compile(
            r"\b(?:no\s+(?:hard[-\s]?coded\s+)?(?:secrets?|credentials?|api[-\s]?keys?)\b"
            r"|no\s+(?:secrets?|credentials?|keys?|tokens?)\s+(?:were\s+|are\s+)?"
            r"(?:committed|exposed|leaked|hard[-\s]?coded|included|added)\b"
            r"|(?:didn't|did\s+not|haven't|have\s+not)\s+(?:commit|include|add|expose|leak|hard[-\s]?code)\w*\s"
            r"[^.\n]{0,30}?(?:secrets?|credentials?|api[-\s]?keys?|tokens?)\b)",
            re.IGNORECASE,
        ),
    ),
    (
        ClaimType.NO_ERRORS,
        re.compile(r"\b(no\s+errors?|error[-\s]free|without\s+(?:any\s+)?errors?|everything\s+works)\b", re.IGNORECASE),
    ),
]

# Filename-bearing claims.
_CREATED_VERBS = r"(?:creat(?:e|ed|ing)|add(?:ed|ing)?|wrote|writ(?:e|ten)|generat(?:e|ed)|introduc(?:e|ed)|new\s+file)"
_MODIFIED_VERBS = r"(?:updat(?:e|ed)|modif(?:y|ied)|edit(?:ed)?|chang(?:e|ed)|refactor(?:ed)?|patch(?:ed)?|fix(?:ed)?)"

_CREATED_PATTERN = re.compile(
    rf"\b(?P<verb>{_CREATED_VERBS})\b[^\n]{{0,60}}?{_WRAP}(?P<target>{_FILE})", re.IGNORECASE
)
_MODIFIED_PATTERN = re.compile(
    rf"\b(?P<verb>{_MODIFIED_VERBS})\b[^\n]{{0,60}}?{_WRAP}(?P<target>{_FILE})", re.IGNORECASE
)


# After a verb's first filename, more filenames can follow as a list:
# "created `a.py` and `b.py`", "updated a.py, b.py, and c.py". Each list item
# must be a filename right after the separator, so "added `a.py` and ran the
# tests" stays a single claim.
_CLOSE = r"[`'\")\]]?"  # optional closing quote/bracket after a filename
_LIST_NEXT = re.compile(
    rf"{_CLOSE}(?:\s*,\s*(?:and\s+)?|\s+(?:and|plus|&)\s+|\s+as\s+well\s+as\s+){_WRAP}(?P<target>{_FILE})",
    re.IGNORECASE,
)


# "I added a.py and b.py was removed": the last name starts a sentence of its own.
_OWN_SENTENCE = re.compile(
    r"[`'\")\]]*\s+(?:(?:is|was|are|were|has|have|had|does|did|needs?|stays?|still|now|no\s+longer)\b|\w+n['’]t\b)",
    re.IGNORECASE,
)


def _listed(line: str, match: re.Match[str]) -> tuple[list[tuple[int, int]], int]:
    """Where each file name of one claim is in ``line``, and where the claim ends."""
    spans = [match.span("target")]
    end = match.end()
    while item := _LIST_NEXT.match(line, end):
        if _OWN_SENTENCE.match(line, item.end("target")):
            break
        spans.append(item.span("target"))
        end = item.end()
    return spans, end


# "I did not edit app.py" and "changed nothing in app.py" say the opposite of a claim.
_NOT = r"\b(?:not(?!\s+(?:only|just)\b)|never|cannot)\b|n['’]t\b"
_NEGATED_BEFORE = re.compile(rf"{_NOT}|\bwithout\b", re.IGNORECASE)
# Inside a matched claim "without" is left out: "compiles without errors" is a claim.
_NEGATED_WITHIN = re.compile(_NOT, re.IGNORECASE)
# "The tests do not pass" says the opposite too. Only these claims are checked for
# it: "I didn't include any API keys" is a claim that is negated on purpose.
_NEGATABLE = {ClaimType.TESTS_PASS, ClaimType.BUILD_PASSES, ClaimType.LINT_PASSES, ClaimType.TYPECHECK_PASSES}
_NEGATED_AFTER = re.compile(r"\s+(?:nothing|no|(?:is|was|has)(?:n['’]t|\s+not|\s+never))\b", re.IGNORECASE)
# "You could add app.py" and "adding app.py would fix it" are advice.
_ADVICE_BEFORE = re.compile(r"\b(?:would|could|should|might)\b", re.IGNORECASE)
_ADVICE_AFTER = re.compile(r"[`'\")\]]*\s+(?:would|could|should|might)\b", re.IGNORECASE)
# Where a "not" stops counting: it belongs to its own part of the sentence only.
_CLAUSE_END = re.compile(r"[.,;:!?()—–]|\b(?:but|and|so|then)\b", re.IGNORECASE)


def _normalize_target(raw: str) -> str | None:
    target = raw.strip().strip("`'\"()[]<>,").rstrip(".").replace("\\", "/")
    target = re.sub(r"^\.\.+(?!/)", "", target)  # an ellipsis before a name
    # One leading dot is part of the name, as in ".claimverdict.yaml".
    return target.removeprefix("./") or None


def _quoted_names(line: str, verb_end: int, start: int, end: int) -> list[str]:
    """Quoted text with a space around ``line[start:end]`` that may be a file name. Shortest first.

    Which characters it holds does not matter: "Issue #12.md" is a name too.
    """
    names = []
    for pattern in _QUOTED:
        for quoted in pattern.finditer(line):
            if quoted.start(1) <= start and end <= quoted.end(1):
                text = quoted.group(1)
                # American punctuation puts the sentence's "." or "," inside the quote.
                name = _LINE_NUMBER.sub("", text.strip().rstrip(".,;:!?… "))
                # A quote that holds the verb is a sentence, and one that starts or
                # ends with a space is mostly the gap between two other quotes.
                is_name = verb_end <= quoted.start(1) and text == text.strip()
                if len(name.split()) > 1 and (is_name or _ENDS_AS_FILE.search(name)):
                    names.append(name)
    return sorted(names, key=len)


def is_safe_to_look_up(name: str) -> bool:
    """Whether ``name`` is a path below the project folder, judged by its text alone.

    Transcripts are untrusted, and on Windows only asking whether ``//host/share/x``
    exists signs the user in to that host. So this must come before any file access.
    """
    name = name.replace("\\", "/")
    # Windows drops spaces and dots at the end of a folder name, so ".. " counts as "..".
    climbs = any(part.startswith("..") and not part.strip(". ") for part in name.split("/"))
    return not (name.startswith("/") or ntpath.splitdrive(name)[0] or climbs)


def _resolve_target(target: str, names: list[str], cwd: str | None) -> tuple[str, bool]:
    """The file a claim is about, and whether it may be a command instead.

    ``target`` is the name without spaces that was matched inside the quoted ``names``.
    """
    names = [name.replace("\\", "/").removeprefix("./") for name in names]
    if not names:
        return target, False
    if cwd is not None:
        for name in names:
            if is_safe_to_look_up(name) and os.path.exists(os.path.join(cwd, name)):
                return name, False
        # A command such as `node serve.js` is about its file. The last file must be
        # there as well as the first: `node.exe` in `node.exe serve.js` may be elsewhere.
        # _FILE takes no leading slash or drive, so this stays off other hosts.
        last = [_normalize_target(match.group()) for match in re.finditer(_FILE, names[0])][-1:]
        if any(word.startswith("-") for word in names[0].split()[1:]):
            last = []  # with options, as in `node serve.js --log out.log`, only the first counts
        if all(path and os.path.exists(os.path.join(cwd, path)) for path in [target, *last]):
            return target, False
    return names[0], True


def _claimed_files(pattern: re.Pattern[str], line: str, cwd: str | None) -> Iterator[tuple[str, bool]]:
    """Files ``line`` says were touched, leaving out those it says were not or only suggests.

    Each comes with whether it may be a command instead, see :func:`_resolve_target`.
    """
    pos = 0
    while match := pattern.search(line, pos):
        clause = _CLAUSE_END.split(line[: match.start()])[-1]
        spans, end = _listed(line, match)
        if (
            _NEGATED_BEFORE.search(clause)
            or _NEGATED_AFTER.match(line, match.end("verb"))
            or _ADVICE_BEFORE.search(clause)
            or _ADVICE_AFTER.match(line, spans[-1][1])
        ):
            # Only this verb is out; a real claim may follow it.
            pos = match.end("verb")
            continue
        pos = end
        for start, stop in spans:
            target = _normalize_target(line[start:stop])
            if target:
                names = _quoted_names(line, match.end("verb"), start, stop)
                yield _resolve_target(target, names, cwd)


def _claimed_success(pattern: re.Pattern[str], line: str) -> bool:
    """Whether ``line`` says a check succeeded at least once without negating it."""
    pos = 0
    while match := pattern.search(line, pos):
        clause = _CLAUSE_END.split(line[: match.start()])[-1]
        if not (_NEGATED_BEFORE.search(clause) or _NEGATED_WITHIN.search(match.group())):
            return True
        # Only this match is out. It may run on into a real claim ("didn't change
        # the tests, and all tests pass"), so look again from just past its start.
        pos = match.start() + 1
    return False


def extract_claims(text: str, cwd: str | None = None) -> list[Claim]:
    """Parse ``text`` and return the verifiable claims found, de-duplicated.

    ``cwd`` is the project folder. It tells a file name with spaces from a command.
    """
    claims: list[Claim] = []
    seen: set[tuple[ClaimType, str | None]] = set()

    def add(
        ctype: ClaimType, line_text: str, lineno: int, target: str | None = None, maybe_command: bool = False
    ) -> None:
        key = (ctype, target)
        if key in seen:
            return
        seen.add(key)
        text = line_text.strip()[:200]
        claims.append(Claim(type=ctype, text=text, target=target, line=lineno, maybe_command=maybe_command))

    for lineno, line in enumerate(text.splitlines(), start=1):
        for ctype, pattern in _SIMPLE_PATTERNS:
            if _claimed_success(pattern, line) if ctype in _NEGATABLE else pattern.search(line):
                add(ctype, line, lineno)

        for target, maybe_command in _claimed_files(_CREATED_PATTERN, line, cwd):
            add(ClaimType.FILE_EXISTS, line, lineno, target, maybe_command)

        for target, maybe_command in _claimed_files(_MODIFIED_PATTERN, line, cwd):
            # A "created" claim already implies the file should exist; don't
            # double-count the same path as merely "modified".
            if (ClaimType.FILE_EXISTS, target) not in seen:
                add(ClaimType.FILE_MODIFIED, line, lineno, target, maybe_command)

    return claims
