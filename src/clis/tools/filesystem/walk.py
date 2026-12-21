"""Ignore-aware file walks used when the native extension is unavailable.

Hidden paths, gitignore rules, symlinks, and dependency directories stay out of
the result, matching ``clis_native``. A listing is capped so one recursive call
cannot fill the model window.
"""

from __future__ import annotations

import fnmatch
import os
import re
import stat
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

LIST_FILE_LIMIT = 400
LIST_CHAR_LIMIT = 16000

_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "target",
        "dist",
    }
)


def expand_file_pattern(pattern: str) -> List[str]:
    """Expand ``*.{py,js}`` and ``*.py,*.js`` the way the grep tool does."""
    text = (pattern or "*").strip() or "*"
    if text == "*":
        return ["*"]
    braced = re.match(r"(.*)\{([^}]+)\}(.*)$", text)
    if braced and braced.group(2):
        prefix, body, suffix = braced.groups()
        return [f"{prefix}{part}{suffix}" for part in body.split(",") if part]
    if "," in text:
        return [part.strip() for part in text.split(",") if part.strip()]
    return [text]


def _hidden_relative(relative: str) -> bool:
    return relative.startswith(".") or "/." in relative


def _skipped_relative(relative: str) -> bool:
    parts = relative.split("/")
    return any(part in _SKIP_DIRS for part in parts[:-1])


def _case_insensitive(directory: str) -> bool:
    try:
        names = os.listdir(directory)
    except OSError:
        return False
    for name in names:
        swapped = name.swapcase()
        if swapped != name and os.path.lexists(os.path.join(directory, swapped)):
            return True
    return False


def _canonical_names(root: Path, names: List[str]) -> List[str]:
    root_text = os.fspath(root)
    if not names or not _case_insensitive(root_text):
        return names
    cache = {}
    seen = set()
    canonical: List[str] = []
    for name in names:
        current = root_text
        resolved = []
        for part in name.split("/"):
            listing = cache.get(current)
            if listing is None:
                listing = {}
                try:
                    for entry in os.listdir(current):
                        listing[entry.lower()] = entry
                except OSError:
                    listing = {}
                cache[current] = listing
            actual = listing.get(part.lower(), part)
            resolved.append(actual)
            current = os.path.join(current, actual)
        fixed = "/".join(resolved)
        if fixed in seen:
            continue
        seen.add(fixed)
        canonical.append(fixed)
    return canonical


def _suffixes(patterns: Sequence[str]) -> Optional[Tuple[str, ...]]:
    """Return suffixes for patterns like ``*.py``, or None when fnmatch is required."""
    suffixes: List[str] = []
    for pattern in patterns:
        if not pattern.startswith("*.") or "/" in pattern:
            return None
        rest = pattern[2:]
        if not rest or any(char in rest for char in "*?[]"):
            return None
        suffixes.append(pattern[1:])
    return tuple(suffixes)


def _matches_relative(relative: str, patterns: Sequence[str]) -> bool:
    if patterns == ["*"]:
        return True
    name = relative.rsplit("/", 1)[-1]
    for pattern in patterns:
        if "/" in pattern:
            if fnmatch.fnmatch(relative, pattern) or fnmatch.fnmatch(relative, f"**/{pattern}"):
                return True
        elif fnmatch.fnmatch(name, pattern):
            return True
    return False


def _git_names(root: Path, depth: int = 0) -> Optional[List[str]]:
    """Relative paths git would show, including files inside submodules.

    None if git cannot answer. ``git ls-files`` reports a submodule as one
    directory entry, while the native walk lists the files inside it.
    """
    ignored_box: dict = {}

    def load_ignored() -> None:
        ignored_box["names"] = _ignored_tracked(root)

    worker = threading.Thread(target=load_ignored)
    worker.start()
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-co", "--exclude-standard", "-z", "--", "."],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        worker.join()
        return None
    worker.join()
    if listed.returncode != 0:
        return None
    names: List[str] = []
    windows = os.sep != "/"
    for raw in listed.stdout.split(b"\0"):
        if not raw:
            continue
        name = raw.decode("utf-8", errors="surrogateescape")
        if windows:
            name = name.replace("\\", "/")
        names.append(name)
    ignored = ignored_box.get("names") or set()
    if ignored:
        names = [name for name in names if name not in ignored]
    if depth >= 4:
        return names
    for name in _gitlink_names(root):
        if name in ignored:
            continue
        child_root = root / name
        child = _git_names(child_root, depth + 1)
        if child is None:
            loose, _ = _disk_names(child_root, "", follow_git=False)
            child = loose
        for item in child:
            names.append(_join(name, item))
    return names


def _ignored_tracked(root: Path) -> set:
    """Tracked paths that ignore rules still exclude.

    ``git ls-files -c`` keeps those files. The native walk follows ripgrep
    and skips them.
    """
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-c", "-i", "--exclude-standard", "-z"],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()
    if listed.returncode != 0:
        return set()
    windows = os.sep != "/"
    ignored = set()
    for raw in listed.stdout.split(b"\0"):
        if not raw:
            continue
        name = raw.decode("utf-8", errors="surrogateescape")
        if windows:
            name = name.replace("\\", "/")
        ignored.add(name)
    return ignored


def _gitlink_names(root: Path) -> List[str]:
    """Submodule paths recorded in the index."""
    if not (root / ".gitmodules").is_file():
        return []
    try:
        listed = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-s", "-z"],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if listed.returncode != 0:
        return []
    names: List[str] = []
    windows = os.sep != "/"
    for raw in listed.stdout.split(b"\0"):
        if not raw.startswith(b"160000 "):
            continue
        tab = raw.find(b"\t")
        if tab < 0:
            continue
        name = raw[tab + 1 :].decode("utf-8", errors="surrogateescape")
        if windows:
            name = name.replace("\\", "/")
        names.append(name)
    return names


def _join(prefix: str, name: str) -> str:
    return f"{prefix}/{name}" if prefix else name


def _workers(count: int) -> int:
    cpus = os.cpu_count() or 1
    return max(1, min(16, cpus * 2, count))


def _listdir(directory: Path) -> List[os.DirEntry]:
    try:
        with os.scandir(directory) as entries:
            return list(entries)
    except OSError:
        return []


def _disk_names(root: Path, prefix: str, follow_git: bool) -> Tuple[List[str], List[Tuple[Path, str]]]:
    """Loose files under ``root``, plus nested checkouts when ``follow_git`` is set."""
    found: List[str] = []
    nested: List[Tuple[Path, str]] = []
    pending = [(root, prefix)]
    while pending:
        current, current_prefix = pending.pop()
        if follow_git and current_prefix and (current / ".git").exists():
            nested.append((current, current_prefix))
            continue
        for entry in _listdir(current):
            name = entry.name
            relative = _join(current_prefix, name)
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
            except OSError:
                continue
            if is_dir:
                if name.startswith(".") or name in _SKIP_DIRS:
                    continue
                pending.append((Path(entry.path), relative))
            elif entry.is_file(follow_symlinks=False) and not name.startswith("."):
                found.append(relative)
    return found, nested


def _nested_names(nested: Sequence[Tuple[Path, str]]) -> List[str]:
    if not nested:
        return []

    def load(item: Tuple[Path, str]) -> Tuple[str, Optional[List[str]], Path]:
        repo, prefix = item
        return prefix, _git_names(repo), repo

    found: List[str] = []
    workers = _workers(len(nested))
    if workers == 1:
        listed = [load(item) for item in nested]
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            listed = list(pool.map(load, nested))
    for prefix, names, repo in listed:
        if names is None:
            loose, _ = _disk_names(repo, prefix, follow_git=False)
            found.extend(loose)
            continue
        for name in names:
            found.append(_join(prefix, name))
    return found


def _source_names(root: Path, recursive: bool) -> List[str]:
    git_names = _git_names(root)
    if git_names is not None:
        if recursive:
            return git_names
        return [name for name in git_names if "/" not in name]
    if not recursive:
        names: List[str] = []
        for entry in _listdir(root):
            name = entry.name
            if name.startswith("."):
                continue
            try:
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            if is_file:
                names.append(name)
        return names
    loose, nested = _disk_names(root, "", follow_git=True)
    loose.extend(_nested_names(nested))
    return loose


def iter_relative(root: Path, pattern: str = "*", recursive: bool = True) -> Iterator[str]:
    """Yield ignore-aware relative paths under ``root``, sorted."""
    patterns = expand_file_pattern(pattern)
    suffixes = None if patterns == ["*"] else _suffixes(patterns)
    root_text = os.fspath(root)
    matched: List[str] = []
    for name in _source_names(root, recursive):
        if _hidden_relative(name) or _skipped_relative(name):
            continue
        if suffixes is not None:
            if not name.endswith(suffixes):
                continue
        elif not _matches_relative(name, patterns):
            continue
        try:
            mode = os.lstat(os.path.join(root_text, name)).st_mode
        except OSError:
            continue
        if not stat.S_ISREG(mode):
            continue
        matched.append(name)
    # Git can store a different case than the directory entry on a
    # case-insensitive volume. Resolve after filtering so a suffix search
    # does not stat every directory in the tree.
    matched = _canonical_names(root, matched)
    matched.sort()
    yield from matched


def iter_files(root: Path, pattern: str = "*", recursive: bool = True) -> Iterator[Path]:
    """Yield ignore-aware files under ``root``, sorted by path."""
    for name in iter_relative(root, pattern, recursive):
        yield root / name


def walk_files(root: Path, pattern: str = "*", recursive: bool = True) -> List[Path]:
    """Return ignore-aware files under ``root``.

    Native listing uses ``max_files=0`` so a definition search is not capped
    at the default listing limit. The Python walk keeps the same ignore rules
    when the extension is unavailable.
    """
    from clis.native import list_files as native_list_files

    native = native_list_files(str(root), pattern or "*", recursive, 0)
    if native is not None and not native.get("error"):
        return [root / str(name) for name in (native.get("files") or [])]
    return list(iter_files(root, pattern or "*", recursive))


def list_relative(
    root: Path,
    pattern: str,
    recursive: bool,
    max_files: int = LIST_FILE_LIMIT,
) -> Tuple[List[str], int, bool]:
    """Return relative paths, the full match count, and whether the list was capped."""
    matched = list(iter_relative(root, pattern, recursive))
    total = len(matched)
    truncated = max_files > 0 and total > max_files
    kept = matched[:max_files] if truncated else matched
    return kept, total, truncated


def render_file_list(
    path: str,
    files: Sequence[str],
    total: int,
    truncated: bool,
    pattern: str = "*",
) -> str:
    """Format a listing and keep it inside the tool-result budget."""
    if total == 0:
        return f"No files found matching pattern '{pattern}' in {path}"
    header = f"Found {total} file(s) in {path}:"
    lines = [header]
    used = len(header)
    shown = 0
    for name in files:
        line = f"  {name}"
        if shown and used + 1 + len(line) > LIST_CHAR_LIMIT:
            truncated = True
            break
        lines.append(line)
        used += 1 + len(line)
        shown += 1
    if truncated or shown < total:
        lines.append(
            f"(Results limited to {shown} of {total}. Narrow path or pattern to see more.)"
        )
    return "\n".join(lines)
