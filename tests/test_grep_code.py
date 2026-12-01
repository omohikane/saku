#!/usr/bin/env python3
"""Tests for #171: GREP_CODE bounds user patterns and scanned input.

A pattern from the model used to be compiled and run without limits, so
``(a+)+$`` could block the agent's turn (ReDoS). Patterns are now length- and
shape-checked with a conservative heuristic, files are read with a byte cap,
every walked entry and the wall clock are bounded, and symlinks/non-regular
files are skipped.
"""

import os
import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku.tools import grep_code

_REJECTED = (
    "[ERROR] pattern rejected: nested quantifier or ambiguous repetition "
    "(heuristic)"
)


def _tools_dir(tmp: Path, name: str = "tools") -> tuple[Path, Path]:
    base = tmp / "memory"
    target = base / name
    target.mkdir(parents=True)
    return base, target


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


def test_nested_quantifier_is_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        out = grep_code.run(base, body="(a+)+$")
    assert out == _REJECTED, out


def test_nested_quantifier_variants_are_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        for pattern in ("(a*)*", "(.*)*", "(a+){2,}", "((a+))+", "(ab+)+"):
            out = grep_code.run(base, body=pattern)
            assert out == _REJECTED, (pattern, out)


def test_alternation_and_optional_bombs_are_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        for pattern in ("(a|aa)+", "(a?){5}", "(a|a)+", "(ab|abc)*"):
            out = grep_code.run(base, body=pattern)
            assert out == _REJECTED, (pattern, out)


def test_normal_groups_are_not_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        (tools / "groups.py").write_text(
            "foobar abcabc 12-34\n", encoding="utf-8"
        )
        for pattern in (r"(foo|bar)+", r"(?:abc)+", r"(\d+)-(\d+)"):
            out = grep_code.run(base, body=pattern)
            assert not out.startswith("[ERROR]"), (pattern, out)
            assert "groups.py:1" in out, (pattern, out)


def test_pattern_longer_than_the_cap_is_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        out = grep_code.run(base, body="a" * (grep_code.MAX_PATTERN_CHARS + 1))
    assert out == "[ERROR] pattern too long", out


def test_normal_pattern_still_searches():
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        (tools / "sample.py").write_text(
            "def unicorn_magic():\n    return 1\n", encoding="utf-8"
        )
        out = grep_code.run(base, body=r"def unicorn_\w+\(")
    assert "sample.py:1" in out, out
    assert "def unicorn_magic" in out, out


def test_large_file_is_read_capped_and_reported():
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        big = tools / "big_sample.py"
        big.write_text(
            "needle\n" + "x" * (grep_code.MAX_FILE_BYTES + 1024), encoding="utf-8"
        )
        out = grep_code.run(base, body="needle")
    assert "big_sample.py:1" in out, out
    assert str(grep_code.MAX_FILE_BYTES) in out and "truncated" in out, out


def test_symlinked_source_outside_the_roots_is_not_read():
    if _skip_if_no_symlinks():
        return
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        outside = Path(tmp) / "outside.py"
        outside.write_text("zebra_symlink_secret_9f1c\n", encoding="utf-8")
        (tools / "linked.py").symlink_to(outside)
        (tools / "local.py").write_text(
            "zebra_local_marker_9f1c\n", encoding="utf-8"
        )
        outside_out = grep_code.run(base, body="zebra_symlink_secret_9f1c")
        local_out = grep_code.run(base, body="zebra_local_marker_9f1c")
    assert outside_out.startswith("No matches found"), outside_out
    assert "linked.py" not in outside_out, outside_out
    assert "local.py" in local_out, local_out


def test_fifo_named_py_is_skipped():
    if not hasattr(os, "mkfifo"):
        print("    -> SKIP: os.mkfifo is not available")
        return
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        try:
            os.mkfifo(tools / "x.py")
        except (OSError, NotImplementedError):
            print("    -> SKIP: cannot create a FIFO")
            return
        (tools / "normal.py").write_text(
            "zebra_fifo_marker_9f1c\n", encoding="utf-8"
        )
        out = grep_code.run(base, body="zebra_fifo_marker_9f1c")
    assert "normal.py" in out, out


def test_walk_cap_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        for i in range(20):
            (tools / f"plain{i}.txt").write_text("x\n", encoding="utf-8")
        original = grep_code.MAX_WALK_ENTRIES
        grep_code.MAX_WALK_ENTRIES = 0
        try:
            out = grep_code.run(base, body="zebra_walk_marker")
        finally:
            grep_code.MAX_WALK_ENTRIES = original
    assert "No matches found for: zebra_walk_marker" in out, out
    assert "0 walked entries" in out, out


def test_wall_clock_budget_stops_the_search():
    with tempfile.TemporaryDirectory() as tmp:
        base, tools = _tools_dir(Path(tmp))
        for i in range(100):
            (tools / f"file{i}.py").write_text("x = 1\n", encoding="utf-8")
        original = grep_code.MAX_SECONDS
        grep_code.MAX_SECONDS = 0.0
        try:
            out = grep_code.run(base, body="zebra_time_marker")
        finally:
            grep_code.MAX_SECONDS = original
    assert "No matches found for: zebra_time_marker" in out, out
    assert "0 seconds" in out, out


def test_invalid_regex_is_reported():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        out = grep_code.run(base, body="(unclosed")
    assert out.startswith("[ERROR] invalid regex:"), out


def run_tests():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for fn in tests:
        fn()
        print(f"    -> PASS: {fn.__name__}")
    print(f"[*] All {len(tests)} GREP_CODE bound tests PASSED!")


if __name__ == "__main__":
    run_tests()
