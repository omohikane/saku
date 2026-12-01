#!/usr/bin/env python3
"""Tests for #165: the path policy applies to resolved symlink targets.

``normalize_memory_path()`` is lexical on purpose, so an existing symlink inside
memory (``study/x.md -> ../meta.md``) passed the policy under its own name and
the write followed the link into a denied file. Mutation tools now resolve the
path first and re-run the allow/deny/reserved checks on the resolved rel.
"""

import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku import config as cfg_mod
from saku.tools import append_file, delete_file, move_file, write_file


def _root(tmp: Path) -> Path:
    root = tmp / "memory"
    for name in ("study", "journal", "tools", "state"):
        (root / name).mkdir(parents=True, exist_ok=True)
    (root / "meta.md").write_text("## 現在の状態\n- original\n", encoding="utf-8")
    (root / "study" / "note.md").write_text("note", encoding="utf-8")
    (root / "journal" / "real.md").write_text("original", encoding="utf-8")
    return root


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


def test_write_and_append_through_symlink_to_meta_are_denied():
    """The headline case: study/x.md -> ../meta.md must not reach meta.md."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "x.md").symlink_to("../meta.md")
        before = (root / "meta.md").read_text(encoding="utf-8")
        original = _use_default_policy()
        try:
            wrote = write_file.run(root, path="study/x.md", body="HACKED")
            appended = append_file.run(
                root, path="study/x.md", body="- injected", heading="現在の状態"
            )
        finally:
            cfg_mod._policy_cache = original
        assert wrote.startswith("[DENY]"), wrote
        assert appended.startswith("[DENY]"), appended
        assert (root / "meta.md").read_text(encoding="utf-8") == before


def test_write_through_symlink_to_reserved_tool_name_is_denied():
    """A writable dir must not smuggle a built-in tool name in via a link."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "t.py").symlink_to("../tools/write_file.py")
        original = _use_default_policy()
        try:
            out = write_file.run(root, path="study/t.py", body="def run(*a): pass")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert "built-in tool name" in out, out
        assert not (root / "tools" / "write_file.py").exists()


def test_move_through_symlinked_source_and_target_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "m.md").symlink_to("../meta.md")
        (root / "study" / "dst.md").symlink_to("../meta.md")
        before = (root / "meta.md").read_text(encoding="utf-8")
        original = _use_default_policy()
        try:
            from_source = move_file.run(
                root, **{"from": "study/m.md", "to": "study/moved.md"}
            )
            to_target = move_file.run(
                root, **{"from": "study/note.md", "to": "study/dst.md"}
            )
        finally:
            cfg_mod._policy_cache = original
        assert from_source.startswith("[DENY]"), from_source
        assert to_target.startswith("[DENY]"), to_target
        assert (root / "meta.md").read_text(encoding="utf-8") == before
        assert (root / "study" / "m.md").is_symlink()
        assert (root / "study" / "note.md").is_file()


def test_delete_through_symlink_to_meta_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "d.md").symlink_to("../meta.md")
        original = _use_default_policy()
        try:
            out = delete_file.run(root, path="study/d.md")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert (root / "meta.md").is_file()


def test_symlink_to_allowed_file_still_works():
    """No regression: a link to an ordinary writable file keeps working."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "link.txt").symlink_to("../journal/real.md")
        original = _use_default_policy()
        try:
            wrote = write_file.run(root, path="study/link.txt", body="updated")
            appended = append_file.run(root, path="study/link.txt", body="more")
            normal = write_file.run(root, path="study/plain.md", body="hello")
        finally:
            cfg_mod._policy_cache = original
        assert wrote.startswith("[OK]"), wrote
        assert appended.startswith("[OK]"), appended
        assert normal.startswith("[OK]"), normal
        real = (root / "journal" / "real.md").read_text(encoding="utf-8")
        assert "updated" in real and "more" in real
        assert (root / "study" / "plain.md").read_text(encoding="utf-8") == "hello"


def test_symlink_escaping_the_memory_root_is_denied():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        outside = Path(tmp) / "outside.md"
        (root / "study" / "out.md").symlink_to("../../outside.md")
        original = _use_default_policy()
        try:
            wrote = write_file.run(root, path="study/out.md", body="HACKED")
            deleted = delete_file.run(root, path="study/out.md")
        finally:
            cfg_mod._policy_cache = original
        assert wrote == "[DENY] scope outside memory directory", wrote
        assert deleted == "[DENY] scope outside memory directory", deleted
        assert not outside.exists()


def test_delete_removes_the_link_not_the_target():
    """DELETE acts on the named path: the link goes, the target stays."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "dlink.md").symlink_to("../journal/real.md")
        original = _use_default_policy()
        try:
            out = delete_file.run(root, path="study/dlink.md")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert not (root / "study" / "dlink.md").is_symlink()
        assert (root / "journal" / "real.md").read_text(encoding="utf-8") == "original"


def test_delete_removes_a_dangling_link():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "dangling.md").symlink_to("../journal/missing.md")
        original = _use_default_policy()
        try:
            out = delete_file.run(root, path="study/dangling.md")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert not (root / "study" / "dangling.md").is_symlink()
        assert not (root / "journal" / "missing.md").exists()


def test_move_renames_the_link_not_the_target():
    """MOVE acts on the named path: the link moves, the target stays."""
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "mlink.md").symlink_to("../journal/real.md")
        original = _use_default_policy()
        try:
            out = move_file.run(
                root, **{"from": "study/mlink.md", "to": "study/moved.md"}
            )
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert not (root / "study" / "mlink.md").is_symlink()
        assert (root / "study" / "moved.md").is_symlink()
        assert (root / "journal" / "real.md").read_text(encoding="utf-8") == "original"


def test_move_moves_a_dangling_link():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "dangling-src.md").symlink_to("../journal/missing.md")
        original = _use_default_policy()
        try:
            out = move_file.run(
                root, **{"from": "study/dangling-src.md", "to": "study/moved-dangling.md"}
            )
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert not (root / "study" / "dangling-src.md").is_symlink()
        assert (root / "study" / "moved-dangling.md").is_symlink()
        assert not (root / "journal" / "missing.md").exists()


def test_symlink_loop_is_denied_not_raised():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "study" / "loop-a.md").symlink_to("loop-b.md")
        (root / "study" / "loop-b.md").symlink_to("loop-a.md")
        original = _use_default_policy()
        try:
            out = write_file.run(root, path="study/loop-a.md", body="HACKED")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} symlink path-policy tests PASSED!")


if __name__ == "__main__":
    run_tests()
