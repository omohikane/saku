"""Append content to a file within the memory root (restricted paths only, policy from config).

Supports optional heading parameter: when specified, content is inserted
directly after the matching ## heading line, before the next ## or ### heading.

The policy runs on the *resolved* path (#165), so a symlink cannot append to a
denied file under another name. The meta.md exception applies to the canonical
path only: an alias (``study/x.md -> ../meta.md``) is refused, because the
append affordance is for meta.md itself, not for any name that reaches it.
"""

import re
from pathlib import Path

from saku.config import (
    get_path_policy,
    is_reserved_tool_path,
    normalize_memory_path,
    resolve_memory_path,
)


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    policy = get_path_policy()

    if not path:
        return "[ERROR] path is empty"
    if not body.strip():
        return "[ERROR] content is empty"

    heading = kwargs.get("heading", "").strip()

    lexical = normalize_memory_path(path)
    if lexical is None:
        return f"[DENY] cannot append to: {path}"

    rel = resolve_memory_path(base, lexical)
    if rel is None:
        return "[DENY] scope outside memory directory"

    if is_reserved_tool_path(rel):
        return f"[DENY] {rel} is a built-in tool name; built-in tools cannot be replaced"

    # The append-only meta.md exception is for the canonical path; a symlink
    # alias would otherwise make it a general write bypass (#165).
    if rel == "meta.md" and lexical != rel:
        return f"[DENY] cannot append to: {path} (symlink to meta.md)"

    if rel == "meta.md" and not heading:
        return "[ERROR] meta.md requires heading= parameter to specify which ## section to append to"

    # meta.md is append-only (not in write_allowed, but APPEND_FILE may target it)
    if not (policy.is_write_allowed(rel) or rel == "meta.md"):
        return f"[DENY] cannot append to: {path}"

    # Re-validate immediately before appending: re-resolve the already-resolved
    # path and re-run the same policy checks. A component swapped for a symlink
    # after the first check makes resolution differ (or land on a denied path)
    # and is refused. This does not remove the race — the window remains
    # between this check and the write below.
    again = resolve_memory_path(base, rel)
    if again != rel:
        return "[DENY] path changed during the check"
    if is_reserved_tool_path(again):
        return f"[DENY] {again} is a built-in tool name; built-in tools cannot be replaced"
    if again == "meta.md" and lexical != again:
        return f"[DENY] cannot append to: {path} (symlink to meta.md)"
    if not (policy.is_write_allowed(again) or again == "meta.md"):
        return f"[DENY] cannot append to: {path}"

    target = base / again
    target.parent.mkdir(parents=True, exist_ok=True)

    exists = target.exists()

    if heading and exists and target.stat().st_size > 0:
        content = target.read_text(encoding="utf-8")
        pattern = re.compile(rf"^(##\s+{re.escape(heading)}.*)$", re.MULTILINE)
        m = pattern.search(content)
        if m:
            insert_pos = m.end()
            # Look for next ## or ### heading after the matched section
            next_heading = re.search(r"^(##|###)\s+", content[insert_pos:], re.MULTILINE)
            if next_heading:
                insert_pos += next_heading.start()
            else:
                insert_pos = len(content)
            new_content = content[:insert_pos] + "\n" + body.strip() + "\n" + content[insert_pos:]
            target.write_text(new_content, encoding="utf-8")
            return f"[OK] appended to {path} under heading '## {heading}' ({len(body)} bytes)"
        else:
            return f"[ERROR] heading '## {heading}' not found in {path}"

    with target.open("a", encoding="utf-8") as f:
        if exists and target.stat().st_size > 0:
            f.write("\n")
        f.write(body.strip())

    return f"[OK] appended to {path} ({len(body)} bytes)"
