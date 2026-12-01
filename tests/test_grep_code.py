#!/usr/bin/env python3
"""Tests for #171: GREP_CODE bounds user patterns and scanned input.

A pattern from the model used to be compiled and run without limits, so
``(a+)+$`` could block the agent's turn (ReDoS). Patterns are now length- and
shape-checked, files are read with a byte cap, and the walk stops after a fixed
number of files.
"""

import sys
import tempfile
from pathlib import Path

CODE_ROOT = Path(__file__).parent
sys.path.append(str(CODE_ROOT))
_REPO_ROOT = CODE_ROOT.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from saku.tools import grep_code


def _tools_dir(tmp: Path, name: str = "tools") -> tuple[Path, Path]:
    base = tmp / "memory"
    target = base / name
    target.mkdir(parents=True)
    return base, target


def test_nested_quantifier_is_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        out = grep_code.run(base, body="(a+)+$")
    assert out == "[ERROR] pattern rejected: nested quantifier", out


def test_nested_quantifier_variants_are_rejected():
    with tempfile.TemporaryDirectory() as tmp:
        base, _ = _tools_dir(Path(tmp))
        for pattern in ("(a*)*", "(.*)*", "(a+){2,}"):
            out = grep_code.run(base, body=pattern)
            assert out == "[ERROR] pattern rejected: nested quantifier", (pattern, out)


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
