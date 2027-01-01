"""Pin the settings of a checkout to what a git base ref has.

The GitHub Action uses this so that a pull request cannot replace the settings
that judge it. :func:`~claimverdict.config.find_config` searches the folder being
checked and every folder above it, so all of those folders, up to the top of the
repository, are pinned together: if the base has a settings file in any of them,
each settings name in each of them is made exactly as on the base.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import NamedTuple

from claimverdict.config import CONFIG_NAMES
from claimverdict.gitpath import GIT_NOT_FOUND, find_git

_TIMEOUT = 60
_LINK = "120000"


class _Repo(NamedTuple):
    top: Path
    git: str  # absolute path of the git program


class _Entry(NamedTuple):
    mode: str
    kind: str
    oid: str
    repo: _Repo  # where the object is stored


# Tree path -> what the base has there.
_Tree = dict[str, _Entry]


class NotPinned(Exception):
    """The base cannot be read, so nothing was changed."""


class PinError(Exception):
    """Pinning was needed and could not be completed."""


def pin_config(path: Path, base: str) -> list[str]:
    """Make the settings files that apply to ``path`` match ``base``.

    Returns one line for each file restored or removed. Nothing is changed when
    ``base`` is empty or has no settings file for ``path``.

    Raises :class:`NotPinned` if the base cannot be read, and :class:`PinError`
    or :class:`OSError` if pinning was needed and failed.
    """
    if not base:
        return []
    repo, parts, nested = _locate(Path(path))
    top = repo.top
    try:
        tree = _read_base(repo, base)
    except NotPinned as exc:
        if not nested:
            raise
        # The pull request can cause this, so it must not switch pinning off.
        raise PinError(
            f"the path is in a submodule or behind a link, and in the repository around it git {exc}. "
            "Check out with fetch-depth: 0, or use a diff base that repository has"
        ) from exc

    links: list[tuple[str, str]] = []
    target = _resolve(tree, parts, links)
    if target is None:
        raise NotPinned("the path is a link that leads out of the repository on the base")
    # A file has no settings of its own: find_config looks in the folder above it.
    for depth in range(1, len(target) + 1):
        entry = tree.get("/".join(target[:depth]))
        if entry and entry.kind == "blob":
            target =target[: depth - 1]
            break
    folders = [target[:depth] for depth in range(len(target) + 1)]

    # Read everything from the base before the checkout is touched.
    wanted: dict[str, bytes | None] = {}
    needed = False
    for folder in folders:
        for name in CONFIG_NAMES:
            relative = "/".join([*folder, name])
            found = _resolve(tree, [*folder, name], [])
            if found is None:
                raise PinError(f"{relative} is a link that leads out of the repository on the base")
            entry = tree.get("/".join(found))
            data = _blob(entry) if entry and entry.kind == "blob" else None
            wanted[relative] = data
            needed = needed or data is not None
    if not needed:
        return []

    for link, destination in links:
        _require_same_link(top, link, destination)

    changes: list[str] = []
    for folder in folders:
        if folder:
            _make_folder(top, folder, tree, changes)
        for name in CONFIG_NAMES:
            relative = "/".join([*folder, name])
            _make_file(top / relative, relative, wanted[relative], changes)
    return changes


def _locate(path: Path) -> tuple[_Repo, list[str], bool]:
    """Return the repository, the folder names leading from its top to ``path``,
    and whether a repository nearer to ``path`` was passed over.

    The names are taken as written, without following links: a link in the
    checkout must not decide which folders are pinned. Nor may a submodule, since
    a pull request can add one: the repository around it is used instead. Any
    other nested repository was put there by the workflow and stands on its own.
    """
    absolute = Path(os.path.abspath(path))
    chain = [absolute, *absolute.parents]
    repos = [folder for folder in chain if os.path.lexists(folder / ".git")]
    if not repos:
        raise NotPinned("the path is not in a git repository")
    git = find_git([repos[-1]])
    if git is None:
        raise NotPinned(GIT_NOT_FOUND)
    top = repos[0]
    for outer in repos[1:]:
        between = [folder for folder in (top, *top.parents) if outer in folder.parents]
        if not any(_is_link(folder) for folder in between) and not _is_submodule(_Repo(top, git)):
            break
        top = outer
    return _Repo(top, git), list(absolute.relative_to(top).parts), top != repos[0]


def _is_submodule(repo: _Repo) -> bool:
    try:
        return bool(_git(repo, "rev-parse", "--show-superproject-working-tree").strip())
    except NotPinned:
        return True  # unknown, so do not trust it


def _git(repo: _Repo, *args: str) -> bytes:
    try:
        proc = subprocess.run([repo.git, *args], cwd=repo.top, capture_output=True, timeout=_TIMEOUT)
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise NotPinned(f"git could not be run: {exc}") from exc
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", errors="replace").strip().splitlines()
        raise NotPinned(lines[0] if lines else f"git {args[0]} failed")
    return proc.stdout


def _read_base(repo: _Repo, base: str) -> _Tree:
    # No ref name starts with a dash, and git would read one as an option.
    if base.startswith("-"):
        raise NotPinned(f"'{base}' is not a git ref")
    try:
        commit = _git(repo, "rev-parse", "--verify", "--quiet", f"{base}^{{commit}}").decode().strip()
    except NotPinned as exc:
        raise NotPinned(f"cannot read the base '{base}' ({exc})") from exc
    return _list_tree(repo, commit)


def _list_tree(repo: _Repo, commit: str, prefix: str = "") -> _Tree:
    tree: _Tree = {}
    for record in _git(repo, "ls-tree", "-r", "-t", "-z", "--full-tree", commit).split(b"\0"):
        if record:
            meta, name = record.split(b"\t", 1)
            mode, kind, oid = meta.decode("ascii").split()
            tree[prefix + os.fsdecode(name)] = _Entry(mode, kind, oid, repo)
    return tree


def _open_submodule(tree: _Tree, here: str) -> None:
    """Add what the submodule at ``here`` holds, at the commit the base names, to ``tree``.

    The commit id comes from the base, so the submodule's repository cannot pass
    off other settings as those of the base.
    """
    entry = tree[here]
    repo = _Repo(entry.repo.top / here, entry.repo.git)
    try:
        if not os.path.lexists(repo.top / ".git"):
            raise NotPinned("it is not checked out as one")
        inner = _list_tree(repo, entry.oid, f"{here}/")
    except NotPinned as exc:
        raise PinError(
            f"{here} is a submodule on the base, and its settings there cannot be read: {exc}. "
            "Check out with submodules on and fetch-depth: 0"
        ) from exc
    tree.update(inner)
    tree[here] = entry._replace(kind="tree")


def _blob(entry: _Entry) -> bytes:
    """The exact bytes of a base file: no filters, no line-ending conversion."""
    try:
        return _git(entry.repo, "cat-file", "blob", entry.oid)
    except NotPinned as exc:
        raise PinError(f"a file of the base could not be read: {exc}") from exc


def _resolve(tree: _Tree, parts: list[str], links: list[tuple[str, str]]) -> list[str] | None:
    """Follow the base's own links along ``parts``; ``None`` if they leave the repository.

    Each link followed is added to ``links`` as ``(tree path, destination)``.
    Submodules on the way are opened.
    """
    done: list[str] = []
    queue = list(parts)
    followed = 0
    while queue:
        part = queue.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            if not done:
                return None
            done.pop()
            continue
        here = "/".join([*done, part])
        entry = tree.get(here)
        if entry and entry.kind == "commit" and queue:
            _open_submodule(tree, here)
        if entry and entry.mode == _LINK:
            followed += 1
            destination = os.fsdecode(_blob(entry))
            if followed > 40 or destination.startswith("/"):
                return None
            links.append((here, destination))
            queue = destination.split("/") + queue
            continue
        done.append(part)
    return done


def _is_link(path: Path) -> bool:
    """True for a symbolic link or a Windows junction."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse = getattr(info, "st_reparse_tag", 0)
    return stat.S_ISLNK(info.st_mode) or reparse == getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", -1)


def _require_same_link(top: Path, link: str, destination: str) -> None:
    """The path goes through a link on the base, so the checkout must have the same one."""
    here = top / link
    parents = [top.joinpath(*Path(link).parts[:depth]) for depth in range(1, len(Path(link).parts))]
    same = False
    if not any(_is_link(parent) for parent in parents):
        if os.path.islink(here):
            same = os.readlink(here).replace("\\", "/") == destination
        elif here.is_file():  # git without link support writes the destination as a file
            same = here.read_bytes() == os.fsencode(destination)
    if not same:
        raise PinError(f"{link} is a link on the base, and the checkout has something else there")


def _remove(path: Path) -> None:
    """Remove a file, link or folder without following any link."""
    if _is_link(path):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)  # a junction
    elif os.path.isdir(path):
        shutil.rmtree(path)
    else:
        os.unlink(path)


def _make_folder(top: Path, folder: list[str], tree: _Tree, changes: list[str]) -> None:
    """Put a real folder where a link is, or where the base has a folder."""
    relative = "/".join(folder)
    here = top / relative
    on_base = relative in tree and tree[relative].kind == "tree"
    if _is_link(here):
        _remove(here)
        changes.append(f"Removed the link {relative}.")
    elif on_base and os.path.lexists(here) and not here.is_dir():
        _remove(here)
        changes.append(f"Removed {relative}.")
    elif not on_base:
        return
    if not here.is_dir():
        here.mkdir()


def _make_file(target: Path, relative: str, data: bytes | None, changes: list[str]) -> None:
    """Make ``target`` hold exactly ``data``, or not exist when ``data`` is ``None``."""
    present = os.path.lexists(target)
    if data is None:
        if present:
            _remove(target)
            changes.append(f"Removed {relative}: the diff base does not have it.")
        return
    if present:
        # Compare the name too: on Windows and macOS another spelling also matches.
        regular = not _is_link(target) and target.is_file() and target.name in os.listdir(target.parent)
        if regular and target.read_bytes() == data:
            return
        _remove(target)
    with open(target, "xb") as handle:  # "x" never writes through a link
        handle.write(data)
    changes.append(f"Restored {relative} from the diff base.")
