"""Delete a file within the memory root (restricted paths only, policy from config).

The policy runs on the *resolved* path (#165), so a symlink aliasing a denied
file is refused. The unlink itself targets the *lexical* path, so deleting a
link removes the link and never its target.
"""

from pathlib import Path

from saku.config import get_path_policy, normalize_memory_path, resolve_memory_path


def run(base: Path, path: str = "", body: str = "", **kwargs) -> str:
    policy = get_path_policy()

    if not path:
        return "[ERROR] path is empty"

    lexical = normalize_memory_path(path)
    if lexical is None:
        return f"[DENY] cannot delete: {path}"

    rel = resolve_memory_path(base, lexical)
    if rel is None:
        return "[DENY] scope outside memory directory"

    if rel in policy.delete_denied_exact:
        return f"[DENY] cannot delete: {path}"

    if not policy.is_delete_allowed(rel):
        return f"[DENY] cannot delete from: {path}"

    # Operate on the path the model named: unlinking a symlink removes the
    # link, not what it points at. The policy above already judged the target.
    target = base / lexical
    exists = target.exists() or target.is_symlink()

    if not exists:
        return f"[ERROR] not found: {path}"

    if target.is_dir():
        return f"[ERROR] cannot delete directory: {path}"

    target.unlink()
    return f"[OK] deleted {path}"
