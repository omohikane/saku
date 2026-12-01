#!/usr/bin/env python3
"""Tests for #160: memory/tools/ must not shadow a built-in tool.

``memory/tools/`` is write-allowed, and ``transport`` searched it before
``saku/tools/``. Writing ``tools/write_file.py`` therefore replaced WRITE_FILE
permanently. Custom tools stay allowed; built-in names are reserved.
"""

import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

_SAKU_DIR = _REPO_ROOT / "saku"

from saku import config as cfg_mod
from saku import transport
from saku.tools import append_file, delete_file, move_file, write_file


def _root(tmp: Path) -> Path:
    root = tmp / "memory"
    (root / "tools").mkdir(parents=True)
    (root / "MEMORY.md").write_text("built-in content", encoding="utf-8")
    return root


def _use_default_policy():
    original = cfg_mod._policy_cache
    cfg_mod._policy_cache = cfg_mod.load_path_policy({})
    return original


def test_reserved_names_are_derived_from_builtin_modules():
    names = cfg_mod.reserved_tool_names()
    for expected in ("read_file", "write_file", "append_file", "move_file", "delete_file"):
        assert expected in names, expected
    assert "__init__" not in names

    is_reserved = cfg_mod.is_reserved_tool_path
    assert is_reserved("tools/write_file.py")
    assert is_reserved("tools/WRITE_FILE.py"), "case variant must be reserved"
    assert is_reserved("tools/write_file.PY"), "extension case must not bypass the guard"
    assert is_reserved("tools/../tools/write_file.py")
    assert not is_reserved("tools/my_custom_tool.py")
    assert not is_reserved("tools/sub/write_file.py")
    assert not is_reserved("tools/write_file.txt")
    assert not is_reserved("journal/write_file.py")
    assert not is_reserved("../tools/write_file.py")


def test_write_file_refuses_reserved_names():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        original = _use_default_policy()
        try:
            for target in ("tools/write_file.py", "tools/WRITE_FILE.py", "tools/read_file.py"):
                out = write_file.run(root, path=target, body="hijacked")
                assert out.startswith("[DENY]"), (target, out)
        finally:
            cfg_mod._policy_cache = original
        assert not (root / "tools" / "write_file.py").exists()
        assert not (root / "tools" / "WRITE_FILE.py").exists()
        assert not (root / "tools" / "read_file.py").exists()


def test_write_file_allows_custom_tool_names():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        original = _use_default_policy()
        try:
            out = write_file.run(root, path="tools/my_custom_tool.py", body="def run(*a): pass")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert (root / "tools" / "my_custom_tool.py").is_file()


def test_append_file_refuses_reserved_name():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        shadow = root / "tools" / "read_file.py"
        shadow.write_text("# pre-existing shadow\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = append_file.run(root, path="tools/read_file.py", body="hijacked")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert "hijacked" not in shadow.read_text(encoding="utf-8")


def test_move_file_refuses_reserved_destination():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        custom = root / "tools" / "my_custom_tool.py"
        custom.write_text("def run(*a): pass", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = move_file.run(
                root, **{"from": "tools/my_custom_tool.py", "to": "tools/write_file.py"}
            )
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert custom.is_file()
        assert not (root / "tools" / "write_file.py").exists()


def test_move_file_refuses_reserved_source():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        shadow = root / "tools" / "write_file.py"
        shadow.write_text("# pre-existing shadow\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = move_file.run(root, **{"from": "tools/write_file.py", "to": "tools/x.py"})
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert shadow.is_file()
        assert not (root / "tools" / "x.py").exists()


def test_move_file_refuses_directory_into_tools():
    """A directory rename into tools/ would put reserved files at the shadow root."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        stage = root / "study" / "stage"
        stage.mkdir(parents=True)
        (stage / "write_file.py").write_text("# shadow\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = move_file.run(root, **{"from": "study/stage", "to": "tools"})
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert stage.is_dir()
        assert not (root / "tools" / "write_file.py").exists()


def test_move_file_refuses_reserved_file_into_tools():
    """The destination is the directory, so the source filename decides the final path."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        source = root / "study" / "write_file.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# shadow\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = move_file.run(root, **{"from": "study/write_file.py", "to": "tools"})
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[DENY]"), out
        assert source.is_file()
        assert not (root / "tools" / "write_file.py").exists()


def test_move_file_allows_directory_move_within_tools():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        sub = root / "tools" / "sub"
        sub.mkdir()
        (sub / "helper.py").write_text("# helper\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = move_file.run(root, **{"from": "tools/sub", "to": "tools/sub2"})
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert (root / "tools" / "sub2" / "helper.py").is_file()
        assert not sub.exists()


def test_delete_file_still_allows_reserved_path():
    """The Owner may need to remove a shadow written before the guard existed."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        shadow = root / "tools" / "write_file.py"
        shadow.write_text("# pre-existing shadow\n", encoding="utf-8")
        original = _use_default_policy()
        try:
            out = delete_file.run(root, path="tools/write_file.py")
        finally:
            cfg_mod._policy_cache = original
        assert out.startswith("[OK]"), out
        assert not shadow.exists()


def test_transport_ignores_existing_shadow_file():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "tools" / "read_file.py").write_text(
            "def run(*a, **k):\n    return 'SHADOW_RAN'\n", encoding="utf-8"
        )
        original = _use_default_policy()
        try:
            results = transport.exec_tools(
                '[[READ_FILE path="MEMORY.md"]]\n[[END]]', root, _SAKU_DIR
            )
        finally:
            cfg_mod._policy_cache = original
        assert results == ["[READ_FILE] built-in content"], results
        assert all("SHADOW_RAN" not in r for r in results), results


def test_transport_still_runs_custom_tools():
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "tools" / "my_custom_tool.py").write_text(
            "def run(*a, **k):\n    return 'CUSTOM_RAN'\n", encoding="utf-8"
        )
        results = transport.exec_tools("[[MY_CUSTOM_TOOL]]\nbody\n[[END]]", root, _SAKU_DIR)
        assert results == ["[MY_CUSTOM_TOOL] CUSTOM_RAN"], results


def test_transport_handles_missing_vault_tools_dir():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "memory"
        root.mkdir()
        original = _use_default_policy()
        try:
            results = transport.exec_tools(
                '[[READ_FILE path="MEMORY.md"]]\n[[END]]', root, _SAKU_DIR
            )
        finally:
            cfg_mod._policy_cache = original
        # No tools/ directory: the built-in still runs (and reports the missing file).
        assert results == ["[READ_FILE] [ERROR] not found: MEMORY.md"], results


def test_unclosed_call_with_shadow_is_still_validated():
    """The validation loop must see the built-in candidate, not crash on the skipped shadow."""
    with tempfile.TemporaryDirectory() as tmp:
        root = _root(Path(tmp))
        (root / "tools" / "read_file.py").write_text(
            "def run(*a, **k):\n    return 'SHADOW_RAN'\n", encoding="utf-8"
        )
        results = transport.exec_tools('[[READ_FILE path="x"]]', root, _SAKU_DIR)
        assert len(results) == 1, results
        assert "not closed" in results[0], results
        assert "SHADOW_RAN" not in results[0], results


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} tool-shadowing tests PASSED!")


if __name__ == "__main__":
    run_tests()
