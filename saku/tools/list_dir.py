"""List files and directories within the memory root (policy from config)."""

import os
from pathlib import Path

from saku import access
from saku.config import (
    get_path_policy,
    normalize_memory_path,
    resolve_memory_path,
)

_CODE_ROOT = Path(__file__).resolve().parent.parent


def _is_inside(path: Path, root: Path) -> bool:
    """Whether ``path`` resolves inside ``root`` (resolution failures deny)."""
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _vault_target_allowed(base: Path, target: Path) -> bool:
    """Re-check a resolved vault directory against the vault and its read roots."""
    try:
        real = target.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    if not _is_inside(real, access.vault_root(base)):
        return False
    return any(
        real == allowed or allowed in real.parents
        for allowed in access.allowed_roots(base)
    )


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    vault_target = access.resolve_vault_path(base, path) if path else None
    if vault_target is not None:
        if not _vault_target_allowed(base, vault_target):
            return f"[DENY] cannot list: {path}"
        if not vault_target.exists():
            return f"[ERROR] not found: {path}"
        if not vault_target.is_dir():
            return f"[ERROR] not a directory: {path}"
        root = access.vault_root(base)
        lines = []
        for entry in sorted(vault_target.iterdir()):
            if entry.name.startswith("."):
                continue
            prefix = "d" if entry.is_dir() else "f"
            try:
                rel = entry.relative_to(root).as_posix()
            except ValueError:
                rel = entry.name
            lines.append(f"  {prefix} {rel}")
        return "\n".join(lines) if lines else f"(empty directory: {path})"

    # A path inside a configured vault read root that could not be resolved
    # safely (an escaping symlink) is denied instead of falling through to a
    # memory-root lookup (#167).
    if path and access.is_vault_read_path(path):
        return f"[DENY] cannot list: {path}"

    # Root listing (path="") is always allowed; subdirectories must be read-allowed.
    rel = normalize_memory_path(path) if path else ""
    if rel is None:
        return f"[DENY] cannot list: {path}"
    if rel and not get_path_policy().is_read_allowed(rel):
        return f"[DENY] cannot list: {path}"

    # #167: the lexical policy above cannot see a symlink. Resolve the path and
    # re-run the policy on the real target so a link cannot expose a directory
    # outside the allowed slice (or outside the vault).
    if rel.startswith("saku/"):
        vault = _CODE_ROOT.parent  # repo root
        resolved_rel = resolve_memory_path(vault, rel)
        if resolved_rel is None:
            return "[DENY] scope outside vault"
        # See READ_FILE: the resolved target must stay under saku/, not merely
        # under a memory-read entry that happens to exist at the repo root.
        if not resolved_rel.startswith("saku/"):
            return "[DENY] scope outside saku/"
        if not get_path_policy().is_read_allowed(resolved_rel):
            return f"[DENY] cannot list: {path}"
        target = vault.resolve() / resolved_rel
    else:
        vault = base.parent if base.name == "_saku" else base
        if rel:
            resolved_rel = resolve_memory_path(base, rel)
            if resolved_rel is None:
                return "[DENY] scope outside vault"
            if not get_path_policy().is_read_allowed(resolved_rel):
                return f"[DENY] cannot list: {path}"
            target = base.resolve() / resolved_rel
        else:
            target = base.resolve()
    if not _is_inside(target, vault):
        return "[DENY] scope outside vault"

    if not target.exists():
        return f"[ERROR] not found: {path or '.'}"

    if not target.is_dir():
        return f"[ERROR] not a directory: {path}"

    entries = sorted(target.iterdir())
    lines = []
    for e in entries:
        if e.name.startswith("."):
            continue
        prefix = "d" if e.is_dir() else "f"
        rel = os.path.relpath(e, base)
        lines.append(f"  {prefix} {rel}")

    if not lines:
        return f"(empty directory: {path or '.'})"

    return "\n".join(lines)
