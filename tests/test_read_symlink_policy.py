#!/usr/bin/env python3
"""Tests for #167: READ_FILE / LIST_DIR apply the policy to resolved paths.

``normalize_memory_path()`` is lexical on purpose, so a symlink living under a
read-allowed directory used to pass the allow-list under its own name while the
read followed the link to a denied file, or out of the vault slice. Both read
tools now resolve the path first and re-run the policy on the real target.
"""

import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku import access, config as cfg_mod
from saku.tools import list_dir, read_file


def _root(tmp: Path) -> Path:
    root = tmp / "memory"
    for name in ("study", "journal", "private"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "study" / "plain.md").write_text("plain note", encoding="utf-8")
    (root / "journal" / "real.md").write_text("journal note", encoding="utf-8")
    (root / "private" / "secret.md").write_text("secret", encoding="utf-8")
    return root


def _policy():
    # Only study/ and journal/ are readable, so a link into private/ is denied
    # by the resolved-path check rather than by an unrelated default.
    return cfg_mod.load_path_policy(
        {"paths": {"read_allowed": ["study/", "journal/"]}}
    )


def _use_policy():
    original = cfg_mod._policy_cache
    cfg_mod._policy_cache = _policy()
    return original


def _use_access(cfg: dict):
    original = access._cfg_cache
    access._cfg_cache = cfg
    return original


def _use_default_policy():
    original = cfg_mod._policy_cache
    cfg_mod._policy_cache = cfg_mod.load_path_policy({})
    return original


def _symlinks_supported() -> bool:
    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp)
        try:
            (p / "target").write_text("x", encoding="utf-8")
            (p / "link").symlink_to("target")
        except (OSError, NotImplementedError):
            return False
        return (p / "link").is_symlink()


def _skip_if_no_symlinks() -> bool:
    if _symlinks_supported():
        return False
    print("    -> SKIP: symlinks are not supported on this platform")
    return True


def test_read_through_symlink_to_denied_path_is_denied():
    """The headline case: study/link.md -> ../private/secret.md must not read."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "secret-link.md").symlink_to("../private/secret.md")
        original = _use_policy()
        try:
            out = read_file.run(root, path="study/secret-link.md")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out


def test_read_through_symlink_to_allowed_file_still_works():
    """No regression: a link to an ordinary readable file keeps working."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "real-link.md").symlink_to("../journal/real.md")
        original = _use_policy()
        try:
            linked = read_file.run(root, path="study/real-link.md")
            plain = read_file.run(root, path="study/plain.md")
        finally:
            cfg_mod._policy_cache = original
        assert linked == "journal note", linked
        assert plain == "plain note", plain


def test_read_through_symlink_escaping_the_root_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        outside = Path(tmp) / "outside.md"
        outside.write_text("outside", encoding="utf-8")
        (root / "study" / "out.md").symlink_to("../../outside.md")
        original = _use_policy()
        try:
            out = read_file.run(root, path="study/out.md")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out


def test_list_of_symlinked_directory_escaping_the_root_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        outside = Path(tmp) / "outside"
        outside.mkdir()
        (outside / "leak.md").write_text("leak", encoding="utf-8")
        (root / "study" / "escape").symlink_to(outside, target_is_directory=True)
        original = _use_policy()
        try:
            out = list_dir.run(root, path="study/escape")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert "leak.md" not in out, out


def test_list_of_symlinked_allowed_directory_still_works():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "journal-link").symlink_to(
            "../journal", target_is_directory=True
        )
        original = _use_policy()
        try:
            out = list_dir.run(root, path="study/journal-link")
        finally:
            cfg_mod._policy_cache = original
        assert "real.md" in out, out


def test_vault_symlink_escaping_the_read_root_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        memory = vault / "_saku" / "memory"
        memory.mkdir(parents=True)
        (vault / "01_Notes").mkdir()
        outside = Path(tmp) / "outside"
        outside.mkdir()
        (outside / "secret.md").write_text("vault secret", encoding="utf-8")
        (vault / "01_Notes" / "escape.md").symlink_to(outside / "secret.md")
        (vault / "01_Notes" / "escape-dir").symlink_to(
            outside, target_is_directory=True
        )
        original_access = _use_access({"access": {"vault_read": ["01_Notes/"]}})
        original_policy = _use_policy()
        try:
            read_out = read_file.run(memory, path="01_Notes/escape.md")
            list_out = list_dir.run(memory, path="01_Notes/escape-dir")
        finally:
            cfg_mod._policy_cache = original_policy
            access._cfg_cache = original_access
        assert read_out.startswith("[DENY]"), read_out
        assert list_out.startswith("[DENY]"), list_out
        assert "vault secret" not in read_out, read_out
        assert "secret.md" not in list_out, list_out


def test_plain_read_and_list_are_unchanged():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        original = _use_policy()
        try:
            read_out = read_file.run(root, path="study/plain.md")
            list_out = list_dir.run(root, path="study")
        finally:
            cfg_mod._policy_cache = original
        assert read_out == "plain note", read_out
        assert "plain.md" in list_out, list_out


def test_saku_symlink_to_repo_identity_is_denied():
    """A link under saku/ must not reach a repo-root file allowed for memory."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        (repo / "saku" / "pkg").mkdir(parents=True)
        (repo / "identity").mkdir()
        (repo / "identity" / "y.md").write_text("identity secret", encoding="utf-8")
        (repo / "saku" / "pkg" / "__init__.py").write_text(
            "source file", encoding="utf-8"
        )
        (repo / "saku" / "escape.py").symlink_to("../identity/y.md")
        memory = repo / "memory"
        original_policy = _use_default_policy()
        original_read_root = read_file._CODE_ROOT
        original_list_root = list_dir._CODE_ROOT
        read_file._CODE_ROOT = repo / "saku"
        list_dir._CODE_ROOT = repo / "saku"
        try:
            read_out = read_file.run(memory, path="saku/escape.py")
            list_out = list_dir.run(memory, path="saku/escape.py")
            normal_read = read_file.run(memory, path="saku/pkg/__init__.py")
            normal_list = list_dir.run(memory, path="saku/pkg")
        finally:
            read_file._CODE_ROOT = original_read_root
            list_dir._CODE_ROOT = original_list_root
            cfg_mod._policy_cache = original_policy
        assert read_out.startswith("[DENY]"), read_out
        assert list_out.startswith("[DENY]"), list_out
        assert normal_read == "source file", normal_read
        assert "__init__.py" in normal_list, normal_list


def test_vault_path_with_a_nul_byte_is_denied():
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        memory = vault / "_saku" / "memory"
        memory.mkdir(parents=True)
        (vault / "01_Notes").mkdir()
        original_access = _use_access({"access": {"vault_read": ["01_Notes/"]}})
        try:
            resolved = access.resolve_vault_path(memory, "01_Notes/bad\x00.md")
            out = read_file.run(memory, path="01_Notes/bad\x00.md")
        finally:
            access._cfg_cache = original_access
        assert resolved is None, resolved
        assert out.startswith("[DENY]"), out


def test_vault_symlink_loop_is_denied_not_raised():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        vault = Path(tmp) / "vault"
        memory = vault / "_saku" / "memory"
        memory.mkdir(parents=True)
        notes = vault / "01_Notes"
        notes.mkdir()
        (notes / "loop-a.md").symlink_to("loop-b.md")
        (notes / "loop-b.md").symlink_to("loop-a.md")
        original_access = _use_access({"access": {"vault_read": ["01_Notes/"]}})
        try:
            resolved = access.resolve_vault_path(memory, "01_Notes/loop-a.md")
            out = read_file.run(memory, path="01_Notes/loop-a.md")
        finally:
            access._cfg_cache = original_access
        assert resolved is None, resolved
        assert out.startswith("[DENY]"), out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} read symlink-policy tests PASSED!")


if __name__ == "__main__":
    run_tests()
