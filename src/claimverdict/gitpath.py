"""Find the git program to run, never one that the checked project brings along."""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

GIT_NOT_FOUND = "git was not found on PATH outside the checkout"


def find_git(checkouts: Iterable[Path]) -> str | None:
    """Return the absolute path of git, never one from any of ``checkouts``.

    Started by its bare name, git would on Windows be looked for in the current
    directory first, where a pull request can put a program of its own. ``None``
    means there is no git that is safe to run.
    """
    inside = [spelling for top in checkouts for spelling in (top, Path(os.path.realpath(top)))]
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        folder = entry.strip('"')
        if not os.path.isabs(folder):
            continue
        program = os.path.abspath(os.path.join(folder, "git.exe" if os.name == "nt" else "git"))
        if not (os.path.isfile(program) and os.access(program, os.X_OK)):
            continue
        spellings = (Path(program), Path(os.path.realpath(program)))
        if not any(spelling.is_relative_to(top) for spelling in spellings for top in inside):
            return program
    return None
