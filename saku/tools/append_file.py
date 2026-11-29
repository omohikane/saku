"""Append content to a file within the memory root (restricted paths only, policy from config).

Supports optional heading parameter: when specified, content is inserted
directly after the matching ## heading line, before the next ## or ### heading.
"""

import re
from pathlib import Path

from saku.config import get_path_policy, is_reserved_tool_path, normalize_memory_path


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    policy = get_path_policy()

    if not path:
        return "[ERROR] path is empty"
    if not body.strip():
        return "[ERROR] content is empty"

    heading = kwargs.get("heading", "").strip()

    rel = normalize_memory_path(path)
    if rel is None:
        return f"[DENY] cannot append to: {path}"

    if is_reserved_tool_path(rel):
        return f"[DENY] {rel} is a built-in tool name; built-in tools cannot be replaced"

    if rel == "meta.md" and not heading:
        return "[ERROR] meta.md requires heading= parameter to specify which ## section to append to"

    # meta.md is append-only (not in write_allowed, but APPEND_FILE may target it)
    if not (policy.is_write_allowed(rel) or rel == "meta.md"):
        return f"[DENY] cannot append to: {path}"

    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()):
        return "[DENY] scope outside memory directory"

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
