"""Write a file within the memory root (restricted paths only, policy from config).

meta.md is special-cased: even when the path policy allows overwriting it, the
body must keep the canonical `## ` section structure (see
`config.META_SECTION_HEADINGS` and `memory/meta.template.md`). The model used to
drop or rename sections when overwriting, so the rule is enforced here in code
instead of relying on the prompt.

The policy runs on the *resolved* path (#165): an existing symlink inside memory
must not reach a denied file or a built-in tool name under another name.
"""

import re
from pathlib import Path

from saku.config import (
    META_SECTION_HEADINGS,
    get_path_policy,
    is_reserved_tool_path,
    normalize_memory_path,
    resolve_memory_path,
)


def _section_headings(text: str) -> list[str]:
    """Return the `## ` section headings of text, in document order."""
    return [m.group(1).strip() for m in re.finditer(r"^##[ \t]+(.+?)[ \t]*$", text, re.MULTILINE)]


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    policy = get_path_policy()

    if not path:
        return "[ERROR] path is empty"
    if not body.strip():
        return "[ERROR] content is empty"

    lexical = normalize_memory_path(path)
    if lexical is None:
        return f"[DENY] invalid path: {path}"

    rel = resolve_memory_path(base, lexical)
    if rel is None:
        return "[DENY] scope outside memory directory"

    if is_reserved_tool_path(rel):
        return f"[DENY] {rel} is a built-in tool name; built-in tools cannot be replaced"

    if rel in policy.write_denied_exact:
        return f"[DENY] {rel} cannot be overwritten with WRITE_FILE. Use APPEND_FILE to add entries."

    if not policy.is_write_allowed(rel):
        return f"[DENY] cannot write to: {path}"

    if rel == "meta.md":
        headings = _section_headings(body)
        if headings != META_SECTION_HEADINGS:
            expected = "、".join(f"## {h}" for h in META_SECTION_HEADINGS)
            return (
                "[DENY] meta.md の見出し構造は変更できません。"
                f"期待する見出し（この順序）: {expected}。"
                "内容の追記は [[APPEND_FILE path=\"meta.md\" heading=\"...\"]] を使ってください。"
            )

    # Re-validate immediately before writing: re-resolve the already-resolved
    # path and re-run the same policy checks. A component swapped for a symlink
    # after the first check makes resolution differ (or land on a denied path)
    # and is refused. This does not remove the race — the window remains
    # between this check and the write below.
    again = resolve_memory_path(base, rel)
    if again != rel:
        return "[DENY] path changed during the check"
    if is_reserved_tool_path(again):
        return f"[DENY] {again} is a built-in tool name; built-in tools cannot be replaced"
    if again in policy.write_denied_exact:
        return f"[DENY] {again} cannot be overwritten with WRITE_FILE. Use APPEND_FILE to add entries."
    if not policy.is_write_allowed(again):
        return f"[DENY] cannot write to: {path}"

    target = base / again
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8")

    return f"[OK] wrote {rel} ({len(body)} bytes)"
