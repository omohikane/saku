"""Search Python source files in saku/tools/ and user tools/.

#171: GREP_CODE runs a model-supplied regular expression, and Python's ``re``
has no timeout. One call is bounded by ``MAX_PATTERN_CHARS``,
``MAX_FILE_BYTES``, ``MAX_WALK_ENTRIES`` and ``MAX_SECONDS``; symlinks and
non-regular files are skipped. A conservative heuristic additionally rejects
the classic nested-quantifier and ambiguous-alternation shapes. It is *not* a
complete ReDoS fix: a pattern the heuristic misses is only bounded by those
caps, and ``re`` itself cannot be interrupted.
"""

import os
import re as re_module
import stat as stat_module
import time
from pathlib import Path

MAX_RESULTS = 20
MAX_LINE_LENGTH = 150

# Coarse security bounds, not tunables: they keep one call from blocking a turn.
MAX_PATTERN_CHARS = 200
MAX_FILE_BYTES = 512 * 1024
MAX_WALK_ENTRIES = 2000
MAX_SECONDS = 5.0

SKIP_SUFFIXES = (".pyc",)
SKIP_DIRS = ("__pycache__",)

_QUANTIFIER_AFTER_RE = re_module.compile(
    r"(?:[+*?]|\{\d+(?:,\d*)?\}|\{\d*,\d+\})"
)
_QUANTIFIER_IN_BODY_RE = re_module.compile(
    r"\{\d+(?:,\d*)?\}|\{\d*,\d+\}"
)


def _iter_groups(pattern: str):
    """Yield ``(start, end, body)`` for each parenthesized group, inner first."""
    stack: list[int] = []
    in_class = False
    escaped = False
    for i, ch in enumerate(pattern):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]":
                in_class = False
            continue
        if ch == "[":
            in_class = True
            continue
        if ch == "(":
            stack.append(i)
        elif ch == ")" and stack:
            start = stack.pop()
            yield start, i, pattern[start + 1:i]


def _is_quantified_after(pattern: str, end: int) -> bool:
    """Whether the group ending at ``end`` is followed by a quantifier."""
    return _QUANTIFIER_AFTER_RE.match(pattern, end + 1) is not None


def _has_quantifier(body: str) -> bool:
    """Whether ``body`` repeats anything (outside escapes and character classes).

    A leading ``?`` is group syntax (``(?:...)``, ``(?P<name>...)``, ``(?=...)``),
    not a quantifier. Every other ``+``/``*``/``?``/``{n,m}`` means the body is
    itself repeatable; repeated by an outer quantifier that is the classic
    catastrophic shape.
    """
    start = 1 if body.startswith("?") else 0
    in_class = False
    escaped = False
    for i in range(start, len(body)):
        ch = body[i]
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]":
                in_class = False
            continue
        if ch == "[":
            in_class = True
            continue
        if ch in "+*?":
            return True
        if ch == "{" and _QUANTIFIER_IN_BODY_RE.match(body, i):
            return True
    return False


def _top_level_alternatives(body: str) -> list[str]:
    """Split ``body`` on ``|`` outside nested groups, classes and escapes."""
    parts: list[str] = []
    start = 0
    depth = 0
    in_class = False
    escaped = False
    for i, ch in enumerate(body):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]":
                in_class = False
            continue
        if ch == "[":
            in_class = True
            continue
        if ch == "(":
            depth += 1
        elif ch == ")" and depth:
            depth -= 1
        elif ch == "|" and depth == 0:
            parts.append(body[start:i])
            start = i + 1
    parts.append(body[start:])
    return parts


def _has_ambiguous_alternation(body: str) -> bool:
    """Whether one alternative is a prefix of another (``a|aa``, ``a|a``)."""
    alternatives = [part.strip() for part in _top_level_alternatives(body)]
    if len(alternatives) < 2:
        return False
    for i, first in enumerate(alternatives):
        for second in alternatives[i + 1:]:
            if (
                first == second
                or first.startswith(second)
                or second.startswith(first)
            ):
                return True
    return False


def _is_redos_shape(pattern: str) -> bool:
    """Conservative ReDoS heuristic; not a proof (see the module docstring)."""
    for _start, end, body in _iter_groups(pattern):
        if not _is_quantified_after(pattern, end):
            continue
        if _has_quantifier(body) or _has_ambiguous_alternation(body):
            return True
    return False


def _read_text_capped(path: Path) -> tuple[str, bool]:
    """Read at most MAX_FILE_BYTES from ``path``; report whether it was cut."""
    with path.open("rb") as f:
        data = f.read(MAX_FILE_BYTES + 1)
    truncated = len(data) > MAX_FILE_BYTES
    return data[:MAX_FILE_BYTES].decode("utf-8", errors="replace"), truncated


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    query = body.strip()
    if not query:
        return "[ERROR] search query is empty"

    pattern_str = kwargs.get("pattern", "") or query
    if len(pattern_str) > MAX_PATTERN_CHARS:
        return "[ERROR] pattern too long"
    if _is_redos_shape(pattern_str):
        return (
            "[ERROR] pattern rejected: nested quantifier or ambiguous "
            "repetition (heuristic)"
        )

    try:
        pattern = re_module.compile(pattern_str, re_module.IGNORECASE)
    except re_module.error as e:
        return f"[ERROR] invalid regex: {e}"

    code_root = Path(__file__).resolve().parent.parent  # saku/
    repo_root = code_root.parent                         # repo root

    search_targets = [
        (code_root / "tools", repo_root),
        (base / "tools", base),
    ]

    deadline = time.monotonic() + MAX_SECONDS
    results: list[str] = []
    walk_entries = 0
    walk_limit_hit = False
    time_limit_hit = False
    file_capped = False
    stop = False

    for search_path, display_base in search_targets:
        if stop:
            break
        if not search_path.is_dir():
            continue

        for root, dirs, files in os.walk(search_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            # Count every walked entry, not only .py files: a tree full of
            # unrelated names must consume the same budget as a tree of sources.
            walk_entries += len(dirs) + len(files)
            if walk_entries > MAX_WALK_ENTRIES:
                walk_limit_hit = True
                stop = True
                break
            if time.monotonic() >= deadline:
                time_limit_hit = True
                stop = True
                break

            for fname in files:
                if not fname.endswith(".py") or fname.endswith(SKIP_SUFFIXES):
                    continue
                if time.monotonic() >= deadline:
                    time_limit_hit = True
                    stop = True
                    break

                fpath = Path(root) / fname
                # Never follow a symlinked source: it may point outside the
                # tool roots. A FIFO/socket/device named *.py must not be
                # opened at all because it could block forever.
                if fpath.is_symlink():
                    continue
                try:
                    mode = fpath.stat(follow_symlinks=False).st_mode
                except OSError:
                    continue
                if not stat_module.S_ISREG(mode):
                    continue

                try:
                    rel = fpath.relative_to(display_base)
                except ValueError:
                    continue

                try:
                    content, truncated = _read_text_capped(fpath)
                except Exception:
                    continue
                file_capped = file_capped or truncated

                for lineno, line in enumerate(content.splitlines(), 1):
                    if pattern.search(line):
                        display = line.strip()[:MAX_LINE_LENGTH]
                        results.append(f"  {rel}:{lineno}  {display}")
                        if len(results) >= MAX_RESULTS:
                            stop = True
                            break
                if stop:
                    break
            if stop:
                break

    notes = []
    if walk_limit_hit:
        notes.append(f"note: stopped after {MAX_WALK_ENTRIES} walked entries")
    if time_limit_hit:
        notes.append(f"note: stopped after {MAX_SECONDS:g} seconds")
    if file_capped:
        notes.append(
            f"note: files larger than {MAX_FILE_BYTES} bytes were truncated"
        )

    if not results:
        lines = [f"No matches found for: {pattern_str}"]
    else:
        lines = [f"Found {len(results)} match(es) for '{pattern_str}':"]
        lines.extend(results[:MAX_RESULTS])
    lines.extend(notes)
    return "\n".join(lines)
