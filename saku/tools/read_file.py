"""Read a file within the memory root (path policy from config)."""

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
    """Re-check a resolved vault target against the vault and its read roots.

    ``access.resolve_vault_path()`` already resolves and checks containment, but
    the tool repeats it on the path it is about to read: a policy decision must
    be made on the real target, not only on the lexical argument (#167).
    """
    try:
        real = target.resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    root = access.vault_root(base)
    if not _is_inside(real, root):
        return False
    return any(
        real == allowed or allowed in real.parents
        for allowed in access.allowed_roots(base)
    )


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    # #73 follow-up: an explicitly configured read-only slice of the vault.
    vault_target = access.resolve_vault_path(base, path)
    if vault_target is not None:
        if not _vault_target_allowed(base, vault_target):
            return f"[DENY] cannot read from: {path}"
        if not vault_target.exists():
            return f"[ERROR] not found: {path}"
        if vault_target.is_dir():
            return f"[ERROR] is a directory: {path} (use LIST_DIR)"
        try:
            content = vault_target.read_text(encoding="utf-8")
        except OSError as e:
            return f"[ERROR] {e}"
        limit = access.load_access_config(access.cached_cfg()).max_file_chars
        if len(content) > limit:
            content = content[:limit] + f"\n\n[... truncated at {limit} chars]"
        return content

    # A path that names a configured vault root but could not be resolved safely
    # (an escaping symlink or a dot segment) is a denial, not a memory miss.
    if access.is_vault_read_path(path):
        return f"[DENY] cannot read from: {path}"

    rel = normalize_memory_path(path)
    if rel is None or not get_path_policy().is_read_allowed(rel):
        return f"[DENY] cannot read from: {path}"

    # #167: normalize_memory_path() is lexical, so an existing symlink under an
    # allowed directory can point at a read-denied file or out of the vault.
    # Re-run the policy on the resolved path before opening it.
    if rel.startswith("saku/"):
        root = _CODE_ROOT.parent  # repo root
        resolved_rel = resolve_memory_path(root, rel)
        if resolved_rel is None:
            return "[DENY] scope outside vault"
        # A memory-read policy entry such as identity/ must not make a symlink
        # under saku/ read a repo-root file: the resolved target has to remain
        # inside the source tree (#167 follow-up).
        if not resolved_rel.startswith("saku/"):
            return "[DENY] scope outside saku/"
        if not get_path_policy().is_read_allowed(resolved_rel):
            return f"[DENY] cannot read from: {path}"
        target = root.resolve() / resolved_rel
        if not _is_inside(target, root):
            return "[DENY] scope outside vault"
    else:
        vault = base.parent if base.name == "_saku" else base
        resolved_rel = resolve_memory_path(base, rel)
        if resolved_rel is None:
            return "[DENY] scope outside vault"
        if not get_path_policy().is_read_allowed(resolved_rel):
            return f"[DENY] cannot read from: {path}"
        target = base.resolve() / resolved_rel
        if not _is_inside(target, vault):
            return "[DENY] scope outside vault"

    if not target.exists():
        return f"[ERROR] not found: {path}"

    content = target.read_text(encoding="utf-8")
    if len(content) > 4000:
        content = content[:4000] + "\n\n[... truncated at 4000 chars]"

    return content
