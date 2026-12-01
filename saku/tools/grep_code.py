"""Search Python source files in saku/tools/ and user tools/."""

import os
import re as re_module
from pathlib import Path

MAX_RESULTS = 20
MAX_LINE_LENGTH = 150

# #171: the pattern and the scanned input are user-controlled, and Python's
# ``re`` has no timeout. These bounds keep one call from blocking a turn: a very
# long pattern, an obviously catastrophic shape, an oversized file and an
# unbounded file walk are all cut off. They are deliberately coarse security
# limits rather than tunables.
MAX_PATTERN_CHARS = 200
MAX_FILE_BYTES = 512 * 1024
MAX_FILES = 2000

# Heuristic, not a ReDoS proof: it catches the classic ``(a+)+`` family by
# looking for a quantified group whose body already contains a quantifier
# (``(a+)+``, ``(a*)*``, ``(.*)*``, ``(a+){2,}``). A pattern this check misses
# is still bounded by MAX_PATTERN_CHARS, MAX_FILE_BYTES and MAX_FILES; Python's
# ``re`` cannot be interrupted, so no in-process check can be complete.
_NESTED_QUANTIFIER_RE = re_module.compile(r"\([^()]*[+*][^()]*\)\s*[+*{]")

SKIP_SUFFIXES = (".pyc",)
SKIP_DIRS = ("__pycache__",)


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
    if _NESTED_QUANTIFIER_RE.search(pattern_str):
        return "[ERROR] pattern rejected: nested quantifier"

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

    results = []
    files_scanned = 0
    files_limit_hit = False
    file_capped = False
    stop = False

    for search_path, display_base in search_targets:
        if stop:
            break
        if not search_path.is_dir():
            continue

        for root, dirs, files in os.walk(search_path):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]

            for fname in files:
                if not fname.endswith(".py") or fname.endswith(SKIP_SUFFIXES):
                    continue
                if files_scanned >= MAX_FILES:
                    files_limit_hit = True
                    stop = True
                    break

                fpath = Path(root) / fname
                try:
                    rel = fpath.relative_to(display_base)
                except ValueError:
                    continue

                try:
                    content, truncated = _read_text_capped(fpath)
                except Exception:
                    continue
                files_scanned += 1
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
    if files_limit_hit:
        notes.append(f"note: stopped after {MAX_FILES} files")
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
